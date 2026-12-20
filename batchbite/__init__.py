"""BatchBite: nutrition tracking for bulk cooking."""
import logging

from flask import Flask

from .camera import Camera
from .config import Config
from .db import Database
from .ocr import OcrWorker


def create_app(config=None):
    cfg = Config()
    for k, v in (config or {}).items():
        setattr(cfg, k, v)
    cfg.DATA_DIR.mkdir(parents=True, exist_ok=True)
    cfg.IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    cfg.DB_PATH.parent.mkdir(parents=True, exist_ok=True)

    app = Flask(__name__, static_folder="static", static_url_path="/static")
    app.config["BB"] = cfg
    app.config["MAX_CONTENT_LENGTH"] = 20 * 1024 * 1024
    app.db = Database(cfg.DB_PATH)
    app.camera = Camera(cfg.CAMERA_INDEX, cfg.CAMERA_WIDTH, cfg.CAMERA_HEIGHT,
                        cfg.CAMERA_IDLE_TIMEOUT, cfg.SCAN_DEBOUNCE, cfg.CAMERA_ENABLED)
    app.ocr = OcrWorker(app.db, cfg.TESSERACT_CMD, cfg.OCR_NICE, cfg.OCR_ENABLED)
    if config is None or config.get("START_WORKERS", True):
        app.ocr.start()

    from .api import bp
    app.register_blueprint(bp)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return app
