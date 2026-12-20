import pytest

from batchbite import create_app


@pytest.fixture
def app(tmp_path):
    from pathlib import Path
    app = create_app({
        "DATA_DIR": Path(tmp_path),
        "DB_PATH": Path(tmp_path) / "test.db",
        "IMAGE_DIR": Path(tmp_path) / "labels",
        "CAMERA_ENABLED": False,
        "START_WORKERS": False,
    })
    app.testing = True
    return app


@pytest.fixture
def client(app):
    return app.test_client()


BEANS = {"name": "Black beans", "brand": "Acme", "barcode": "012345678905", "serving_size": 130,
         "serving_unit": "g", "serving_desc": "1/2 cup", "calories": 110, "protein": 7, "carbs": 20,
         "fat": 0.5, "fiber": 7, "sodium": 140}
RICE = {"name": "White rice, cooked", "serving_size": 100, "serving_unit": "g",
        "calories": 130, "protein": 2.7, "carbs": 28, "fat": 0.3}
