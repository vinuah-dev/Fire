"""
Camera worker — reuses the project's original detection logic.

This wraps the same YOLOv8 models and heuristics from the original
`fire_detection.py` and `people_detection.py`, so the proven detection code is
preserved rather than rewritten. Everything is imported lazily by cv_bridge.
"""
from __future__ import annotations
import os

import cv2
from ultralytics import YOLO

# resolve model paths relative to project root (models sit at repo root)
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_FIRE_MODEL = os.path.join(_ROOT, "best.pt")
_PEOPLE_MODEL = os.path.join(_ROOT, "yolov8n.pt")


def _cfg_sources():
    try:
        from config import CAMERA_SOURCES  # original repo config
        return CAMERA_SOURCES
    except Exception:
        return [0]


class CameraWorker:
    def __init__(self):
        self.fire_model = YOLO(_FIRE_MODEL)
        self.people_model = YOLO(_PEOPLE_MODEL)
        self.caps = []
        for src in _cfg_sources():
            cap = cv2.VideoCapture(src)
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
            self.caps.append(cap)

    def step(self) -> dict:
        out = {}
        for cam_id, cap in enumerate(self.caps):
            ok, frame = cap.read()
            if not ok or frame is None:
                out[cam_id] = {"flame": 0.0, "people": 0}
                continue
            flame = self._detect_flame(frame)
            people = self._detect_people(frame)
            out[cam_id] = {"flame": flame, "people": people}
        return out

    def _detect_flame(self, frame) -> float:
        best = 0.0
        for r in self.fire_model(frame, verbose=False, stream=True):
            for box in r.boxes:
                conf = float(box.conf[0])
                if conf < 0.25:
                    continue
                label = self.fire_model.names[int(box.cls[0])].lower()
                if label in ("fire", "smoke"):
                    best = max(best, conf)
        return round(best, 3)

    def _detect_people(self, frame) -> int:
        count = 0
        for r in self.people_model(frame, imgsz=320, conf=0.3, verbose=False):
            for box in r.boxes:
                if int(box.cls[0]) != 0:
                    continue
                x1, y1, x2, y2 = map(int, box.xyxy[0])
                if (y2 - y1) < 40 or (x2 - x1) < 20:
                    continue
                count += 1
        return count

    def release(self):
        for cap in self.caps:
            try:
                cap.release()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Per-frame Detector — used by the new CameraStream (which owns the capture).
# Faithfully reproduces the ORIGINAL project's three detection methods so a
# real camera behaves exactly like the initial submission:
#   • fire   : best.pt YOLO      (conf>0.25, label in {fire, flame, smoke})
#   • smoke  : classical OpenCV  (grayscale→blur→absdiff→threshold, pixel count)
#   • people : yolov8n.pt YOLO   (size / area / aspect / center filters)
# Returns overlay boxes + an aggregate summary the engine can consume.
# Only instantiated on real hardware (ultralytics present).
# ---------------------------------------------------------------------------
import cv2 as _cv2


class Detector:
    def __init__(self):
        self.fire_model = YOLO(_FIRE_MODEL)
        self.people_model = YOLO(_PEOPLE_MODEL)
        # Some torch / ultralytics version combos crash inside the automatic
        # layer-fusing step with: "'Conv' object has no attribute 'bn'".
        # Fusing is only a speed optimisation (identical detections without it),
        # so we make it a safe no-op to guarantee the models run everywhere.
        def _no_fuse(model_ref):
            def fuse(*a, **k):
                return model_ref
            return fuse
        for m in (self.fire_model, self.people_model):
            try:
                m.model.fuse = _no_fuse(m.model)
            except Exception:
                pass

    # --- original fire logic (best.pt) ---
    def _fire(self, frame):
        boxes, fire_conf, smoke_conf = [], 0.0, 0.0
        for r in self.fire_model(frame, verbose=False):
            for box in r.boxes:
                conf = float(box.conf[0])
                if conf < 0.25:
                    continue
                label = self.fire_model.names[int(box.cls[0])].lower()
                x1, y1, x2, y2 = map(int, box.xyxy[0])
                b = {"x": x1, "y": y1, "w": x2 - x1, "h": y2 - y1, "conf": conf}
                if label in ("fire", "flame"):
                    fire_conf = max(fire_conf, conf)
                    boxes.append({**b, "label": "fire"})
                elif label == "smoke":
                    smoke_conf = max(smoke_conf, conf)
                    boxes.append({**b, "label": "smoke"})
        return boxes, fire_conf, smoke_conf

    # --- original classical smoke detector ---
    @staticmethod
    def _smoke_classical(frame):
        gray = _cv2.cvtColor(frame, _cv2.COLOR_BGR2GRAY)
        blur = _cv2.GaussianBlur(gray, (21, 21), 0)
        diff = _cv2.absdiff(gray, blur)
        _, thresh = _cv2.threshold(diff, 25, 255, _cv2.THRESH_BINARY)
        smoke_pixels = _cv2.countNonZero(thresh)
        # map pixel count → a confidence-like 0..1 around the original 35000 gate
        detected = smoke_pixels > 35000
        conf = min(0.95, smoke_pixels / 70000.0) if detected else 0.0
        return detected, conf

    # --- original people logic (yolov8n) ---
    def _people(self, frame):
        boxes = []
        h_frame, w_frame = frame.shape[:2]
        for r in self.people_model(frame, imgsz=320, conf=0.3, verbose=False):
            for box in r.boxes:
                if int(box.cls[0]) != 0:
                    continue
                x1, y1, x2, y2 = map(int, box.xyxy[0])
                w, h = x2 - x1, y2 - y1
                area = w * h
                if h < 40 or w < 20 or area < 2000:
                    continue
                ar = h / max(w, 1)
                if ar < 0.8 or ar > 3.5:
                    continue
                cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
                if cx < 0.1 * w_frame or cx > 0.9 * w_frame:
                    continue
                if cy < 0.1 * h_frame or cy > 0.9 * h_frame:
                    continue
                boxes.append({"x": x1, "y": y1, "w": w, "h": h,
                              "label": "person", "conf": float(box.conf[0])})
        return boxes

    def detect(self, frame):
        fboxes, fire_conf, y_smoke_conf = self._fire(frame)
        c_smoke, c_smoke_conf = self._smoke_classical(frame)
        pboxes = self._people(frame)
        boxes = fboxes + pboxes

        smoke_conf = max(y_smoke_conf, c_smoke_conf)
        smoke = smoke_conf > 0.0 or c_smoke
        summary = {
            "fire": fire_conf >= 0.3, "fire_conf": round(fire_conf, 2),
            "smoke": bool(smoke), "smoke_conf": round(smoke_conf, 2),
            "people": len(pboxes),
        }
        return boxes, summary


_DETECTOR = None


def get_detector():
    """Singleton real detector (lazy — only when a live camera opens)."""
    global _DETECTOR
    if _DETECTOR is None:
        _DETECTOR = Detector()
    return _DETECTOR
