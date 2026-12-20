import io

from PIL import Image

from conftest import BEANS, RICE


def make_food(client, data):
    res = client.post("/api/foods", json=data)
    assert res.status_code == 201, res.json
    return res.json


def test_macros_required(client):
    res = client.post("/api/foods", json={"name": "Mystery", "calories": 100})
    assert res.status_code == 400
    assert set(res.json["fields"]) == {"protein", "carbs", "fat"}


def test_edit_food_partial_keeps_required(client):
    food = make_food(client, BEANS)
    res = client.put(f"/api/foods/{food['id']}", json={"protein": 8})
    assert res.status_code == 200 and res.json["protein"] == 8
    res = client.put(f"/api/foods/{food['id']}", json={"protein": ""})
    assert res.status_code == 400


def test_barcode_lookup_normalizes(client):
    food = make_food(client, BEANS)
    # EAN-13 form of the UPC-A, as most scanners report it
    res = client.get("/api/foods/barcode/0012345678905")
    assert res.status_code == 200 and res.json["food"]["id"] == food["id"]
    assert client.get("/api/foods/barcode/999").status_code == 404


def test_search(client):
    make_food(client, BEANS)
    make_food(client, RICE)
    res = client.get("/api/foods?q=bla bea")
    assert [f["name"] for f in res.json["foods"]] == ["Black beans"]
    res = client.get("/api/foods?q=acme")
    assert len(res.json["foods"]) == 1


def test_cook_finish_and_per_meal(client):
    beans = make_food(client, BEANS)
    rice = make_food(client, RICE)
    r = client.post("/api/recipes", json={"name": "Burrito bowls"}).json
    client.post(f"/api/recipes/{r['id']}/items", json={"food_id": beans["id"], "servings": 7})
    client.post(f"/api/recipes/{r['id']}/items", json={"food_id": rice["id"], "servings": 8})
    # scanning a second can merges into the same line
    r = client.post(f"/api/recipes/{r['id']}/items",
                    json={"food_id": beans["id"], "servings": 3.5, "merge": True}).json
    assert len(r["items"]) == 2
    assert r["totals"]["calories"] == round(110 * 10.5 + 130 * 8)

    bad = client.post(f"/api/recipes/{r['id']}/finish", json={"meals": 0})
    assert bad.status_code == 400
    done = client.post(f"/api/recipes/{r['id']}/finish", json={"meals": 6}).json
    assert done["status"] == "done"
    assert done["per_meal"]["calories"] == round((110 * 10.5 + 130 * 8) / 6)
    assert done["per_meal"]["protein"] == round((7 * 10.5 + 2.7 * 8) / 6, 1)

    shop = client.get(f"/api/recipes/{r['id']}/shopping?scale=2").json
    beans_line = next(i for i in shop["items"] if i["name"] == "Black beans")
    assert beans_line["servings"] == 21 and beans_line["amount"] == 21 * 130

    # Cook again copies ingredients into a new in-progress recipe
    again = client.post("/api/recipes", json={"based_on": r["id"]}).json
    assert again["status"] == "cooking" and len(again["items"]) == 2 and again["based_on"] == r["id"]


def test_food_edit_updates_recipe_totals(client):
    beans = make_food(client, BEANS)
    r = client.post("/api/recipes", json={}).json
    client.post(f"/api/recipes/{r['id']}/items", json={"food_id": beans["id"], "servings": 2})
    client.put(f"/api/foods/{beans['id']}", json={"calories": 120})
    assert client.get(f"/api/recipes/{r['id']}").json["totals"]["calories"] == 240
    assert client.delete(f"/api/foods/{beans['id']}").status_code == 409


def test_ocr_flow_with_pending_item(client, app):
    r = client.post("/api/recipes", json={"name": "Chili"}).json
    img = io.BytesIO()
    Image.new("RGB", (40, 40), "white").save(img, "JPEG")
    img.seek(0)
    job = client.post("/api/ocr", data={"image": (img, "label.jpg"), "barcode": "0099887766",
                                        "recipe_id": str(r["id"])},
                      content_type="multipart/form-data").json
    assert job["status"] == "queued"
    r = client.post(f"/api/recipes/{r['id']}/items", json={"ocr_job_id": job["id"], "servings": 4}).json
    assert r["pending"] == 1 and r["totals"]["calories"] == 0
    assert client.get("/api/status").json["ocr"]["queued"] == 1
    # unknown barcode reports the queued label
    nf = client.get("/api/foods/barcode/99887766")
    assert nf.status_code == 404 and nf.json["pending_ocr"]["id"] == job["id"]

    # pretend the worker finished
    app.db.execute("UPDATE ocr_jobs SET status='done', result_json='{\"calories\": 200}' WHERE id=?", (job["id"],))
    assert client.get(f"/api/ocr/{job['id']}").json["result"]["calories"] == 200

    res = client.post(f"/api/ocr/{job['id']}/save", json={"name": "Canned chili", "calories": 200,
                                                          "protein": 10, "carbs": 25, "fat": 6})
    assert res.status_code == 200
    food = res.json["food"]
    assert food["source"] == "ocr" and food["barcode"] == "0099887766"
    r = client.get(f"/api/recipes/{r['id']}").json
    assert r["pending"] == 0 and r["totals"]["calories"] == 800
    assert client.get("/api/foods/barcode/099887766").status_code == 200


def test_dismiss_removes_placeholder(client):
    r = client.post("/api/recipes", json={}).json
    img = io.BytesIO()
    Image.new("RGB", (10, 10)).save(img, "JPEG")
    img.seek(0)
    job = client.post("/api/ocr", data={"image": (img, "l.jpg"), "recipe_id": str(r["id"]), "servings": "2"},
                      content_type="multipart/form-data").json
    assert client.get(f"/api/recipes/{r['id']}").json["pending"] == 1
    client.post(f"/api/ocr/{job['id']}/dismiss")
    assert client.get(f"/api/recipes/{r['id']}").json["items"] == []


def test_index_served(client):
    res = client.get("/")
    assert res.status_code == 200 and b"BatchBite" in res.data
