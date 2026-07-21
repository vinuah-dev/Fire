"""
camera_stream — one camera's worker.

A single code path serves two realities:
  • REAL   : cv2.VideoCapture(source) frames + YOLO detection (user hardware).
  • DEMO   : synthetic surveillance frames driven by a detection dict, so the
             whole pipeline (feed, overlays, zone impact, evacuation) is fully
             demonstrable with no camera or model installed.

The camera never talks to plant physics directly — it only exposes a detection
summary + JPEG frames. camera_manager decides how those detections flow into
the hazard engine, honouring the active Simulation / Live mode.
"""
from __future__ import annotations
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import cv2

from . import synthetic as S


@dataclass
class CameraConfig:
    id: str
    name: str
    zone_id: str
    source: object = "synthetic"      # 0 / "1" (USB), http/rtsp URL, file path, or "synthetic"
    source_type: str = "synthetic"    # usb | ip | rtsp | file | synthetic


def _classify(source) -> str:
    if isinstance(source, int):
        return "usb"
    s = str(source)
    if s == "synthetic":
        return "synthetic"
    if s == "browser":
        return "browser"          # frames pushed from the visitor's browser
    if s.startswith("rtsp"):
        return "rtsp"
    if s.startswith("http"):
        return "ip"
    if s.isdigit():
        return "usb"
    return "file"


class CameraStream:
    def __init__(self, cfg: CameraConfig):
        self.cfg = cfg
        self.cfg.source_type = _classify(cfg.source)
        self._lock = threading.Lock()
        self._det: Dict = {"fire": False, "fire_conf": 0.0, "smoke": False,
                           "smoke_conf": 0.0, "people": 0, "boxes": []}
        self._jpeg: bytes = b""
        self._fps: float = 0.0
        self._seed = (abs(hash(cfg.id)) % 97) + 1
        self._t0 = time.time()
        self._frames = 0
        self._real = False
        self._requested_real = (self.cfg.source_type != "synthetic")
        self._open_error = ""
        self._cap = None
        self._detector = None
        self._run = False
        self._thread: Optional[threading.Thread] = None
        self._is_browser = (self.cfg.source_type == "browser")
        self._last_frame_ts = 0.0     # last time a frame was decoded (browser/real)

    # ---- lifecycle ----
    def start(self):
        # browser cameras receive frames over a websocket — nothing to open here
        if self.cfg.source_type not in ("synthetic", "browser"):
            self._try_open_real()
        self._run = True
        if self._real:
            self._thread = threading.Thread(target=self._real_loop, daemon=True)
            self._thread.start()

    def stop(self):
        self._run = False
        if self._cap is not None:
            try:
                self._cap.release()
            except Exception:
                pass

    def _try_open_real(self):
        try:
            from .detectors import get_detector          # YOLO wrapper (real only)
            cap = cv2.VideoCapture(int(self.cfg.source) if str(self.cfg.source).isdigit()
                                   else self.cfg.source)
            if cap is not None and cap.isOpened():
                self._cap = cap
                self._detector = get_detector()
                self._real = True
            else:
                self._open_error = "could not open source"
        except Exception as e:
            self._real = False   # fall back to synthetic
            self._open_error = str(e)[:80] or "detector/source unavailable"

    @property
    def is_live(self) -> bool:
        # a real capture, or a browser stream, is a live source
        return self._real or self._is_browser

    def is_active(self) -> bool:
        """Currently delivering frames (so it should drive its zone)."""
        if self._is_browser:
            return (time.time() - self._last_frame_ts) < 3.0
        return self._real

    # ---- real capture loop ----
    def _real_loop(self):
        fails = 0
        while self._run and self._cap is not None:
            try:
                ok, frame = self._cap.read()
                if not ok:
                    # video files loop; live cams just retry
                    if self.cfg.source_type == "file":
                        self._cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                    time.sleep(0.03)
                    continue
                frame = cv2.resize(frame, (S.W, S.H))
                boxes, summ = self._detector.detect(frame) if self._detector else ([], {})
                det = {"fire": summ.get("fire", False), "fire_conf": summ.get("fire_conf", 0.0),
                       "smoke": summ.get("smoke", False), "smoke_conf": summ.get("smoke_conf", 0.0),
                       "people": summ.get("people", 0), "boxes": boxes}
                self._tick_fps()
                annotated = S.draw_detections(frame, boxes, self.cfg.name, self.cfg.zone_id,
                                              self._fps, True, time.time() - self._t0)
                jpg = S.encode_jpeg(annotated)
                with self._lock:
                    self._det = det
                    self._jpeg = jpg
                fails = 0
                time.sleep(0.02)
            except Exception as e:
                fails += 1
                self._open_error = f"detect error: {str(e)[:70]}"
                if fails == 1:
                    print(f"[camera {self.cfg.id}] {self._open_error}")
                if fails >= 15:
                    # give up on the real path; fall back to a synthetic feed so
                    # the dashboard keeps working and the tile shows the reason
                    print(f"[camera {self.cfg.id}] falling back to synthetic feed")
                    self._real = False
                    try:
                        self._cap.release()
                    except Exception:
                        pass
                    self._cap = None
                    return
                time.sleep(0.1)

    def _tick_fps(self):
        self._frames += 1
        dt = time.time() - self._t0
        if dt >= 1.0:
            self._fps = self._frames / dt
            self._frames = 0
            self._t0 = time.time()

    # ---- browser stream input (frames pushed over /ws/camera) ----
    def _browser_detector(self):
        if self._detector is not None:
            return self._detector
        try:
            from .detectors import get_detector
            self._detector = get_detector()
        except Exception as e:
            self._open_error = f"detector unavailable: {str(e)[:60]}"
            self._detector = None
        return self._detector

    def process_browser_frame(self, data: bytes) -> Dict:
        """Decode one JPEG frame from the browser, run YOLO, annotate + store,
        and return the detection result for the browser to draw."""
        import numpy as np
        arr = np.frombuffer(data, np.uint8)
        frame = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if frame is None:
            return {"ok": False, "error": "bad frame"}
        frame = cv2.resize(frame, (S.W, S.H))
        boxes: list = []
        summ: Dict = {}
        det = self._browser_detector()
        if det is not None:
            try:
                boxes, summ = det.detect(frame)
            except Exception as e:
                self._open_error = f"detect error: {str(e)[:60]}"
        detection = {
            "fire": bool(summ.get("fire", False)), "fire_conf": float(summ.get("fire_conf", 0.0)),
            "smoke": bool(summ.get("smoke", False)), "smoke_conf": float(summ.get("smoke_conf", 0.0)),
            "people": int(summ.get("people", 0)), "boxes": boxes,
        }
        self._tick_fps()
        annotated = S.draw_detections(frame, boxes, self.cfg.name, self.cfg.zone_id,
                                      self._fps or 10.0, True, time.time() - self._t0)
        jpg = S.encode_jpeg(annotated)
        with self._lock:
            self._det = detection
            self._jpeg = jpg
            self._last_frame_ts = time.time()
        return {
            "ok": True, "w": S.W, "h": S.H, "fps": round(self._fps or 10.0, 1),
            "fire": detection["fire"], "fire_conf": round(detection["fire_conf"], 2),
            "smoke": detection["smoke"], "smoke_conf": round(detection["smoke_conf"], 2),
            "people": detection["people"], "boxes": boxes,
            "detector": det is not None,
        }

    # ---- synthetic input (set each tick by manager) ----
    def set_synthetic_detection(self, det: Dict):
        """Only used when this stream is synthetic (no real capture)."""
        if self._real or self._is_browser:
            return
        with self._lock:
            self._det = dict(det)

    # ---- frame access (on-demand render for synthetic) ----
    def frame_jpeg(self) -> bytes:
        if self._real or self._is_browser:
            with self._lock:
                jpg = self._jpeg
            if jpg:
                return jpg
            # live source but no frame yet — show a placeholder
            msg = {"people": 0}
            img, _ = S.make_scene(self.cfg.name, self._seed, time.time() - self._t0, msg)
            label = "waiting for browser cam…" if self._is_browser else ""
            img = S.draw_detections(img, [], self.cfg.name, self.cfg.zone_id, 0.0, True,
                                    time.time() - self._t0)
            if self._is_browser:
                cv2.putText(img, "WAITING FOR BROWSER CAMERA", (S.W // 2 - 150, S.H // 2),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.6, (219, 236, 55), 1, cv2.LINE_AA)
            return S.encode_jpeg(img)
        # synthetic: render now from current detection
        with self._lock:
            det = dict(self._det)
        t = time.time() - self._t0 + 3
        img, boxes = S.make_scene(self.cfg.name, self._seed, t, det)
        det_boxes = det.get("boxes") or boxes
        self._tick_fps()
        img = S.draw_detections(img, det_boxes, self.cfg.name, self.cfg.zone_id,
                                self._fps or 12.0, False, t)
        return S.encode_jpeg(img)

    def detection(self) -> Dict:
        with self._lock:
            d = dict(self._det)
        d["fps"] = round(self._fps or (0.0 if (self._real or self._is_browser) else 12.0), 1)
        return d

    def status(self) -> str:
        if self._is_browser:
            return "live" if self.is_active() else "waiting"
        if self._real:
            return "live"
        if self._requested_real:
            return "offline"        # real source requested but couldn't open
        return "demo"               # synthetic by design

    def summary(self) -> Dict:
        d = self.detection()
        return {
            "id": self.cfg.id, "name": self.cfg.name,
            "zone_id": self.cfg.zone_id, "source_type": self.cfg.source_type,
            "source": str(self.cfg.source), "status": self.status(),
            "open_error": self._open_error,
            "live": bool(self._real or (self._is_browser and self.is_active())),
            "fire": bool(d["fire"]), "fire_conf": round(d["fire_conf"], 2),
            "smoke": bool(d["smoke"]), "smoke_conf": round(d["smoke_conf"], 2),
            "people": int(d["people"]), "fps": d["fps"],
        }
