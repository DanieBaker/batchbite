"""Webcam capture + barcode decoding, running in a background thread.

The camera is opened only while someone is looking at a camera screen (the
browser keeps calling `touch()` via the MJPEG stream / event polling) and is
released after an idle timeout, so the Pi is not decoding video all day.
"""
import logging
import threading
import time

log = logging.getLogger(__name__)

try:
    import cv2
except ImportError:  # pragma: no cover - checked at runtime on the Pi
    cv2 = None

try:
    from pyzbar import pyzbar
except Exception:  # ImportError, or libzbar missing
    pyzbar = None

BARCODE_TYPES = {"EAN13", "EAN8", "UPCA", "UPCE", "CODE128", "ITF", "DATABAR"}


def decode_barcodes(gray):
    """Return a list of barcode strings found in a grayscale image."""
    found = []
    if pyzbar is not None:
        for sym in pyzbar.decode(gray):
            if sym.type in BARCODE_TYPES or sym.type.startswith("DATABAR"):
                found.append(sym.data.decode("ascii", "ignore"))
        return found
    if cv2 is not None and hasattr(cv2, "barcode"):
        detector = _cv_detector()
        ok, infos, _types, _pts = _cv_detect(detector, gray)
        if ok:
            found.extend(i for i in infos if i)
    return found


_detector = None


def _cv_detector():
    global _detector
    if _detector is None:
        _detector = cv2.barcode.BarcodeDetector()
    return _detector


def _cv_detect(detector, img):
    res = detector.detectAndDecodeWithType(img) if hasattr(detector, "detectAndDecodeWithType") \
        else detector.detectAndDecode(img)
    if len(res) == 4:
        return res
    infos, types, pts = res
    return bool(infos), infos, types, pts


class Camera:
    def __init__(self, source="0", width=1280, height=720, idle_timeout=20.0,
                 debounce=4.0, enabled=True):
        self.source = int(source) if str(source).isdigit() else source
        self.width = width
        self.height = height
        self.idle_timeout = idle_timeout
        self.debounce = debounce
        self.enabled = enabled and cv2 is not None

        self._lock = threading.Condition()
        self._thread = None
        self._last_touch = 0.0
        self._frame = None          # latest BGR frame
        self._jpeg = None           # latest preview jpeg bytes
        self._frame_id = 0
        self._events = []           # [(seq, code, time)]
        self._seq = 0
        self._recent = {}           # code -> last seen time (debounce)
        self.paused = False         # suspend decoding (e.g. while a dialog is open)
        self.error = None

    # ---- lifecycle -------------------------------------------------------
    def touch(self):
        """Mark the camera as wanted; starts the capture thread if needed."""
        if not self.enabled:
            return
        with self._lock:
            self._last_touch = time.monotonic()
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="camera", daemon=True)
                self._thread.start()

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    def _run(self):
        cap = cv2.VideoCapture(self.source)
        if not cap.isOpened():
            self.error = f"Could not open camera {self.source!r}"
            log.error(self.error)
            return
        self.error = None
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        log.info("camera opened")
        last_decode = 0.0
        try:
            while time.monotonic() - self._last_touch < self.idle_timeout:
                ok, frame = cap.read()
                if not ok:
                    if isinstance(self.source, str) and not self.source.startswith("/dev/"):
                        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)   # video file (dev): loop it
                    time.sleep(0.05)
                    continue
                if isinstance(self.source, str) and not self.source.startswith("/dev/"):
                    time.sleep(1 / 15)                       # play files at ~real time
                preview = frame
                h, w = frame.shape[:2]
                if w > 640:
                    preview = cv2.resize(frame, (640, int(h * 640 / w)))
                ok, buf = cv2.imencode(".jpg", preview, [cv2.IMWRITE_JPEG_QUALITY, 70])
                with self._lock:
                    self._frame = frame
                    if ok:
                        self._jpeg = buf.tobytes()
                    self._frame_id += 1
                    self._lock.notify_all()

                now = time.monotonic()
                if not self.paused and now - last_decode > 0.15:
                    last_decode = now
                    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                    for code in decode_barcodes(gray):
                        self.push_code(code)
        finally:
            cap.release()
            with self._lock:
                self._frame = None
                self._jpeg = None
                self._lock.notify_all()
            log.info("camera released (idle)")

    # ---- barcode events --------------------------------------------------
    def push_code(self, code):
        now = time.monotonic()
        with self._lock:
            if now - self._recent.get(code, -1e9) < self.debounce:
                self._recent[code] = now
                return False
            self._recent[code] = now
            self._seq += 1
            self._events.append((self._seq, code, time.time()))
            self._events = self._events[-20:]
            return True

    def events_since(self, seq):
        with self._lock:
            return [{"seq": s, "code": c, "at": t} for s, c, t in self._events if s > seq], self._seq

    @property
    def seq(self):
        return self._seq

    # ---- frames ----------------------------------------------------------
    def wait_jpeg(self, last_id, timeout=1.0):
        with self._lock:
            self._lock.wait_for(lambda: self._frame_id != last_id, timeout=timeout)
            return self._frame_id, self._jpeg

    def capture_still(self, timeout=3.0):
        """Full-resolution BGR frame for OCR (waits for a fresh frame)."""
        self.touch()
        deadline = time.monotonic() + timeout
        with self._lock:
            start = self._frame_id
            while time.monotonic() < deadline:
                if self._frame is not None and self._frame_id > start:
                    return self._frame.copy()
                self._lock.wait(timeout=0.2)
            return None if self._frame is None else self._frame.copy()
