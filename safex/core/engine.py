"""
Plant Intelligence Engine — the orchestrator.

Runs the real-time loop that stitches every subsystem together:

    sensors → hazard scoring → incidents → alerts → evacuation → analytics

It owns the authoritative plant state behind a lock, exposes a single
`snapshot()` for the dashboard / Copilot, simulates occupancy dynamics (workers
drain out of a zone once it is evacuating) and accepts operator commands
(inject scenario, mitigate, acknowledge, resolve). Computer-vision input, when
available, is merged in as just another sensor source, so the platform behaves
identically with or without cameras.
"""
from __future__ import annotations
import random
import threading
import time
from typing import Dict, List, Optional

from .. import __version__
from ..settings import ORG_NAME, PRODUCT_NAME, PRODUCT_TAGLINE, TICK_SECONDS
from ..analytics.analytics import Analytics
from ..sensors.iot_simulator import EVENT_LABELS, SensorMesh
from ..sensors.plant_layout import (EXITS, FLOOR_COLS, FLOOR_ROWS,
                                     OPERATIONAL_ZONES, ZONES, get_zone,
                                     total_base_occupancy)
from .alerts import AlertManager
from .evacuation import plan_evacuation
from .hazard_engine import HazardEngine
from .incident import IncidentManager

# dominant hazard per zone from its sensor signature (for incident labelling)
_HAZARD_OF_SENSOR = {"gas": "gas", "temperature": "temperature",
                     "smoke": "smoke", "vibration": "vibration", "fire": "fire"}


class PlantEngine:
    def __init__(self):
        self._lock = threading.RLock()
        self.mesh = SensorMesh()
        self.hazard = HazardEngine()
        self.incidents = IncidentManager()
        self.alerts = AlertManager()
        self.analytics = Analytics()

        # live occupancy per zone (starts at base; drains during evacuation)
        self.occupancy: Dict[str, int] = {z.id: z.base_occupancy
                                          for z in OPERATIONAL_ZONES}
        self._prev_incident_ids = set()
        self._resolved_ids = set()
        self._last_snapshot: dict = {}
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._tick_count = 0

        # optional CV bridge (populated by vision module if cameras run)
        self.cv_flame: Dict[str, float] = {}
        self.cv_people: Dict[str, int] = {}
        self.cv_smoke: Dict[str, float] = {}

        # operating mode: 'simulation' (sensor mesh drives) or 'live' (cameras drive)
        self.mode: str = "simulation"
        self._cameras = None            # lazy CameraManager (see cameras property)

        self._recompute()   # prime an initial snapshot

    # --------------------------------------------------------------- lifecycle
    def start(self):
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False

    def _loop(self):
        while self._running:
            try:
                self.tick()
            except Exception as e:  # keep the loop alive no matter what
                print(f"[engine] tick error: {e}")
            time.sleep(TICK_SECONDS)

    # --------------------------------------------------------------- core tick
    def tick(self):
        with self._lock:
            self._tick_count += 1
            self.mesh.tick()
            cams = self.cameras
            if cams is not None:
                try:
                    cams.tick(self)          # bridge camera detections ↔ engine
                except Exception as e:
                    print(f"[engine] camera tick error: {e}")
            self._update_occupancy()
            self._recompute()

    def _recompute(self):
        readings = self.mesh.readings

        # merge computer-vision signals as an extra sensor source
        from ..sensors.plant_layout import ZONE_MAP as _ZM
        for zid, conf in self.cv_flame.items():
            if zid in readings and conf > 0:
                readings[zid]["fire"] = max(readings[zid].get("fire", 0), conf)
                # a confirmed flame implies heat + smoke in the same zone, so the
                # camera drives the full sensor picture (mirrors a real fire)
                readings[zid]["temperature"] = max(readings[zid].get("temperature", 0), 50 + conf * 115)
                readings[zid]["smoke"] = max(readings[zid].get("smoke", 0), conf * 85)
                # smoke bleeds into adjacent zones (neighbours turn orange)
                for nb in (_ZM[zid].neighbors if zid in _ZM else []):
                    if nb in readings:
                        readings[nb]["smoke"] = max(readings[nb].get("smoke", 0), conf * 44)
        for zid, conf in self.cv_smoke.items():
            if zid in readings and conf > 0:
                readings[zid]["smoke"] = max(readings[zid].get("smoke", 0), conf * 100)
        occ = dict(self.occupancy)
        for zid, n in self.cv_people.items():
            occ[zid] = max(occ.get(zid, 0), n)

        # score every zone
        zone_risks = []
        for z in OPERATIONAL_ZONES:
            zr = self.hazard.score_zone(z, readings[z.id], occ.get(z.id, 0))
            zone_risks.append(zr)
        plant = self.hazard.plant_score(zone_risks)

        # evacuation over current hazard field
        hazards = {zr.zone_id: zr.score for zr in zone_risks}
        evac = plan_evacuation(hazards, occ)

        # incidents
        for zr in zone_risks:
            dominant = self._dominant_hazard(zr)
            mitigating = any(e["zone"] == zr.zone_id and e["mitigating"]
                             for e in self.mesh.active_event_summary())
            before = zr.zone_id in self.incidents.active
            self.incidents.update(zr.zone_id, zr.name, zr.score,
                                  zr.occupancy, dominant, mitigating)
            after = zr.zone_id in self.incidents.active
            if after and not before:
                self.analytics.record_incident_opened()

        # detect newly-resolved incidents (auto or manual) for analytics
        for inc in self.incidents.history:
            if inc.id not in self._resolved_ids:
                self._resolved_ids.add(inc.id)
                self.analytics.record_incident_resolved(inc.duration_s)

        # analytics + alerts
        self.analytics.record(zone_risks, plant)
        new_alerts = self.alerts.evaluate(zone_risks, plant, evac)
        watchlist = self.analytics.predictive_watchlist(zone_risks)

        protected = total_base_occupancy() - evac["people_at_risk"]
        kpis = self.analytics.kpis(plant, evac["people_at_risk"],
                                   self.incidents.snapshot()["active_count"],
                                   max(0, protected))

        self._last_snapshot = {
            "meta": {"product": PRODUCT_NAME, "tagline": PRODUCT_TAGLINE,
                     "org": ORG_NAME, "version": __version__,
                     "tick": self._tick_count, "ts": time.time(),
                     "mode": self.mode,
                     "cv_active": bool(self.cv_flame or self.cv_people or self.cv_smoke)},
            "plant": plant,
            "zones": [self._zone_view(zr, readings[zr.zone_id]) for zr in zone_risks],
            "cameras": self._cameras.summaries() if self._cameras else [],
            "camera_movements": self._cameras.movements() if self._cameras else [],
            "floor": {"rows": FLOOR_ROWS, "cols": FLOOR_COLS,
                      "exits": EXITS},
            "incidents": self.incidents.snapshot(),
            "alerts": self.alerts.snapshot(),
            "new_alerts": [a.as_dict() for a in new_alerts],
            "evacuation": evac,
            "watchlist": watchlist,
            "kpis": kpis,
            "events": self.mesh.active_event_summary(),
            "plant_history": self.analytics.plant_history(),
        }

    # ------------------------------------------------------------- occupancy
    def _update_occupancy(self):
        """Drain workers from zones with an active evacuation route.

        Draining is deliberately gradual (and scaled to crowd size) so the
        animated routes remain visible for the whole incident rather than
        vanishing in a tick — larger crowds take proportionally longer to clear.
        """
        snap = self._last_snapshot
        if not snap:
            return
        self._drain_tick = getattr(self, "_drain_tick", 0) + 1
        if self._drain_tick % 2:          # act every other tick
            return
        evac = snap.get("evacuation", {})
        for zid, route in evac.get("routes", {}).items():
            if route.get("blocked"):
                continue
            hazard = next((z["score"] for z in snap["zones"]
                           if z["zone_id"] == zid), 0)
            occ = self.occupancy.get(zid, 0)
            if hazard > 48 and occ > 0:
                rate = max(1, occ // 12)   # bigger crowds leave faster
                self.occupancy[zid] = max(0, occ - rate)

    # ------------------------------------------------------------- operator ops
    def trigger_scenario(self, zone_id: str, kind: str, intensity: float = 1.0):
        with self._lock:
            ev = self.mesh.inject(zone_id, kind, intensity)
            return {"ok": True, "event_id": ev.id, "zone": zone_id,
                    "kind": kind, "label": EVENT_LABELS.get(kind, kind)}

    def deploy_response(self, zone_id: str):
        """Dispatch responders: mitigate the event and mark incident responding."""
        with self._lock:
            self.mesh.mitigate_zone(zone_id)
            # in live mode the hazard is camera-driven — suppress the detection
            # for this zone so the response actually takes effect
            if self.mode == "live" and self._cameras is not None:
                self._cameras.clear_zone(zone_id)
                self.cv_flame[zone_id] = 0.0
                self.cv_smoke[zone_id] = 0.0
            self.incidents.acknowledge(zone_id)
            return {"ok": True, "zone": zone_id}

    def resolve_incident(self, zone_id: str):
        with self._lock:
            inc = self.incidents.resolve(zone_id, "Manually resolved by operator")
            if inc:
                self._resolved_ids.add(inc.id)
                self.analytics.record_incident_resolved(inc.duration_s)
            return {"ok": bool(inc)}

    # ------------------------------------------------------------- cameras / mode
    @property
    def cameras(self):
        """Lazily create + start the camera fleet on first access."""
        if self._cameras is None:
            try:
                from ..vision.camera_manager import CameraManager
                self._cameras = CameraManager()
                self._cameras.start_all()
            except Exception as e:
                print(f"[engine] camera init failed: {e}")
                self._cameras = None
        return self._cameras

    def set_mode(self, mode: str):
        if mode not in ("simulation", "live"):
            return {"ok": False, "error": "mode must be 'simulation' or 'live'"}
        with self._lock:
            if mode == self.mode:
                return {"ok": True, "mode": mode}
            self.mode = mode
            cams = self.cameras
            if mode == "live":
                # sim-injected events step aside; cameras become authoritative
                self.mesh.clear()
            else:
                # camera-driven hazards clear; sensor mesh resumes control
                self.cv_flame.clear(); self.cv_smoke.clear(); self.cv_people.clear()
                self.occupancy = {z.id: z.base_occupancy for z in OPERATIONAL_ZONES}
            if cams is not None:
                cams.on_mode_change(mode)
            self._recompute()
            return {"ok": True, "mode": mode}

    def trigger_camera(self, camera_id: str, kind: str):
        cams = self.cameras
        if cams is None:
            return {"ok": False, "error": "camera subsystem unavailable"}
        with self._lock:
            return cams.trigger(camera_id, kind)

    def reset(self):
        with self._lock:
            self.mesh.clear()
            self.incidents = IncidentManager()
            self.alerts = AlertManager()
            self.analytics = Analytics()
            self.hazard = HazardEngine()
            self.occupancy = {z.id: z.base_occupancy for z in OPERATIONAL_ZONES}
            self.cv_flame.clear()
            self.cv_people.clear()
            self.cv_smoke.clear()
            if self._cameras is not None:
                self._cameras.on_mode_change(self.mode)
            self._resolved_ids.clear()
            self._recompute()
            return {"ok": True}

    def build_report(self, incident_id: str):
        with self._lock:
            ctx = {"plant": self._last_snapshot.get("plant"),
                   "org": ORG_NAME,
                   "kpis": self._last_snapshot.get("kpis")}
            return self.incidents.build_report(incident_id, ctx)

    # ------------------------------------------------------------------- views
    def snapshot(self) -> dict:
        with self._lock:
            return self._last_snapshot

    def _zone_view(self, zr, reading) -> dict:
        return {
            "zone_id": zr.zone_id, "name": zr.name,
            "category": get_zone(zr.zone_id).category,
            "grid": get_zone(zr.zone_id).grid,
            "critical": get_zone(zr.zone_id).critical_asset,
            "score": zr.score, "band": zr.band, "color": zr.color,
            "trend": zr.trend, "occupancy": zr.occupancy,
            "factors": zr.factors, "drivers": zr.drivers,
            "sensors": {k: reading.get(k) for k in
                        ("temperature", "gas", "smoke", "vibration", "noise")},
            "flame": reading.get("fire", 0.0),
        }

    @staticmethod
    def _dominant_hazard(zr) -> str:
        # a confirmed flame dominates the narrative regardless of weighting
        if zr.factors.get("fire", 0) > 6 or "flame conf" in " ".join(zr.drivers):
            return "fire"
        if not zr.factors:
            return "unknown"
        key = max(zr.factors, key=zr.factors.get)
        return _HAZARD_OF_SENSOR.get(key, key)


# module-level singleton used by the server
engine = PlantEngine()
