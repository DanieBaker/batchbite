"""Nutrition label OCR, run by a low-priority background worker.

Jobs live in the `ocr_jobs` table so a restart picks up where it left off.
Tesseract is run as a `nice`d subprocess so the UI stays responsive on a Pi.
"""
import json
import logging
import re
import shutil
import subprocess
import tempfile
import threading
from fractions import Fraction
from pathlib import Path

log = logging.getLogger(__name__)

try:
    import cv2
except ImportError:  # pragma: no cover
    cv2 = None

# Daily values (US FDA 2016 label rules) used to sanity-check OCR'd grams.
DAILY_VALUES = {"fat": 78, "sat_fat": 20, "sodium": 2300, "carbs": 275, "fiber": 28}

NUM = r"(\d+(?:\.\d+)?)"


# --------------------------------------------------------------------------
# Text parsing
# --------------------------------------------------------------------------
def _clean_text(text):
    t = text.replace("\r", "")
    # Common OCR confusions inside numbers: O/o -> 0, l/I -> 1 when next to digits
    t = re.sub(r"(?<=\d)[Oo]|[Oo](?=\d)", "0", t)
    t = re.sub(r"(?<=\d)[lI|]|[lI|](?=\d)", "1", t)
    t = re.sub(r"(?<=\d),(?=\d{1,2}\b)", ".", t)   # 2,5 g -> 2.5 g (EU decimals)
    t = re.sub(r"(?<=\d),(?=\d{3}\b)", "", t)        # 2,000 -> 2000
    t = re.sub(r"[ \t]+", " ", t)
    return t


def _amount_after(label_re, text, unit="g", skip_prefix=None):
    """Find `label number unit [pct%]` and return (value, pct or None)."""
    pattern = re.compile(
        label_re + r"[^\d\n]{0,12}?" + r"(?:\n[^\d\n]{0,6})?" + NUM + r"\s*(mg|mcg|g|9)?\b\s*(?:(\d{1,3})\s*%)?",
        re.IGNORECASE | re.MULTILINE,
    )
    for m in pattern.finditer(text):
        if skip_prefix:
            before = text[max(0, m.start() - 12):m.start()].lower()
            if re.search(skip_prefix, before):
                continue
        raw, got_unit, pct = m.group(1), (m.group(2) or "").lower(), m.group(3)
        if got_unit == "9":
            # "8 9" - a lone 9 after the number is almost always a misread "g"
            got_unit = "g"
        candidates = [float(raw)]
        if not got_unit and raw.endswith("9") and len(raw) > 1 and "." not in raw:
            # "8g" frequently OCRs as "89": also consider dropping the trailing 9
            candidates.append(float(raw[:-1]))
        factor = 1.0
        if got_unit == "mg" and unit == "g":
            factor = 1 / 1000.0
        elif got_unit == "mcg":
            factor = 1 / 1000.0 if unit == "mg" else 1 / 1e6
        elif got_unit == "g" and unit == "mg":
            factor = 1000.0
        candidates = [c * factor for c in candidates]
        return candidates[0], candidates, (int(pct) if pct else None)
    return None


def _pick_with_dv(key, found):
    value, candidates, pct = found
    dv = DAILY_VALUES.get(key)
    if dv and pct is not None and len(candidates) > 1:
        target = dv * pct / 100.0
        return min(candidates, key=lambda c: abs(c - target))
    if len(candidates) > 1:
        # Without a %DV, prefer the shorter reading for implausibly large gram values
        if candidates[0] > 100 and key != "sodium":
            return candidates[1]
    return value


def _parse_serving(text):
    m = re.search(r"serving\s*size[:\s]*([^\n(]*?)\s*\(\s*" + NUM + r"\s*(g|ml|mL|oz)\s*\)",
                  text, re.IGNORECASE)
    if m:
        return (m.group(1).strip() or None), float(m.group(2)), m.group(3).lower()
    m = re.search(r"serving\s*size[:\s]*" + NUM + r"\s*(g|ml)\b", text, re.IGNORECASE)
    if m:
        return None, float(m.group(1)), m.group(2).lower()
    m = re.search(r"serving\s*size[:\s]*([^\n]+)", text, re.IGNORECASE)
    if m:
        return m.group(1).strip()[:40] or None, None, None
    return None, None, None


def _parse_servings_per_container(text):
    m = re.search(r"(?:about\s*)?" + NUM + r"\s*servings?\s*per\s*container", text, re.IGNORECASE)
    if not m:
        m = re.search(r"servings?\s*per\s*container[^\d\n]{0,10}" + NUM, text, re.IGNORECASE)
    return float(m.group(1)) if m else None


def parse_label(text):
    """Extract nutrition values from OCR text. Returns a dict suitable for the food form."""
    t = _clean_text(text)
    out = {}

    # Calories: "Calories 230" (possibly on the next line); skip "calories from fat"
    for m in re.finditer(r"calories(?!\s*from)[^\d\n]{0,15}(?:\n\s*)?(\d{1,4})\b", t, re.IGNORECASE):
        out["calories"] = float(m.group(1))
        break
    if "calories" not in out:
        m = re.search(r"(\d{1,4})\s*kcal", t, re.IGNORECASE)
        if m:
            out["calories"] = float(m.group(1))

    specs = [
        ("sat_fat", r"(?:saturated\s*fat|sat\.?\s*fat|saturates)", "g", None),
        ("fat", r"(?:total\s*fat|^\s*fat\b)", "g", None),
        ("sodium", r"sodium", "mg", None),
        ("carbs", r"(?:total\s*carb\w*|carbohydrates?)", "g", None),
        ("fiber", r"(?:dietary\s*fib\w*|fib(?:er|re))", "g", None),
        ("sugar", r"(?:total\s*sugars?|sugars?)", "g", r"(added|includes|incl)\s*\S*\s*$"),
        ("protein", r"protein", "g", None),
    ]
    for key, label, unit, skip in specs:
        found = _amount_after(label, t, unit=unit, skip_prefix=skip)
        if found:
            out[key] = _pick_with_dv(key, found)

    if "sodium" not in out:
        found = _amount_after(r"salt", t, unit="g")
        if found:
            out["sodium"] = round(found[0] * 400)  # salt (g) -> sodium (mg)

    desc, size, unit = _parse_serving(t)
    if desc:
        out["serving_desc"] = desc
    if size:
        out["serving_size"] = size
        out["serving_unit"] = unit
    elif re.search(r"per\s*100\s*(g|ml)", t, re.IGNORECASE):
        # EU-style label: values are per 100 g / ml
        unit = re.search(r"per\s*100\s*(g|ml)", t, re.IGNORECASE).group(1).lower()
        out["serving_size"] = 100.0
        out["serving_unit"] = unit
        out.setdefault("serving_desc", f"100 {unit}")
    spc = _parse_servings_per_container(t)
    if spc:
        out["servings_per_container"] = spc
    return out


# --------------------------------------------------------------------------
# Image processing / tesseract
# --------------------------------------------------------------------------
def preprocess_variants(image_path):
    """Yield preprocessed grayscale images to try, best guess first."""
    img = cv2.imread(str(image_path))
    if img is None:
        raise ValueError(f"cannot read image {image_path}")
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape
    if w < 1800:
        scale = 1800 / w
        gray = cv2.resize(gray, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_CUBIC)
    gray = cv2.bilateralFilter(gray, 7, 50, 50)
    _, otsu = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    yield "otsu", otsu
    adaptive = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                     cv2.THRESH_BINARY, 31, 10)
    yield "adaptive", adaptive


def run_tesseract(image, tesseract_cmd="tesseract", nice=10, psm=6):
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
        path = tmp.name
    try:
        cv2.imwrite(path, image)
        cmd = [tesseract_cmd, path, "stdout", "--psm", str(psm), "-l", "eng"]
        if nice and shutil.which("nice"):
            cmd = ["nice", "-n", str(nice)] + cmd
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or "tesseract failed")
        return proc.stdout
    finally:
        Path(path).unlink(missing_ok=True)


def score(parsed):
    keys = ("calories", "protein", "carbs", "fat")
    return sum(2 for k in keys if k in parsed) + sum(1 for k in parsed if k not in keys)


def ocr_image(image_path, tesseract_cmd="tesseract", nice=10):
    """Try a few preprocessing/segmentation combos; stop once all macros are found."""
    best = (-1, {}, "")
    for name, img in preprocess_variants(image_path):
        for psm in (6, 4):
            text = run_tesseract(img, tesseract_cmd, nice, psm)
            parsed = parse_label(text)
            s = score(parsed)
            log.info("ocr %s psm%d -> %s", name, psm, sorted(parsed))
            if s > best[0]:
                best = (s, parsed, text)
            if all(k in parsed for k in ("calories", "protein", "carbs", "fat")):
                return parsed, text
    return best[1], best[2]


class OcrWorker:
    def __init__(self, db, tesseract_cmd="tesseract", nice=10, enabled=True):
        self.db = db
        self.tesseract_cmd = tesseract_cmd
        self.nice = nice
        self.enabled = enabled and cv2 is not None and shutil.which(tesseract_cmd) is not None
        self._wake = threading.Event()
        self._thread = None

    def start(self):
        if not self.enabled:
            log.warning("OCR disabled (tesseract or OpenCV not available)")
            return
        self.db.execute("UPDATE ocr_jobs SET status='queued' WHERE status='running'")
        self._thread = threading.Thread(target=self._loop, name="ocr", daemon=True)
        self._thread.start()

    def notify(self):
        self._wake.set()

    def _loop(self):
        while True:
            job = self.db.one("SELECT * FROM ocr_jobs WHERE status='queued' ORDER BY id LIMIT 1")
            if not job:
                self._wake.wait(timeout=30)
                self._wake.clear()
                continue
            self.process(job)

    def process(self, job):
        self.db.execute("UPDATE ocr_jobs SET status='running' WHERE id=?", (job["id"],))
        try:
            parsed, text = ocr_image(job["image_path"], self.tesseract_cmd, self.nice)
            if not any(k in parsed for k in ("calories", "protein", "carbs", "fat")):
                raise ValueError("no nutrition values found in the photo")
            self.db.execute(
                "UPDATE ocr_jobs SET status='done', raw_text=?, result_json=?, error=NULL, "
                "finished_at=datetime('now') WHERE id=?",
                (text, json.dumps(parsed), job["id"]),
            )
        except Exception as exc:  # keep the worker alive whatever happens
            log.exception("OCR job %s failed", job["id"])
            self.db.execute(
                "UPDATE ocr_jobs SET status='failed', error=?, finished_at=datetime('now') WHERE id=?",
                (str(exc), job["id"]),
            )
