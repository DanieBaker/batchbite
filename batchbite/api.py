"""HTTP API and page routes."""
import json
import time
import uuid
from pathlib import Path

from flask import Blueprint, Response, abort, current_app, jsonify, request, send_file

from .nutrition import (NUTRIENT_KEYS, NUTRIENTS, ValidationError, add_into, clean_food, divide,
                        empty_totals, item_nutrition, normalize_barcode, rounded)

bp = Blueprint("api", __name__)


def db():
    return current_app.db


def body():
    return request.get_json(silent=True) or {}


@bp.errorhandler(ValidationError)
def _validation(err):
    return jsonify(error="validation", fields=err.errors), 400


# ---------------------------------------------------------------------------
# Pages / camera
# ---------------------------------------------------------------------------
@bp.get("/")
def index():
    return current_app.send_static_file("index.html")


@bp.get("/api/meta")
def meta():
    return jsonify(nutrients=[{"key": k, "label": l, "unit": u, "required": r} for k, l, u, r in NUTRIENTS],
                   camera=current_app.camera.enabled, ocr=current_app.ocr.enabled)


@bp.get("/camera/stream")
def camera_stream():
    cam = current_app.camera
    if not cam.enabled:
        abort(404)
    cam.touch()

    def gen():
        last = -1
        while True:
            cam.touch()
            last, jpeg = cam.wait_jpeg(last, timeout=2.0)
            if cam.error:
                break
            if jpeg:
                yield (b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                       + str(len(jpeg)).encode() + b"\r\n\r\n" + jpeg + b"\r\n")
            else:
                time.sleep(0.1)

    return Response(gen(), mimetype="multipart/x-mixed-replace; boundary=frame",
                    headers={"Cache-Control": "no-store"})


@bp.get("/api/scan/events")
def scan_events():
    cam = current_app.camera
    cam.touch()
    since = request.args.get("since", type=int)
    if since is None:
        events, seq = [], cam.seq
    else:
        events, seq = cam.events_since(since)
    return jsonify(events=events, seq=seq,
                   camera={"enabled": cam.enabled, "running": cam.running, "error": cam.error})


@bp.post("/api/scan/pause")
def scan_pause():
    current_app.camera.paused = bool(body().get("paused"))
    return jsonify(paused=current_app.camera.paused)


@bp.get("/api/status")
def status():
    counts = {r["status"]: r["n"] for r in db().query(
        "SELECT status, count(*) n FROM ocr_jobs GROUP BY status")}
    active = db().one("SELECT id, name FROM recipes WHERE status='cooking' ORDER BY id DESC LIMIT 1")
    return jsonify(ocr={"queued": counts.get("queued", 0) + counts.get("running", 0),
                        "ready": counts.get("done", 0) + counts.get("failed", 0),
                        "enabled": current_app.ocr.enabled},
                   active_recipe=active)


# ---------------------------------------------------------------------------
# Foods
# ---------------------------------------------------------------------------
FOOD_COLS = ["name", "brand", "barcode", "barcode_norm", "serving_size", "serving_unit",
             "serving_desc"] + NUTRIENT_KEYS


def fts_query(q):
    words = [w for w in "".join(c if c.isalnum() else " " for c in q).split() if w]
    return " ".join(f'"{w}"*' for w in words)


@bp.get("/api/foods")
def list_foods():
    q = (request.args.get("q") or "").strip()
    limit = min(request.args.get("limit", 40, type=int), 200)
    offset = request.args.get("offset", 0, type=int)
    mine = request.args.get("mine") == "1"
    where = "WHERE f.source IN ('user','ocr')" if mine else ""
    if q:
        match = fts_query(q)
        if not match:
            return jsonify(foods=[])
        cond = "f.source IN ('user','ocr') AND" if mine else ""
        # Prefer your own foods and generic ingredients, then FTS rank
        rows = db().query(f"""
            SELECT f.* FROM foods_fts JOIN foods f ON f.id = foods_fts.rowid
            WHERE {cond} foods_fts MATCH ?
            ORDER BY CASE f.source WHEN 'user' THEN 0 WHEN 'ocr' THEN 0
                     WHEN 'fdc_sr_legacy' THEN 1 WHEN 'fdc_foundation' THEN 1 ELSE 2 END,
                     bm25(foods_fts, 10.0, 2.0), length(f.name)
            LIMIT ? OFFSET ?""", (match, limit, offset))
    else:
        rows = db().query(f"SELECT f.* FROM foods f {where} ORDER BY f.updated_at DESC LIMIT ? OFFSET ?",
                          (limit, offset))
    return jsonify(foods=rows)


@bp.get("/api/foods/<int:food_id>")
def get_food(food_id):
    food = db().one("SELECT * FROM foods WHERE id=?", (food_id,))
    if not food:
        abort(404)
    food["used_in"] = db().one("SELECT count(DISTINCT recipe_id) n FROM recipe_items WHERE food_id=?",
                               (food_id,))["n"]
    return jsonify(food)


def lookup_barcode(code):
    norm = normalize_barcode(code)
    if not norm:
        return None
    return db().one("""
        SELECT * FROM foods WHERE barcode_norm=?
        ORDER BY CASE source WHEN 'user' THEN 0 WHEN 'ocr' THEN 0 ELSE 1 END, updated_at DESC, fdc_id DESC
        LIMIT 1""", (norm,))


@bp.get("/api/foods/barcode/<code>")
def food_by_barcode(code):
    food = lookup_barcode(code)
    if food:
        return jsonify(found=True, food=food)
    norm = normalize_barcode(code)
    pending = next((j for j in db().query(
        """SELECT id, status, barcode FROM ocr_jobs WHERE barcode IS NOT NULL AND status IN
           ('queued','running','done','failed') ORDER BY id DESC""")
        if normalize_barcode(j["barcode"]) == norm), None)
    return jsonify(found=False, barcode=code, pending_ocr=pending), 404


def insert_food(data, source="user"):
    cols = [c for c in FOOD_COLS if c in data]
    cur = db().execute(
        f"INSERT INTO foods ({', '.join(cols)}, source) VALUES ({', '.join('?' * len(cols))}, ?)",
        [data[c] for c in cols] + [source])
    return cur.lastrowid


@bp.post("/api/foods")
def create_food():
    data = clean_food(body())
    food_id = insert_food(data)
    return jsonify(db().one("SELECT * FROM foods WHERE id=?", (food_id,))), 201


@bp.put("/api/foods/<int:food_id>")
def update_food(food_id):
    if not db().one("SELECT id FROM foods WHERE id=?", (food_id,)):
        abort(404)
    data = clean_food(body(), partial=True)
    cols = [c for c in FOOD_COLS if c in data]
    if cols:
        # An edited database food becomes yours, so a re-import won't overwrite it
        db().execute(
            f"UPDATE foods SET {', '.join(c + '=?' for c in cols)}, updated_at=datetime('now'), "
            "source=CASE WHEN source LIKE 'fdc_%' THEN 'user' ELSE source END WHERE id=?",
            [data[c] for c in cols] + [food_id])
    return jsonify(db().one("SELECT * FROM foods WHERE id=?", (food_id,)))


@bp.delete("/api/foods/<int:food_id>")
def delete_food(food_id):
    used = db().one("SELECT count(*) n FROM recipe_items WHERE food_id=?", (food_id,))["n"]
    if used:
        return jsonify(error="Food is used in a recipe and can't be deleted"), 409
    db().execute("DELETE FROM foods WHERE id=?", (food_id,))
    return jsonify(ok=True)


# ---------------------------------------------------------------------------
# Recipes
# ---------------------------------------------------------------------------
def recipe_detail(recipe_id):
    recipe = db().one("SELECT * FROM recipes WHERE id=?", (recipe_id,))
    if not recipe:
        abort(404)
    items = db().query("""
        SELECT i.id, i.servings, i.food_id, i.ocr_job_id, i.added_at, j.status AS ocr_status,
               j.barcode AS ocr_barcode,
               f.name, f.brand, f.barcode, f.serving_size, f.serving_unit, f.serving_desc,
               """ + ", ".join(f"f.{k}" for k in NUTRIENT_KEYS) + """
        FROM recipe_items i
        LEFT JOIN foods f ON f.id = i.food_id
        LEFT JOIN ocr_jobs j ON j.id = i.ocr_job_id
        WHERE i.recipe_id=? ORDER BY i.id""", (recipe_id,))
    totals = empty_totals()
    pending = 0
    for it in items:
        if it["food_id"] is None:
            pending += 1
            it["nutrition"] = None
            continue
        it["nutrition"] = rounded(item_nutrition(it, it["servings"]))
        add_into(totals, it["nutrition"])
    recipe["items"] = items
    recipe["pending"] = pending
    recipe["totals"] = rounded(totals)
    recipe["per_meal"] = rounded(divide(totals, recipe["meals"])) if recipe["meals"] else None
    return recipe


@bp.get("/api/recipes")
def list_recipes():
    status_filter = request.args.get("status")
    sql = "SELECT * FROM recipes"
    params = ()
    if status_filter:
        sql += " WHERE status=?"
        params = (status_filter,)
    sql += " ORDER BY coalesce(finished_at, created_at) DESC"
    recipes = db().query(sql, params)
    for r in recipes:
        detail = recipe_detail(r["id"])
        r.update(items=len(detail["items"]), totals=detail["totals"], per_meal=detail["per_meal"],
                 pending=detail["pending"])
    return jsonify(recipes=recipes)


@bp.post("/api/recipes")
def create_recipe():
    data = body()
    based_on = data.get("based_on")
    name = (data.get("name") or "").strip()
    src = None
    if based_on:
        src = db().one("SELECT * FROM recipes WHERE id=?", (based_on,))
        if not src:
            abort(404)
        name = name or src["name"]
    name = name or time.strftime("Batch %b %d")
    cur = db().execute("INSERT INTO recipes (name, based_on, meals) VALUES (?, ?, ?)",
                       (name, based_on, src["meals"] if src else None))
    rid = cur.lastrowid
    if src and data.get("copy_items", True):
        db().execute("""INSERT INTO recipe_items (recipe_id, food_id, servings)
                        SELECT ?, food_id, servings FROM recipe_items
                        WHERE recipe_id=? AND food_id IS NOT NULL ORDER BY id""", (rid, based_on))
    return jsonify(recipe_detail(rid)), 201


@bp.get("/api/recipes/<int:recipe_id>")
def get_recipe(recipe_id):
    return jsonify(recipe_detail(recipe_id))


@bp.put("/api/recipes/<int:recipe_id>")
def update_recipe(recipe_id):
    recipe_detail(recipe_id)
    data = body()
    sets, params = [], []
    if "name" in data:
        name = (data["name"] or "").strip()
        if not name:
            raise ValidationError({"name": "required"})
        sets.append("name=?"); params.append(name)
    if "notes" in data:
        sets.append("notes=?"); params.append(data["notes"])
    if "meals" in data:
        meals = data["meals"]
        if meals is not None:
            try:
                meals = int(meals)
            except (TypeError, ValueError):
                raise ValidationError({"meals": "must be a whole number"})
            if meals < 1:
                raise ValidationError({"meals": "must be at least 1"})
        sets.append("meals=?"); params.append(meals)
    if "status" in data:
        if data["status"] not in ("cooking", "done"):
            raise ValidationError({"status": "invalid"})
        sets.append("status=?"); params.append(data["status"])
        if data["status"] == "done":
            sets.append("finished_at=coalesce(finished_at, datetime('now'))")
    if sets:
        db().execute(f"UPDATE recipes SET {', '.join(sets)} WHERE id=?", params + [recipe_id])
    return jsonify(recipe_detail(recipe_id))


@bp.post("/api/recipes/<int:recipe_id>/finish")
def finish_recipe(recipe_id):
    data = body()
    if not data.get("meals"):
        raise ValidationError({"meals": "required"})
    recipe_detail(recipe_id)
    meals = data["meals"]
    try:
        meals = int(meals)
    except (TypeError, ValueError):
        raise ValidationError({"meals": "must be a whole number"})
    if meals < 1:
        raise ValidationError({"meals": "must be at least 1"})
    name = (data.get("name") or "").strip()
    db().execute("""UPDATE recipes SET meals=?, status='done', notes=coalesce(?, notes),
                    name=coalesce(nullif(?, ''), name), finished_at=datetime('now') WHERE id=?""",
                 (meals, data.get("notes"), name, recipe_id))
    return jsonify(recipe_detail(recipe_id))


@bp.delete("/api/recipes/<int:recipe_id>")
def delete_recipe(recipe_id):
    db().execute("DELETE FROM recipes WHERE id=?", (recipe_id,))
    return jsonify(ok=True)


def parse_servings(val):
    try:
        s = float(val)
    except (TypeError, ValueError):
        raise ValidationError({"servings": "must be a number"})
    if s <= 0:
        raise ValidationError({"servings": "must be greater than 0"})
    return s


@bp.post("/api/recipes/<int:recipe_id>/items")
def add_item(recipe_id):
    recipe_detail(recipe_id)
    data = body()
    servings = parse_servings(data.get("servings", 1))
    if data.get("ocr_job_id"):
        # Placeholder item waiting on a label photo; filled in when the label is saved
        job = db().one("SELECT id, status, food_id FROM ocr_jobs WHERE id=?", (data["ocr_job_id"],))
        if not job:
            raise ValidationError({"ocr_job_id": "unknown label"})
        if job["food_id"]:
            db().execute("INSERT INTO recipe_items (recipe_id, food_id, servings) VALUES (?,?,?)",
                         (recipe_id, job["food_id"], servings))
        else:
            db().execute("INSERT INTO recipe_items (recipe_id, ocr_job_id, servings) VALUES (?,?,?)",
                         (recipe_id, job["id"], servings))
        return jsonify(recipe_detail(recipe_id)), 201
    food_id = data.get("food_id")
    if not food_id or not db().one("SELECT id FROM foods WHERE id=?", (food_id,)):
        raise ValidationError({"food_id": "unknown food"})
    existing = db().one("SELECT id FROM recipe_items WHERE recipe_id=? AND food_id=? ORDER BY id LIMIT 1",
                        (recipe_id, food_id)) if data.get("merge") else None
    if existing:
        db().execute("UPDATE recipe_items SET servings = servings + ? WHERE id=?", (servings, existing["id"]))
    else:
        db().execute("INSERT INTO recipe_items (recipe_id, food_id, servings) VALUES (?,?,?)",
                     (recipe_id, food_id, servings))
    return jsonify(recipe_detail(recipe_id)), 201


@bp.put("/api/items/<int:item_id>")
def update_item(item_id):
    item = db().one("SELECT * FROM recipe_items WHERE id=?", (item_id,))
    if not item:
        abort(404)
    data = body()
    if "servings" in data:
        db().execute("UPDATE recipe_items SET servings=? WHERE id=?", (parse_servings(data["servings"]), item_id))
    if data.get("food_id"):
        if not db().one("SELECT id FROM foods WHERE id=?", (data["food_id"],)):
            raise ValidationError({"food_id": "unknown food"})
        db().execute("UPDATE recipe_items SET food_id=?, ocr_job_id=NULL WHERE id=?", (data["food_id"], item_id))
    return jsonify(recipe_detail(item["recipe_id"]))


@bp.delete("/api/items/<int:item_id>")
def delete_item(item_id):
    item = db().one("SELECT * FROM recipe_items WHERE id=?", (item_id,))
    if not item:
        abort(404)
    db().execute("DELETE FROM recipe_items WHERE id=?", (item_id,))
    return jsonify(recipe_detail(item["recipe_id"]))


@bp.get("/api/recipes/<int:recipe_id>/shopping")
def shopping_list(recipe_id):
    recipe = recipe_detail(recipe_id)
    scale = request.args.get("scale", 1.0, type=float) or 1.0
    grouped = {}
    for it in recipe["items"]:
        if it["food_id"] is None:
            continue
        g = grouped.setdefault(it["food_id"], {
            "food_id": it["food_id"], "name": it["name"], "brand": it["brand"], "barcode": it["barcode"],
            "serving_size": it["serving_size"], "serving_unit": it["serving_unit"],
            "serving_desc": it["serving_desc"], "servings": 0.0})
        g["servings"] += it["servings"] * scale
    items = sorted(grouped.values(), key=lambda g: g["name"].lower())
    for g in items:
        g["servings"] = round(g["servings"], 2)
        g["amount"] = round(g["servings"] * g["serving_size"], 1) if g["serving_size"] else None
    return jsonify(recipe={"id": recipe["id"], "name": recipe["name"], "meals": recipe["meals"]},
                   scale=scale, items=items)


# ---------------------------------------------------------------------------
# OCR
# ---------------------------------------------------------------------------
def ocr_row(job):
    job = dict(job)
    job["result"] = json.loads(job.pop("result_json") or "null")
    job["image_url"] = f"/api/ocr/{job['id']}/image"
    return job


@bp.post("/api/ocr")
def create_ocr():
    """Capture a nutrition-label photo (from the webcam, or an uploaded file) and queue OCR."""
    cfg = current_app.config["BB"]
    form = request.form if request.files else body()
    path = Path(cfg.IMAGE_DIR) / f"label-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}.jpg"
    if "image" in request.files:
        request.files["image"].save(path)
    else:
        frame = current_app.camera.capture_still() if current_app.camera.enabled else None
        if frame is None:
            return jsonify(error="No camera frame available"), 503
        import cv2
        cv2.imwrite(str(path), frame, [cv2.IMWRITE_JPEG_QUALITY, 92])

    recipe_id = form.get("recipe_id") or None
    barcode = (form.get("barcode") or "").strip() or None
    cur = db().execute("INSERT INTO ocr_jobs (image_path, barcode, recipe_id) VALUES (?,?,?)",
                       (str(path), barcode, recipe_id))
    job_id = cur.lastrowid
    if recipe_id and form.get("servings"):
        db().execute("INSERT INTO recipe_items (recipe_id, food_id, ocr_job_id, servings) VALUES (?, NULL, ?, ?)",
                     (recipe_id, job_id, parse_servings(form.get("servings"))))
    current_app.ocr.notify()
    return jsonify(ocr_row(db().one("SELECT * FROM ocr_jobs WHERE id=?", (job_id,)))), 201


@bp.get("/api/ocr")
def list_ocr():
    show_all = request.args.get("all") == "1"
    where = "" if show_all else "WHERE status IN ('queued','running','done','failed')"
    jobs = db().query(f"SELECT * FROM ocr_jobs {where} ORDER BY id DESC LIMIT 50")
    return jsonify(jobs=[ocr_row(j) for j in jobs])


@bp.get("/api/ocr/<int:job_id>")
def get_ocr(job_id):
    job = db().one("SELECT * FROM ocr_jobs WHERE id=?", (job_id,))
    if not job:
        abort(404)
    out = ocr_row(job)
    out["pending_items"] = db().query("SELECT id, recipe_id, servings FROM recipe_items WHERE ocr_job_id=?",
                                      (job_id,))
    return jsonify(out)


@bp.get("/api/ocr/<int:job_id>/image")
def ocr_image(job_id):
    job = db().one("SELECT image_path FROM ocr_jobs WHERE id=?", (job_id,))
    if not job or not Path(job["image_path"]).exists():
        abort(404)
    return send_file(job["image_path"], mimetype="image/jpeg")


@bp.post("/api/ocr/<int:job_id>/save")
def save_ocr(job_id):
    """Create the food from the reviewed values and fill in any waiting recipe items."""
    job = db().one("SELECT * FROM ocr_jobs WHERE id=?", (job_id,))
    if not job:
        abort(404)
    data = body()
    if job["barcode"] and not data.get("barcode"):
        data["barcode"] = job["barcode"]
    food = clean_food(data)
    food_id = insert_food(food, source="ocr")
    db().execute("UPDATE ocr_jobs SET status='saved', food_id=? WHERE id=?", (food_id, job_id))
    db().execute("UPDATE recipe_items SET food_id=?, ocr_job_id=NULL WHERE ocr_job_id=?", (food_id, job_id))
    return jsonify(food=db().one("SELECT * FROM foods WHERE id=?", (food_id,)))


@bp.post("/api/ocr/<int:job_id>/dismiss")
def dismiss_ocr(job_id):
    db().execute("DELETE FROM recipe_items WHERE ocr_job_id=? AND food_id IS NULL", (job_id,))
    db().execute("UPDATE ocr_jobs SET status='dismissed' WHERE id=?", (job_id,))
    return jsonify(ok=True)


@bp.post("/api/ocr/<int:job_id>/retry")
def retry_ocr(job_id):
    db().execute("UPDATE ocr_jobs SET status='queued', error=NULL WHERE id=?", (job_id,))
    current_app.ocr.notify()
    return jsonify(ok=True)
