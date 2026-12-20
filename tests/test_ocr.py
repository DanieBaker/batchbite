import shutil

import pytest

from batchbite.ocr import ocr_image, parse_label

US_LABEL = """Nutrition Facts
8 servings per container
Serving size 2/3 cup (55g)
Amount per serving
Calories
230
% Daily Value*
Total Fat 89 10%
Saturated Fat 1g 5%
Trans Fat 0g
Cholesterol Omg 0%
Sodium 160mg 7%
Total Carbohydrate 37g 13%
Dietary Fiber 4g 14%
Total Sugars 12g
Includes 10g Added Sugars 20%
Protein 3g
* 2,000 calories a day is used for general nutrition advice."""


def test_us_label():
    r = parse_label(US_LABEL)
    assert r["calories"] == 230
    assert r["fat"] == 8          # "89" corrected via the %DV
    assert r["sat_fat"] == 1
    assert r["sodium"] == 160
    assert r["carbs"] == 37
    assert r["fiber"] == 4
    assert r["sugar"] == 12       # not the "10g Added Sugars"
    assert r["protein"] == 3
    assert (r["serving_desc"], r["serving_size"], r["serving_unit"]) == ("2/3 cup", 55, "g")
    assert r["servings_per_container"] == 8


def test_eu_label():
    r = parse_label("""Nutrition per 100g
Energy 1046kJ / 250kcal
Fat 8,5 g
of which saturates 1,2 g
Carbohydrate 30 g
of which sugars 5 g
Fibre 3 g
Protein 10 g
Salt 0,5 g""")
    assert r == {"calories": 250, "fat": 8.5, "sat_fat": 1.2, "carbs": 30, "sugar": 5, "fiber": 3,
                 "protein": 10, "sodium": 200, "serving_size": 100, "serving_unit": "g",
                 "serving_desc": "100 g"}


def test_calories_from_fat_ignored():
    r = parse_label("Calories from Fat 70\nCalories 250\nTotal Fat 8g")
    assert r["calories"] == 250


@pytest.mark.skipif(not shutil.which("tesseract"), reason="tesseract not installed")
def test_real_tesseract(tmp_path):
    """Render a simple label and read it back through the full OCR pipeline."""
    import cv2
    import numpy as np
    lines = ["Nutrition Facts", "Serving size 1 cup (240g)", "Calories 310", "Total Fat 12g 15%",
             "Saturated Fat 3g 15%", "Sodium 480mg 21%", "Total Carbohydrate 30g 11%",
             "Dietary Fiber 6g 21%", "Total Sugars 5g", "Protein 21g"]
    img = np.full((60 + 50 * len(lines), 900, 3), 255, np.uint8)
    for i, line in enumerate(lines):
        cv2.putText(img, line, (30, 60 + 50 * i), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (0, 0, 0), 2, cv2.LINE_AA)
    path = tmp_path / "label.png"
    cv2.imwrite(str(path), img)
    parsed, text = ocr_image(path, nice=0)
    assert parsed["calories"] == 310, text
    assert parsed["protein"] == 21 and parsed["carbs"] == 30 and parsed["fat"] == 12, text
