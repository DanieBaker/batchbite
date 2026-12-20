"""Runtime configuration, overridable with environment variables."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


class Config:
    DATA_DIR = Path(os.environ.get("BATCHBITE_DATA", BASE_DIR / "data"))
    DB_PATH = Path(os.environ.get("BATCHBITE_DB", DATA_DIR / "batchbite.db"))
    IMAGE_DIR = Path(os.environ.get("BATCHBITE_IMAGES", DATA_DIR / "labels"))

    # Webcam
    CAMERA_INDEX = os.environ.get("BATCHBITE_CAMERA", "0")  # index or device path
    CAMERA_WIDTH = int(os.environ.get("BATCHBITE_CAM_W", "1280"))
    CAMERA_HEIGHT = int(os.environ.get("BATCHBITE_CAM_H", "720"))
    # Camera is released after this many seconds with nobody watching
    CAMERA_IDLE_TIMEOUT = float(os.environ.get("BATCHBITE_CAM_IDLE", "20"))
    # Ignore repeat reads of the same barcode for this many seconds
    SCAN_DEBOUNCE = float(os.environ.get("BATCHBITE_SCAN_DEBOUNCE", "4"))
    # Set BATCHBITE_CAMERA=off to run without a webcam (dev / tests)
    CAMERA_ENABLED = os.environ.get("BATCHBITE_CAMERA", "0").lower() != "off"

    # OCR
    TESSERACT_CMD = os.environ.get("BATCHBITE_TESSERACT", "tesseract")
    OCR_NICE = int(os.environ.get("BATCHBITE_OCR_NICE", "10"))
    OCR_ENABLED = os.environ.get("BATCHBITE_OCR", "on").lower() != "off"

    HOST = os.environ.get("BATCHBITE_HOST", "127.0.0.1")
    PORT = int(os.environ.get("BATCHBITE_PORT", "8080"))
