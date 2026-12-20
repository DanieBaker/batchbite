"""Nutrient definitions and calculation helpers."""
import re

# key, label, unit, required
NUTRIENTS = [
    ("calories", "Calories", "kcal", True),
    ("protein", "Protein", "g", True),
    ("carbs", "Carbs", "g", True),
    ("fat", "Fat", "g", True),
    ("fiber", "Fiber", "g", False),
    ("sugar", "Sugar", "g", False),
    ("sat_fat", "Sat. fat", "g", False),
    ("sodium", "Sodium", "mg", False),
]
NUTRIENT_KEYS = [n[0] for n in NUTRIENTS]
REQUIRED_KEYS = [n[0] for n in NUTRIENTS if n[3]]

FOOD_TEXT_FIELDS = ["name", "brand", "barcode", "serving_unit", "serving_desc"]
FOOD_NUM_FIELDS = ["serving_size"] + NUTRIENT_KEYS


def normalize_barcode(code):
    """Canonical form for UPC/EAN/GTIN comparison.

    Scanners report a UPC-A as 12 digits or as a 13-digit EAN with a leading 0,
    and FoodData Central stores GTIN-14s padded with zeros. Stripping leading
    zeros makes all of these compare equal.
    """
    if code is None:
        return None
    digits = re.sub(r"\D", "", str(code))
    if not digits:
        return None
    stripped = digits.lstrip("0")
    return stripped or "0"


class ValidationError(ValueError):
    def __init__(self, errors):
        super().__init__("; ".join(f"{k}: {v}" for k, v in errors.items()))
        self.errors = errors


def clean_food(data, partial=False):
    """Validate and coerce user-supplied food data. Macros are required."""
    errors = {}
    out = {}
    for key in FOOD_TEXT_FIELDS:
        if key in data:
            val = data[key]
            val = "" if val is None else str(val).strip()
            out[key] = val or None
    for key in FOOD_NUM_FIELDS:
        if key not in data:
            continue
        val = data[key]
        if val is None or (isinstance(val, str) and not val.strip()):
            out[key] = None
            continue
        try:
            num = float(val)
        except (TypeError, ValueError):
            errors[key] = "must be a number"
            continue
        if num < 0:
            errors[key] = "cannot be negative"
            continue
        out[key] = num

    if not partial or "name" in data:
        if not out.get("name"):
            errors["name"] = "required"
    for key in REQUIRED_KEYS:
        if not partial or key in data:
            if out.get(key) is None and key not in errors:
                errors[key] = "required"
    if out.get("serving_size") is not None and out["serving_size"] <= 0:
        errors["serving_size"] = "must be greater than 0"
    if "barcode" in out:
        out["barcode_norm"] = normalize_barcode(out["barcode"])
    if errors:
        raise ValidationError(errors)
    return out


def empty_totals():
    return {k: 0.0 for k in NUTRIENT_KEYS}


def item_nutrition(food, servings):
    """Nutrients contributed by `servings` servings of `food` (a mapping)."""
    return {k: (food[k] or 0.0) * servings for k in NUTRIENT_KEYS}


def add_into(totals, values):
    for k in NUTRIENT_KEYS:
        totals[k] += values.get(k) or 0.0
    return totals


def divide(totals, n):
    n = n if n and n > 0 else 1
    return {k: v / n for k, v in totals.items()}


def rounded(values):
    out = {}
    for k, v in values.items():
        if k in ("calories", "sodium"):
            out[k] = round(v)
        else:
            out[k] = round(v, 1)
    return out
