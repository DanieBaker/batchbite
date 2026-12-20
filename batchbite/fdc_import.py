"""Seed the food database from USDA FoodData Central (FDC) CSV downloads.

FDC is the US government's open nutrition database. Its *Branded Foods* set
holds label data, including the UPC/GTIN barcode, for several hundred thousand
US products. *SR Legacy* and *Foundation Foods* cover generic ingredients such
as "chicken breast, raw" or "rice, white, cooked".

Usage:
    python -m batchbite.fdc_import --download            # fetch the latest zips and import
    python -m batchbite.fdc_import path/to/FoodData_Central_branded_food_csv_*.zip
    python -m batchbite.fdc_import extracted_dir/ --limit 5000

Re-running is safe: rows are upserted by FDC id, and foods you entered or
edited yourself (source user/ocr) are never touched.
"""
import argparse
import csv
import io
import re
import sqlite3
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

from .config import Config
from .db import Database
from .nutrition import normalize_barcode

DOWNLOAD_PAGE = "https://fdc.nal.usda.gov/download-datasets"
DATASET_BASE = "https://fdc.nal.usda.gov/fdc-datasets/"
DATASETS = ("sr_legacy_food", "foundation_food", "branded_food")

# FDC nutrient ids -> our keys. Energy has several ids depending on data type.
NUTRIENT_IDS = {
    1008: "calories", 2047: "calories_atwater_gen", 2048: "calories_atwater_spec",
    1003: "protein", 1005: "carbs", 1050: "carbs_sum", 1004: "fat",
    1079: "fiber", 2000: "sugar", 1063: "sugar_nlea", 1258: "sat_fat", 1093: "sodium",
}
DATA_TYPES = {"branded_food": "fdc_branded", "sr_legacy_food": "fdc_sr_legacy",
              "foundation_food": "fdc_foundation"}

csv.field_size_limit(sys.maxsize)


# ---------------------------------------------------------------------------
# Locating / downloading files
# ---------------------------------------------------------------------------
def find_latest_urls(page_url=DOWNLOAD_PAGE):
    """Scrape the FDC download page for the newest CSV zip of each dataset."""
    req = urllib.request.Request(page_url, headers={"User-Agent": "batchbite-importer"})
    html = urllib.request.urlopen(req, timeout=60).read().decode("utf-8", "ignore")
    urls = {}
    for name in DATASETS:
        matches = re.findall(r"FoodData_Central_%s_csv_([\d-]+)\.zip" % name, html)
        if matches:
            latest = max(matches)
            urls[name] = f"{DATASET_BASE}FoodData_Central_{name}_csv_{latest}.zip"
    return urls


def download(url, dest_dir):
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / url.rsplit("/", 1)[-1]
    if dest.exists() and dest.stat().st_size > 0:
        print(f"  using cached {dest}")
        return dest
    print(f"  downloading {url}")
    tmp = dest.with_suffix(".part")
    req = urllib.request.Request(url, headers={"User-Agent": "batchbite-importer"})
    with urllib.request.urlopen(req, timeout=120) as resp, open(tmp, "wb") as fh:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        while chunk := resp.read(1 << 20):
            fh.write(chunk)
            done += len(chunk)
            if total:
                print(f"\r  {done / total:6.1%} of {total / 1e6:.0f} MB", end="", flush=True)
    print()
    tmp.rename(dest)
    return dest


class Source:
    """A dataset given as a zip file or an extracted directory."""

    def __init__(self, path):
        self.path = Path(path)
        self.zip = zipfile.ZipFile(self.path) if self.path.is_file() else None

    def _find(self, filename):
        if self.zip:
            for n in self.zip.namelist():
                if n.rsplit("/", 1)[-1] == filename:
                    return n
            return None
        hits = sorted(self.path.rglob(filename))
        return hits[0] if hits else None

    def has(self, filename):
        return self._find(filename) is not None

    def rows(self, filename):
        loc = self._find(filename)
        if loc is None:
            return iter(())
        if self.zip:
            fh = io.TextIOWrapper(self.zip.open(loc), encoding="utf-8", newline="")
        else:
            fh = open(loc, encoding="utf-8", newline="")
        return csv.DictReader(fh)


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------
def _f(val):
    try:
        return float(val) if val not in (None, "") else None
    except ValueError:
        return None


def nice_name(text):
    text = (text or "").strip()
    if text.isupper():
        text = text.title()
    return re.sub(r"\s+", " ", text)


def import_source(db, source, limit=None, progress=print):
    """Import one dataset (zip/dir). Returns number of foods written."""
    stage = sqlite3.connect(":memory:" if limit else "", isolation_level=None)  # "" = temp file
    stage.executescript("""
        PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;
        CREATE TABLE food (fdc_id INTEGER PRIMARY KEY, data_type TEXT, description TEXT);
        CREATE TABLE branded (fdc_id INTEGER PRIMARY KEY, brand TEXT, gtin TEXT,
                              serving_size REAL, serving_unit TEXT, household TEXT);
        CREATE TABLE nut (fdc_id INTEGER, key TEXT, amount REAL);
    """)

    t0 = time.time()
    rows = []
    for r in source.rows("food.csv"):
        if r["data_type"] in DATA_TYPES:
            rows.append((int(r["fdc_id"]), r["data_type"], r["description"]))
            if limit and len(rows) >= limit:
                break
    stage.execute("BEGIN")
    stage.executemany("INSERT OR REPLACE INTO food VALUES (?,?,?)", rows)
    stage.execute("COMMIT")
    progress(f"  {len(rows):,} foods")
    if not rows:
        return 0

    if source.has("branded_food.csv"):
        batch = []
        stage.execute("BEGIN")
        for r in source.rows("branded_food.csv"):
            brand = r.get("brand_name") or r.get("brand_owner") or ""
            batch.append((int(r["fdc_id"]), nice_name(brand), r.get("gtin_upc"),
                          _f(r.get("serving_size")), (r.get("serving_size_unit") or "").strip(),
                          (r.get("household_serving_fulltext") or "").strip()))
            if len(batch) >= 50000:
                stage.executemany("INSERT OR REPLACE INTO branded VALUES (?,?,?,?,?,?)", batch)
                batch.clear()
        stage.executemany("INSERT OR REPLACE INTO branded VALUES (?,?,?,?,?,?)", batch)
        stage.execute("COMMIT")
        progress("  branded details loaded")

    wanted = {str(k): v for k, v in NUTRIENT_IDS.items()}
    known = None
    if limit:
        known = {r[0] for r in rows}
    batch, n = [], 0
    stage.execute("BEGIN")
    for r in source.rows("food_nutrient.csv"):
        key = wanted.get(r["nutrient_id"])
        if key is None:
            continue
        fid = int(r["fdc_id"])
        if known is not None and fid not in known:
            continue
        amt = _f(r["amount"])
        if amt is None:
            continue
        batch.append((fid, key, amt))
        n += 1
        if len(batch) >= 100000:
            stage.executemany("INSERT INTO nut VALUES (?,?,?)", batch)
            batch.clear()
            progress(f"\r  {n:,} nutrient values", end="")
    stage.executemany("INSERT INTO nut VALUES (?,?,?)", batch)
    stage.execute("COMMIT")
    progress(f"\r  {n:,} nutrient values")
    stage.execute("CREATE INDEX nut_fdc ON nut(fdc_id)")

    pivot = stage.execute("""
        SELECT f.fdc_id, f.data_type, f.description,
               b.brand, b.gtin, b.serving_size, b.serving_unit, b.household,
               group_concat(n.key || '=' || n.amount, ';')
        FROM food f
        LEFT JOIN branded b ON b.fdc_id = f.fdc_id
        JOIN nut n ON n.fdc_id = f.fdc_id
        GROUP BY f.fdc_id
    """)

    conn = db.connect()
    written = skipped = 0
    batch = []
    sql = """
        INSERT INTO foods (name, brand, barcode, barcode_norm, serving_size, serving_unit, serving_desc,
                           calories, protein, carbs, fat, fiber, sugar, sat_fat, sodium, source, fdc_id)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(fdc_id) WHERE fdc_id IS NOT NULL DO UPDATE SET
            name=excluded.name, brand=excluded.brand, barcode=excluded.barcode,
            barcode_norm=excluded.barcode_norm, serving_size=excluded.serving_size,
            serving_unit=excluded.serving_unit, serving_desc=excluded.serving_desc,
            calories=excluded.calories, protein=excluded.protein, carbs=excluded.carbs,
            fat=excluded.fat, fiber=excluded.fiber, sugar=excluded.sugar,
            sat_fat=excluded.sat_fat, sodium=excluded.sodium, updated_at=datetime('now')
        WHERE foods.source LIKE 'fdc_%'
    """
    for fid, dtype, desc, brand, gtin, ssize, sunit, household, nuts in pivot:
        food = build_food(fid, dtype, desc, brand, gtin, ssize, sunit, household, nuts)
        if food is None:
            skipped += 1
            continue
        batch.append(food)
        if len(batch) >= 5000:
            conn.executemany(sql, batch)
            conn.commit()
            written += len(batch)
            batch.clear()
            progress(f"\r  {written:,} foods written", end="")
    conn.executemany(sql, batch)
    conn.commit()
    written += len(batch)
    conn.close()
    progress(f"\r  {written:,} foods written, {skipped:,} skipped (missing energy/macros) "
             f"in {time.time() - t0:.0f}s")
    return written


def build_food(fid, dtype, desc, brand, gtin, ssize, sunit, household, nuts):
    """Turn one FDC record (nutrients per 100 g/ml) into a per-serving food row."""
    per100 = {}
    for part in (nuts or "").split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            per100[k] = float(v)

    kcal = per100.get("calories")
    if kcal is None:
        kcal = per100.get("calories_atwater_spec", per100.get("calories_atwater_gen"))
    carbs = per100.get("carbs", per100.get("carbs_sum"))
    sugar = per100.get("sugar", per100.get("sugar_nlea"))
    protein, fat = per100.get("protein"), per100.get("fat")
    macros = [protein, carbs, fat]
    if sum(m is not None for m in macros) < 2:
        return None
    protein, carbs, fat = (m or 0.0 for m in macros)
    if kcal is None:
        kcal = 4 * protein + 4 * carbs + 9 * fat

    unit = (sunit or "").lower()
    unit = {"grm": "g", "mlt": "ml", "gm": "g"}.get(unit, unit)
    if dtype == "branded_food" and ssize and ssize > 0 and unit in ("g", "ml"):
        factor = ssize / 100.0
        serving_desc = household or None
    else:
        ssize, unit, factor = 100.0, "g", 1.0
        serving_desc = "100 g"

    def scaled(v):
        return None if v is None else round(v * factor, 3)

    barcode = (gtin or "").strip() or None
    return (
        nice_name(desc), brand or None, barcode, normalize_barcode(barcode),
        ssize, unit, serving_desc,
        scaled(kcal), scaled(protein), scaled(carbs), scaled(fat),
        scaled(per100.get("fiber")), scaled(sugar), scaled(per100.get("sat_fat")),
        scaled(per100.get("sodium")),
        DATA_TYPES[dtype], fid,
    )


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("sources", nargs="*", help="FDC CSV zip files, extracted folders, or URLs")
    ap.add_argument("--download", action="store_true",
                    help="download the latest SR Legacy, Foundation and Branded CSV zips")
    ap.add_argument("--skip-branded", action="store_true",
                    help="with --download, skip the large (~430 MB) Branded Foods set")
    ap.add_argument("--db", default=str(Config.DB_PATH))
    ap.add_argument("--cache", default=str(Config.DATA_DIR / "fdc"), help="download folder")
    ap.add_argument("--limit", type=int, help="import at most N foods per dataset (testing)")
    args = ap.parse_args(argv)

    sources = list(args.sources)
    if args.download:
        print(f"Looking up latest datasets on {DOWNLOAD_PAGE}")
        urls = find_latest_urls()
        if args.skip_branded:
            urls.pop("branded_food", None)
        if not urls:
            sys.exit("Could not find dataset links; download the CSV zips manually and pass their paths.")
        sources.extend(urls[k] for k in DATASETS if k in urls)
    if not sources:
        ap.error("give dataset paths/URLs or --download")

    Path(args.db).parent.mkdir(parents=True, exist_ok=True)
    db = Database(args.db)
    total = 0
    for src in sources:
        if re.match(r"https?://", src):
            src = download(src, args.cache)
        print(f"Importing {src}")
        total += import_source(db, Source(src), limit=args.limit,
                               progress=lambda *a, **k: print(*a, **k, flush=True))
    with db.connect() as conn:
        conn.execute("INSERT INTO foods_fts(foods_fts) VALUES ('optimize')")
        conn.execute("ANALYZE")
    print(f"Done: {total:,} foods imported into {args.db}")


if __name__ == "__main__":
    main()
