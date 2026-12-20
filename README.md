# BatchBite

Track nutrition while you bulk cook, on a Raspberry Pi with a touch screen and a USB webcam.

1. **Start a batch** and scan each ingredient's barcode with the webcam as you add it.
   Enter how many servings you used, or switch to grams.
2. Unknown barcode? Choose one of:
   - **Photo of the nutrition table.** The photo is read with OCR in the background
     while you keep cooking. The ingredient sits in the batch as a placeholder until you
     review the values and save them.
   - **Enter the nutrition yourself.** Calories, protein, carbs and fat are required.
   - **Search the database by name.** You can then attach the barcode to the food you
     pick, so it scans next time.
3. **Finish:** say how many meals the batch made, and you get the nutrition per meal.
4. **Saved recipes** keep the ingredients and amounts. Each recipe has a **shopping list**
   that you can scale to a different number of meals, and a **Cook again** button that
   starts a new batch from it.

Every screen works by touch. Text and number fields open an on-screen keyboard, so you
don't need a physical keyboard.

## How it works

| Part | Choice |
|---|---|
| Server | Python 3, Flask, served by waitress (`run.py`) |
| Storage | SQLite (`data/batchbite.db`), with FTS5 full-text search on food names |
| Barcodes | The server reads the webcam with OpenCV and decodes barcodes with zbar (`pyzbar`), falling back to OpenCV's own barcode detector. The browser shows an MJPEG preview, so it never needs camera permission. The camera only runs while a camera screen is open. |
| OCR | Tesseract, run by a background worker thread at low CPU priority (`nice`). Jobs are stored in the database, so they survive a restart. The parser understands US "Nutrition Facts" labels and EU per-100 g labels. It fixes some common OCR errors, such as "8g" read as "89", by checking values against the % Daily Value. |
| UI | One page of HTML, CSS and JS with no build step and no internet needed (`batchbite/static`). It is designed for 800×480 and larger, and switches to a single column on portrait screens. |

All nutrient values are stored **per serving**. Recipes point at foods rather than
copying their values, so when you correct a food, every recipe that uses it updates.

## Food database: USDA FoodData Central

The seed data is the US government's open nutrition database,
[FoodData Central](https://fdc.nal.usda.gov/download-datasets) (USDA, public domain):

- **Branded Foods** has label data and UPC/GTIN barcodes for several hundred thousand US
  products. Barcode lookups come from this set.
- **SR Legacy** and **Foundation Foods** cover generic ingredients such as "chicken
  breast, raw". Values are per 100 g.

```bash
python -m batchbite.fdc_import --download          # finds and imports the newest release of all three
python -m batchbite.fdc_import --download --skip-branded   # generic ingredients only (small)
python -m batchbite.fdc_import ~/Downloads/FoodData_Central_branded_food_csv_*.zip  # zips you already have
```

The Branded set is a download of about 430 MB and holds tens of millions of nutrient
rows. Importing it can take a long time on a Pi. A good alternative is to run the import
on a desktop and copy `data/batchbite.db` to the Pi. You can re-run the import whenever
you like: it updates USDA rows in place, and it never overwrites a food you created or
edited. Editing a USDA food turns it into your own copy.

## Raspberry Pi setup (Raspberry Pi OS Bookworm)

```bash
sudo apt install -y python3-venv python3-opencv python3-pyzbar libzbar0 tesseract-ocr tesseract-ocr-eng chromium-browser
```

```bash
git clone <this repo> ~/batchbite && cd ~/batchbite
```

```bash
python3 -m venv --system-site-packages .venv
```

```bash
.venv/bin/pip install flask waitress
```

```bash
.venv/bin/python -m batchbite.fdc_import --download
```

```bash
.venv/bin/python run.py     # then open http://localhost:8080
```

To run it as an appliance, install the systemd service and the kiosk browser:

```bash
sudo cp deploy/batchbite.service /etc/systemd/system/ && sudo systemctl enable --now batchbite
```

```bash
echo "$HOME/batchbite/deploy/kiosk.sh &" >> ~/.config/labwc/autostart
```

Edit `User=` and the paths in the service file if your user is not `pi`.

### Settings (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `BATCHBITE_CAMERA` | `0` | Camera index, a device path such as `/dev/video0`, a video file (for development), or `off` |
| `BATCHBITE_CAM_W` / `_H` | `1280` / `720` | Capture resolution. Higher gives better OCR; lower gives smoother scanning on older Pis. |
| `BATCHBITE_CAM_IDLE` | `20` | Seconds before an unwatched camera is released |
| `BATCHBITE_SCAN_DEBOUNCE` | `4` | Seconds before the same barcode can be scanned again |
| `BATCHBITE_OCR` | `on` | `off` turns off the OCR worker. You can still take photos and type in the values. |
| `BATCHBITE_OCR_NICE` | `10` | CPU priority for tesseract |
| `BATCHBITE_DATA` | `./data` | Where the database and label photos are stored |
| `BATCHBITE_HOST` / `_PORT` | `127.0.0.1` / `8080` | Use `0.0.0.0` to open the app from a phone on the same network |

### Tips for scanning

- Good light matters most. A webcam with autofocus reads small barcodes far more reliably.
- For label photos, hold the panel flat, fill the frame and avoid glare. Always check the
  values the app reads before you save them; the review screen shows the photo next to
  the form, and you can tap the photo to zoom in.

## Development

```bash
pip install flask waitress opencv-python-headless pyzbar pytest
```

```bash
python -m pytest           # includes a real tesseract test when tesseract is installed
```

```bash
BATCHBITE_CAMERA=some_video.avi python run.py   # use a looping video instead of a webcam
```
