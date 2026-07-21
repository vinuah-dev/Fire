"""
camera_manager — registry + lifecycle for all cameras, and the single point
where camera detections flow into the hazard engine.

Mode discipline (the toggle the operator controls):
  • SIMULATION : the IoT sensor mesh + injected scenarios drive the plant.
                 Cameras still render, MIRRORING each zone's live state so the
                 operator literally sees the fire on the feed — but they do NOT
                 write back into the engine (that would be circular).
  • LIVE CAM   : camera detections are authoritative. Fire/smoke/person counts
                 drive cv_flame / cv_smoke / cv_people for the assigned zone,
                 and the hazard engine propagates everything else (heatmap,
                 incidents, evacuation, copilot) exactly as for a sim event.

With real hardware + YOLO, live detections come from CameraStream. Without
hardware, live detections come from a per-camera trigger (see .trigger) so the
end-to-end pipeline is fully demonstrable. Real detections always win.
"""
from __future__ import annotations
import threading
from typing import Dict, List

from ..sensors.plant_layout import ZONE_MAP
from .camera_stream import CameraConfig, CameraStream
from .tracker import CentroidTracker, OccupancyTracker
from .zone_mapper import ZoneMapper, zone_name, zone_exists

# default fleet — matches the user's Camera → Zone examples
DEFAULT_CAMERAS = [
    ("CAM-01", "Reactor Hall A", "Z1"),
    ("CAM-02", "Chemical Warehouse", "Z7"),
    ("CAM-03", "Boiler Room", "Z9"),
]


class CameraManager:
    def __init__(self):
        self._lock = threading.Lock()
        self.mapper = ZoneMapper()
        self.streams: "Dict[str, CameraStream]" = {}
        self.centroids: Dict[str, CentroidTracker] = {}
        self.occupancy = OccupancyTracker()
        self._triggers: Dict[str, Dict] = {}     # cam_id -> {fire,smoke}
        self._trig_age: Dict[str, int] = {}       # ticks since a trigger began
        self._syn_occ: Dict[str, float] = {}      # synthetic people count (drains)
        self._summaries: List[Dict] = []
        self._drain = 0
        for cid, name, zid in DEFAULT_CAMERAS:
            self.add_camera(cid, name, zid, source="synthetic", start=False)
        self._apply_config_sources()

    def _apply_config_sources(self):
        """If launched with --camera, attach the real cameras listed in
        config.py CAMERA_SOURCES to the default cameras in order (laptop cam,
        phone cam, ...). Without --camera everything stays synthetic so the
        no-hardware demo is clean."""
        import os
        if os.environ.get("SAFEX_LIVE_CAMERAS") != "1":
            return
        try:
            import config as _cfg
            sources = list(getattr(_cfg, "CAMERA_SOURCES", []) or [])
        except Exception:
            sources = []
        from .camera_stream import CameraConfig, CameraStream
        for (cid, name, zid), src in zip(DEFAULT_CAMERAS, sources):
            if cid in self.streams:
                self.streams[cid] = CameraStream(CameraConfig(id=cid, name=name,
                                                              zone_id=zid, source=src))

    # ------------------------------------------------------------- registry
    def add_camera(self, cam_id, name, zone_id, source="synthetic", start=True):
        if not self.mapper.assign(cam_id, zone_id):
            return {"ok": False, "error": f"unknown zone {zone_id}"}
        cfg = CameraConfig(id=cam_id, name=name, zone_id=zone_id, source=source)
        stream = CameraStream(cfg)
        self.streams[cam_id] = stream
        self.centroids[cam_id] = CentroidTracker()
        self._syn_occ[cam_id] = float(ZONE_MAP[zone_id].base_occupancy)
        if start:
            stream.start()
        return {"ok": True, "camera": cam_id, "zone": zone_id}

    def configure(self, cam_id, source=None, zone_id=None, name=None):
        st = self.streams.get(cam_id)
        if not st:
            return {"ok": False, "error": "no such camera"}
        st.stop()
        if zone_id and not self.mapper.assign(cam_id, zone_id):
            return {"ok": False, "error": f"unknown zone {zone_id}"}
        cfg = st.cfg
        new = CameraConfig(id=cam_id, name=name or cfg.name,
                           zone_id=zone_id or cfg.zone_id,
                           source=source if source is not None else cfg.source)
        self.streams[cam_id] = CameraStream(new)
        self._syn_occ[cam_id] = float(ZONE_MAP[new.zone_id].base_occupancy)
        self.streams[cam_id].start()
        return {"ok": True, "camera": cam_id, "zone": new.zone_id, "source_type": new.source_type}

    def start_all(self):
        for st in self.streams.values():
            st.start()

    def stop_all(self):
        for st in self.streams.values():
            st.stop()

    def remove_camera(self, cam_id):
        """Delete a camera. Returns the freed zone so the caller can clear any
        CV-driven hazard it was leaving behind."""
        st = self.streams.pop(cam_id, None)
        if st is None:
            return {"ok": False, "error": "no such camera"}
        zid = st.cfg.zone_id
        try:
            st.stop()
        except Exception:
            pass
        self.centroids.pop(cam_id, None)
        self._triggers.pop(cam_id, None)
        self._trig_age.pop(cam_id, None)
        self._syn_occ.pop(cam_id, None)
        self.mapper.remove(cam_id)
        orphan = not any(s.cfg.zone_id == zid for s in self.streams.values())
        return {"ok": True, "removed": cam_id, "zone": zid, "orphaned": orphan}

    # ------------------------------------------------------------- demo trigger
    def trigger(self, cam_id, kind):
        """Simulate a camera detection so Live mode is demoable without hardware."""
        if cam_id not in self.streams:
            return {"ok": False, "error": "no such camera"}
        if kind == "clear":
            self._triggers.pop(cam_id, None)
        elif kind == "fire":
            self._triggers[cam_id] = {"fire": True, "smoke": True}
        elif kind == "smoke":
            self._triggers[cam_id] = {"fire": False, "smoke": True}
        elif kind == "people":
            self._syn_occ[cam_id] = self._syn_occ.get(cam_id, 0) + 3
        return {"ok": True, "camera": cam_id, "kind": kind}

    # ------------------------------------------------------------- per-tick
    def tick(self, engine):
        """Called from engine.tick() (inside engine lock). Bridges CV↔engine."""
        with self._lock:
            mode = getattr(engine, "mode", "simulation")
            snap = getattr(engine, "_last_snapshot", {}) or {}
            zstate = {z["zone_id"]: z for z in snap.get("zones", [])}
            self._drain += 1
            cam_counts: Dict[str, int] = {}

            for cam_id, st in self.streams.items():
                zid = st.cfg.zone_id
                if st.is_live:                                   # real capture, or browser
                    if not st.is_active():
                        # a live source that isn't delivering frames yet (e.g. a
                        # browser cam before "Start Camera") — don't touch its zone
                        continue
                    det = st.detection()
                elif mode == "live":                             # synthetic + live
                    det = self._synthetic_live(cam_id, zid, zstate)
                    st.set_synthetic_detection(det)
                else:                                            # simulation mirror
                    det = self._mirror(zid, zstate)
                    st.set_synthetic_detection(det)

                cam_counts[zid] = int(det.get("people", 0))

                if mode == "live":
                    # fire/smoke always flow from the camera
                    engine.cv_flame[zid] = float(det["fire_conf"]) if det.get("fire") else 0.0
                    engine.cv_smoke[zid] = float(det["smoke_conf"]) if det.get("smoke") else 0.0
                    # occupancy: a REAL/browser camera is authoritative (overwrite
                    # with what it sees); a synthetic feed reads back the engine's
                    # own drained count so evacuation still empties the zone.
                    if st.is_live:
                        engine.occupancy[zid] = int(det.get("people", 0))

            # occupancy tracker (movement inference between adjacent zones)
            self.occupancy.update(cam_counts)

            self._summaries = [self.streams[c].summary() for c in self.streams]

    def _synthetic_live(self, cam_id, zid, zstate) -> Dict:
        trig = self._triggers.get(cam_id, {})
        fire = bool(trig.get("fire"))
        smoke = bool(trig.get("smoke"))
        # a detected fire grows: confidence ramps over the first ~8s
        if fire or smoke:
            self._trig_age[cam_id] = self._trig_age.get(cam_id, 0) + 1
        else:
            self._trig_age[cam_id] = 0
        age = self._trig_age.get(cam_id, 0)
        fconf = min(0.98, 0.55 + age * 0.07) if fire else 0.0
        sconf = min(0.9, 0.5 + age * 0.05) if smoke else 0.0
        # occupancy is owned + drained by the engine; the camera reports it back
        z = zstate.get(zid, {})
        people = int(z.get("occupancy", ZONE_MAP[zid].base_occupancy))
        return {"fire": fire, "fire_conf": round(fconf, 2),
                "smoke": smoke, "smoke_conf": round(sconf, 2),
                "people": people, "boxes": []}

    def _mirror(self, zid, zstate) -> Dict:
        z = zstate.get(zid)
        if not z:
            return {"fire": False, "fire_conf": 0.0, "smoke": False,
                    "smoke_conf": 0.0, "people": ZONE_MAP[zid].base_occupancy, "boxes": []}
        flame = z.get("flame", 0) or 0
        drivers = z.get("drivers", [])
        fireish = flame > 0.15 or (z.get("band") == "CRITICAL"
                                   and any("fire" in d.lower() or "flame" in d.lower() for d in drivers))
        smoke_read = (z.get("sensors", {}) or {}).get("smoke", 0)
        return {
            "fire": bool(fireish), "fire_conf": round(min(0.99, max(flame, z.get("score", 0) / 100)), 2) if fireish else 0.0,
            "smoke": smoke_read > 38, "smoke_conf": round(min(0.95, smoke_read / 100), 2),
            "people": int(z.get("occupancy", 0)), "boxes": [],
        }

    # ------------------------------------------------------------- views
    def summaries(self) -> List[Dict]:
        with self._lock:
            return [st.summary() for st in self.streams.values()]

    def camera_zone_labels(self) -> Dict[str, str]:
        return {st.cfg.zone_id: st.cfg.name for st in self.streams.values()}

    def movements(self) -> List[Dict]:
        return self.occupancy.recent_movements()

    def frame_jpeg(self, cam_id) -> bytes:
        st = self.streams.get(cam_id)
        return st.frame_jpeg() if st else b""

    def ensure_browser_camera(self, zone_id, cam_id="CAM-WEB", name="Browser Camera"):
        """Create (or re-point) a browser-fed camera mapped to a zone. The
        visitor's browser streams frames to /ws/camera/<cam_id>."""
        if not zone_exists(zone_id):
            return {"ok": False, "error": f"unknown zone {zone_id}"}
        if cam_id in self.streams:
            self.configure(cam_id, source="browser", zone_id=zone_id, name=name)
        else:
            self.add_camera(cam_id, name, zone_id, source="browser", start=True)
        return {"ok": True, "camera_id": cam_id, "zone_id": zone_id,
                "ws": f"/ws/camera/{cam_id}"}

    def clear_zone(self, zone_id):
        """Responders dispatched — clear any camera detection driving this zone
        (demo triggers). A real camera still seeing fire will re-detect it."""
        cam_id = self.mapper.camera_for(zone_id)
        if cam_id:
            self._triggers.pop(cam_id, None)
            self._trig_age[cam_id] = 0
        return cam_id

    def on_mode_change(self, mode):
        """Reset synthetic occupancy + triggers so a fresh drill starts clean."""
        if mode == "simulation":
            self._triggers.clear()
        for cid, st in self.streams.items():
            self._syn_occ[cid] = float(ZONE_MAP[st.cfg.zone_id].base_occupancy)
