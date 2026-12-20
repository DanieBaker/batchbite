import csv
import io
import zipfile

from batchbite.db import Database
from batchbite.fdc_import import Source, import_source


def write_csv(zf, name, header, rows):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    w.writerows(rows)
    zf.writestr(f"FoodData_Central_test/{name}", buf.getvalue())


def make_zip(path):
    with zipfile.ZipFile(path, "w") as zf:
        write_csv(zf, "food.csv", ["fdc_id", "data_type", "description", "food_category_id", "publication_date"], [
            [1001, "branded_food", "ORGANIC BLACK BEANS", "", "2024-01-01"],
            [1002, "sr_legacy_food", "Rice, white, long-grain, cooked", "", "2019-04-01"],
            [1003, "branded_food", "MYSTERY SNACK", "", "2024-01-01"],          # no nutrients -> skipped
            [1004, "survey_fndds_food", "Ignored survey food", "", "2024-01-01"],
        ])
        write_csv(zf, "branded_food.csv", ["fdc_id", "brand_owner", "brand_name", "gtin_upc", "serving_size",
                                           "serving_size_unit", "household_serving_fulltext"], [
            [1001, "Acme Foods Inc.", "ACME", "00012345678905", "130", "g", "1/2 cup"],
            [1003, "Snackco", "", "0000111", "28", "g", "1 bag"],
        ])
        nutrients = [
            # per 100 g
            (1001, 1008, 85), (1001, 1003, 5.38), (1001, 1005, 15.4), (1001, 1004, 0.38), (1001, 1093, 108),
            (1002, 1008, 130), (1002, 1003, 2.69), (1002, 1005, 28.2), (1002, 1004, 0.28),
            (1003, 1003, 1),
        ]
        write_csv(zf, "food_nutrient.csv", ["id", "fdc_id", "nutrient_id", "amount"],
                  [[i, f, n, a] for i, (f, n, a) in enumerate(nutrients)])


def test_import(tmp_path):
    zpath = tmp_path / "fdc.zip"
    make_zip(zpath)
    db = Database(tmp_path / "t.db")
    n = import_source(db, Source(zpath), progress=lambda *a, **k: None)
    assert n == 2
    beans = db.one("SELECT * FROM foods WHERE fdc_id=1001")
    assert beans["name"] == "Organic Black Beans" and beans["brand"] == "Acme"
    assert beans["barcode_norm"] == "12345678905"
    assert beans["serving_size"] == 130 and beans["serving_desc"] == "1/2 cup"
    assert round(beans["calories"], 1) == 110.5          # 85 kcal/100g * 1.3
    assert round(beans["sodium"]) == 140
    rice = db.one("SELECT * FROM foods WHERE fdc_id=1002")
    assert rice["serving_size"] == 100 and rice["source"] == "fdc_sr_legacy"

    # A user-edited food survives a re-import; others are updated in place
    db.execute("UPDATE foods SET calories=999, source='user' WHERE fdc_id=1001")
    import_source(db, Source(zpath), progress=lambda *a, **k: None)
    assert db.one("SELECT calories FROM foods WHERE fdc_id=1001")["calories"] == 999
    assert db.one("SELECT count(*) n FROM foods")["n"] == 2
    # search index is populated
    assert db.one("SELECT count(*) n FROM foods_fts WHERE foods_fts MATCH 'rice'")["n"] == 1
