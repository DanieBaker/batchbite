#!/usr/bin/env python3
"""Start BatchBite with the waitress server (threaded, fine on a Pi)."""
from waitress import serve

from batchbite import create_app

app = create_app()

if __name__ == "__main__":
    cfg = app.config["BB"]
    print(f"BatchBite on http://{cfg.HOST}:{cfg.PORT}")
    # MJPEG streams hold a thread each, so allow a few spare
    serve(app, host=cfg.HOST, port=cfg.PORT, threads=12, channel_timeout=3600)
