"""Emergency dispatch: admin approval -> WhatsApp / FCM / Pub/Sub.

Flow for every fire or smoke incident:

  1. detection   the engine opens the incident and calls `on_incident`; a
                 camera snapshot is captured and (if configured) Gemini gives
                 an advisory second opinion on it.
  2. approval    the operator sees it on the dashboard with a countdown and
                 can APPROVE or mark it a FALSE ALARM.
  3. dispatch    approval, or no answer within APPROVAL_TIMEOUT_S, builds the
                 report from the *current* plant state and current camera
                 frame and queues it on every configured channel.

The decision is a compare-and-set under one lock: the first of approve /
dismiss / timeout wins and the others become no-ops, and the outbox key is
unique per incident and channel, so a report can never be sent twice.

Every step is timestamped, so each incident carries its own latency proof:
detect -> alert -> decision -> provider accepted -> delivered -> responder ack.
"""
from __future__ import annotations
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional

from .. import settings as S
from ..integrations import google_cloud as G
from ..integrations import whatsapp as WA
from .audit import audit
from .outbox import Outbox

SNAP_DIR = Path(__file__).resolve().parents[2] / "data" / "dispatch" / "snapshots"
CRITICAL_SCORE = 85.0          # a muted (dismissed) zone still alarms at this


def _clock(t: Optional[float]) -> str:
    return datetime.fromtimestamp(t).strftime("%H:%M:%S") if t else ""


@dataclass
class Approval:
    incident_id: str
    zone_id: str
    zone_name: str
    hazard: str
    severity: str
    score: float
    drill: bool
    detected: float                      # incident opened (first detection)
    alerted: float                       # approval request shown to operator
    deadline: float
    status: str = "PENDING"   # PENDING | APPROVED | AUTO_ESCALATED | DISMISSED | MUTED
    decided: Optional[float] = None
    decided_by: str = ""
    snapshot: str = ""                   # detection-time image path
    dispatch_snapshot: str = ""          # image actually sent
    camera: str = ""
    gemini: Optional[Dict] = None
    channels: Dict[str, Dict] = field(default_factory=dict)  # key -> {channel,status,...}
    enqueued: Optional[float] = None
    first_sent: Optional[float] = None
    first_delivered: Optional[float] = None
    responder_ack: Optional[Dict] = None
    stand_down: bool = False
    note: str = ""

    def latency(self) -> Dict[str, Optional[int]]:
        def ms(a, b):
            return int((b - a) * 1000) if a and b else None
        ack_t = (self.responder_ack or {}).get("t")
        return {"detect_to_alert_ms": ms(self.detected, self.alerted),
                "alert_to_decision_ms": ms(self.alerted, self.decided),
                "decision_to_queued_ms": ms(self.decided, self.enqueued),
                "decision_to_sent_ms": ms(self.decided, self.first_sent),
                "sent_to_delivered_ms": ms(self.first_sent, self.first_delivered),
                "detect_to_sent_ms": ms(self.detected, self.first_sent),
                "detect_to_delivered_ms": ms(self.detected, self.first_delivered),
                "detect_to_responder_ack_ms": ms(self.detected, ack_t)}

    def view(self, now: float) -> Dict:
        return {"incident_id": self.incident_id, "zone_id": self.zone_id,
                "zone_name": self.zone_name, "hazard": self.hazard,
                "severity": self.severity, "score": self.score,
                "drill": self.drill, "status": self.status,
                "remaining_s": (round(max(0.0, self.deadline - now), 1)
                                if self.status == "PENDING" else 0),
                "timeout_s": S.APPROVAL_TIMEOUT_S,
                "detected": self.detected, "detected_clock": _clock(self.detected),
                "decided_clock": _clock(self.decided), "decided_by": self.decided_by,
                "has_snapshot": bool(self.snapshot or self.dispatch_snapshot),
                "camera": self.camera, "gemini": self.gemini,
                "channels": list(self.channels.values()),
                "latency": self.latency(), "responder_ack": self.responder_ack,
                "stand_down": self.stand_down, "note": self.note}


class DispatchCenter:
    def __init__(self, outbox: Optional[Outbox] = None):
        self._lock = threading.RLock()
        self.outbox = outbox or Outbox()
        self.approvals: Dict[str, Approval] = {}
        self._order: List[str] = []
        self._muted: Dict[str, float] = {}          # zone -> muted until
        self._context: Optional[Callable[[str], Dict]] = None
        self._log: Optional[Callable[[str, str, str], None]] = None
        self._clear_zone: Optional[Callable[[str, str], None]] = None
        self._thread: Optional[threading.Thread] = None

        self.outbox.register("whatsapp", WA.send)
        self.outbox.register("fcm", self._send_fcm)
        self.outbox.register("pubsub", self._send_pubsub)
        self.outbox.listen(self._on_outbox)
        self.outbox.every(3.0, self._poll_twilio)
        self.outbox.every(2.0, self._pull_acks)

    # ------------------------------------------------------------ wiring
    def attach(self, context: Callable[[str], Dict],
               log: Callable[[str, str, str], None],
               clear_zone: Callable[[str, str], None]):
        """context(zone_id) -> report context incl. image bytes;
        log(incident_id, kind, message) -> incident timeline;
        clear_zone(zone_id, reason) -> drop a false alarm from the engine."""
        self._context, self._log, self._clear_zone = context, log, clear_zone

    def start(self):
        self.outbox.start()
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, daemon=True,
                                            name="dispatch-timer")
            self._thread.start()

    def _loop(self):
        while True:
            time.sleep(0.1)
            try:
                self.check_deadlines()
            except Exception as e:
                print(f"[dispatch] timer error: {e}")

    def _timeline(self, incident_id: str, kind: str, msg: str):
        if self._log:
            try:
                self._log(incident_id, kind, msg)
            except Exception as e:
                print(f"[dispatch] timeline log failed: {e}")

    # -------------------------------------------------------- detection
    def on_incident(self, incident, mode: str, score: float) -> Optional[Approval]:
        """Called by the engine (under its lock) for each active fire/smoke
        incident. Idempotent per incident id; never blocks on I/O."""
        now = time.time()
        with self._lock:
            if incident.id in self.approvals:
                return None
            muted_until = self._muted.get(incident.zone_id, 0)
            muted = now < muted_until and score < CRITICAL_SCORE
            ap = Approval(incident_id=incident.id, zone_id=incident.zone_id,
                          zone_name=incident.zone_name,
                          hazard=incident.hazard_kind, severity=incident.severity,
                          score=round(score, 1), drill=(mode != "live"),
                          detected=incident.opened, alerted=now,
                          deadline=now + S.APPROVAL_TIMEOUT_S,
                          status="MUTED" if muted else "PENDING")
            if muted:
                ap.note = (f"Zone dismissed as a false alarm "
                           f"{int(S.FALSE_ALARM_COOLDOWN_S - (muted_until - now))}s ago; "
                           f"re-alarms only if it reaches CRITICAL.")
            self.approvals[incident.id] = ap
            self._order.insert(0, incident.id)
            del self._order[60:]
        incident.log("note", "Repeat detection in a zone just dismissed as a false "
                     "alarm — muted, not dispatched." if muted else
                     f"Awaiting admin approval — auto-dispatch in "
                     f"{int(S.APPROVAL_TIMEOUT_S)}s.")
        audit.record("dispatch.approval_requested" if not muted else "dispatch.muted",
                     f"{ap.hazard.title()} in {ap.zone_name}: "
                     + ("muted (recent false alarm)" if muted else "approval requested"),
                     subject=ap.zone_id,
                     detail={"incident": ap.incident_id, "score": ap.score,
                             "drill": ap.drill})
        self._publish_event(ap, "incident.detected")
        if not muted:
            threading.Thread(target=self._capture_and_verify, args=(ap,),
                             daemon=True).start()
        return ap

    def _capture_and_verify(self, ap: Approval):
        ctx = self._ctx(ap.zone_id)
        img = ctx.get("image")
        if img:
            ap.snapshot = self._save_image(ap.incident_id, "detect", img)
            ap.camera = ctx.get("camera", "")
        if img and G.gemini_configured():
            try:
                ap.gemini = G.gemini_verify(img, ap.hazard, ap.zone_name)
                self._timeline(ap.incident_id, "note",
                               f"Gemini second opinion: {ap.gemini['verdict']} "
                               f"({int(ap.gemini['confidence'] * 100)}%) — "
                               f"{ap.gemini.get('reason', '')[:140]}")
            except Exception as e:
                ap.gemini = {"verdict": "unavailable", "confidence": 0,
                             "reason": str(e)[:160]}

    def _ctx(self, zone_id: str) -> Dict:
        if not self._context:
            return {}
        try:
            return self._context(zone_id) or {}
        except Exception as e:
            print(f"[dispatch] context build failed: {e}")
            return {}

    @staticmethod
    def _save_image(incident_id: str, tag: str, jpg: bytes) -> str:
        SNAP_DIR.mkdir(parents=True, exist_ok=True)
        p = SNAP_DIR / f"{incident_id}-{tag}-{int(time.time())}.jpg"
        p.write_bytes(jpg)
        return str(p)

    # ---------------------------------------------------------- decisions
    def _decide(self, incident_id: str, status: str, actor: str) -> Dict:
        with self._lock:
            ap = self.approvals.get(incident_id)
            if ap is None:
                return {"ok": False, "error": "unknown incident"}
            if ap.status != "PENDING":
                return {"ok": False, "status": ap.status,
                        "error": f"already {ap.status.lower()}"}
            ap.status, ap.decided, ap.decided_by = status, time.time(), actor
        return {"ok": True, "approval": ap}

    def approve(self, incident_id: str, actor: str = "admin") -> Dict:
        r = self._decide(incident_id, "APPROVED", actor)
        if not r["ok"]:
            return r
        ap = r["approval"]
        self._timeline(ap.incident_id, "response",
                       f"Admin approved the alert after "
                       f"{ap.decided - ap.alerted:.1f}s — dispatching.")
        self._dispatch(ap, "Approved by admin")
        return {"ok": True, "status": ap.status, "incident_id": incident_id}

    def check_deadlines(self, now: Optional[float] = None):
        now = now or time.time()
        with self._lock:
            due = [a.incident_id for a in self.approvals.values()
                   if a.status == "PENDING" and now >= a.deadline]
        for iid in due:
            r = self._decide(iid, "AUTO_ESCALATED", "timeout")
            if r["ok"]:
                ap = r["approval"]
                self._timeline(iid, "escalation",
                               f"No admin response in {int(S.APPROVAL_TIMEOUT_S)}s — "
                               "auto-escalating with the current camera view.")
                self._dispatch(ap, f"Auto-escalated: no admin response in "
                                   f"{int(S.APPROVAL_TIMEOUT_S)}s")

    def dismiss(self, incident_id: str, actor: str = "admin",
                reason: str = "False alarm") -> Dict:
        """False alarm. Before dispatch: nothing is sent. After dispatch: a
        STAND DOWN follows on the same channels. Either way the zone is muted
        for FALSE_ALARM_COOLDOWN_S unless it escalates to CRITICAL."""
        with self._lock:
            ap = self.approvals.get(incident_id)
            if ap is None:
                return {"ok": False, "error": "unknown incident"}
            was = ap.status
            if was == "DISMISSED":
                return {"ok": False, "error": "already dismissed"}
            if was == "PENDING":
                ap.decided, ap.decided_by = time.time(), actor
            ap.status = "DISMISSED"
            self._muted[ap.zone_id] = time.time() + S.FALSE_ALARM_COOLDOWN_S
            send_stand_down = was in ("APPROVED", "AUTO_ESCALATED")
            ap.stand_down = send_stand_down
        audit.record("dispatch.false_alarm",
                     f"{ap.zone_name}: marked false alarm by {actor}"
                     + (" after dispatch — stand-down sent" if send_stand_down else ""),
                     actor=actor, subject=ap.zone_id,
                     detail={"incident": incident_id, "was": was, "reason": reason})
        self._timeline(incident_id, "note",
                       f"Marked FALSE ALARM by {actor}"
                       + (" — stand-down sent to responders." if send_stand_down
                          else " — nothing dispatched."))
        if send_stand_down:
            self._enqueue_all(ap, "standdown",
                              self._stand_down_text(ap), "", {"kind": "standdown"})
        self._publish_event(ap, "incident.false_alarm")
        if self._clear_zone:
            try:
                self._clear_zone(ap.zone_id, f"False alarm — dismissed by {actor}")
            except Exception as e:
                print(f"[dispatch] clear zone failed: {e}")
        return {"ok": True, "status": "DISMISSED", "stand_down": send_stand_down}

    # ----------------------------------------------------------- dispatch
    def _dispatch(self, ap: Approval, decision: str):
        """Build the report from the state *now* and queue it everywhere."""
        ctx = self._ctx(ap.zone_id)
        img = ctx.get("image")
        if img:
            ap.dispatch_snapshot = self._save_image(ap.incident_id, "dispatch", img)
            ap.camera = ctx.get("camera", ap.camera)
        image_path = ap.dispatch_snapshot or ap.snapshot
        text = compose_report(ctx, ap, decision)
        audit.record("dispatch.decided", f"{ap.incident_id}: {decision}",
                     actor=ap.decided_by, subject=ap.zone_id,
                     detail={"incident": ap.incident_id, "status": ap.status,
                             "latency": ap.latency()})
        self._enqueue_all(ap, "report", text, image_path, ctx, decision=decision)

    def _enqueue_all(self, ap: Approval, kind: str, text: str, image_path: str,
                     ctx: Dict, decision: str = ""):
        iid = ap.incident_id
        ap.enqueued = ap.enqueued or time.time()
        caption = f"{iid} · {ap.zone_name} · camera view at dispatch"
        skip_wa = ap.drill and not S.WHATSAPP_SEND_DRILLS and WA.provider() != "console"
        for to in (WA.recipients() or ["(no WHATSAPP_TO set)"]):
            key = f"{iid}:{kind}:whatsapp:{to}"
            status = "skipped" if (skip_wa or to.startswith("(")) else "queued"
            note = ("drill — WHATSAPP_SEND_DRILLS is off" if skip_wa else
                    "WHATSAPP_TO not configured" if to.startswith("(") else "")
            self.outbox.enqueue(key, "whatsapp", kind, iid, to,
                                {"text": text, "caption": caption},
                                media_path=image_path, status=status,
                                drill=ap.drill, note=note)
            self._track(ap, key, "whatsapp", status, note)
        if G.fcm_configured():
            key = f"{iid}:{kind}:fcm"
            title = (("DRILL · " if ap.drill else "") +
                     ("STAND DOWN — " if kind == "standdown" else "🔥 ") +
                     f"{ap.hazard.upper()} · {ap.zone_name}")
            body = (self._stand_down_text(ap) if kind == "standdown" else
                    f"{ap.severity} · score {ap.score} · "
                    f"{ctx.get('zone', {}).get('floor_name', '')} · "
                    f"{ctx.get('route', {}).get('exit_name') or 'see map'}")
            self.outbox.enqueue(key, "fcm", kind, iid, S.FCM_TOPIC,
                                {"title": title, "body": body,
                                 "data": {"incident_id": iid, "kind": kind,
                                          "zone": ap.zone_name,
                                          "severity": ap.severity,
                                          "drill": str(ap.drill).lower()}},
                                drill=ap.drill)
            self._track(ap, key, "fcm", "queued")
        if G.pubsub_configured():
            self._publish_event(ap, f"incident.{kind}", ctx=ctx, text=text,
                                image_path=image_path, decision=decision)

    def _publish_event(self, ap: Approval, event: str, ctx: Optional[Dict] = None,
                       text: str = "", image_path: str = "", decision: str = ""):
        if not G.pubsub_configured():
            return
        key = f"{ap.incident_id}:{event}:pubsub"
        body = {"type": event, "site_id": S.SITE_ID, "incident": ap.view(time.time()),
                "decision": decision, "text": text, "ts": time.time()}
        if ctx:
            body["context"] = {k: v for k, v in ctx.items() if k != "image"}
        self.outbox.enqueue(key, "pubsub", event, ap.incident_id, S.PUBSUB_TOPIC,
                            body, media_path=image_path, drill=ap.drill)
        if event.endswith("report"):
            self._track(ap, key, "pubsub", "queued")

    @staticmethod
    def _track(ap: Approval, key: str, channel: str, status: str, note: str = ""):
        ap.channels[key] = {"key": key, "channel": channel, "status": status,
                            "note": note, "error": ""}

    def _stand_down_text(self, ap: Approval) -> str:
        return (f"✅ *STAND DOWN — FALSE ALARM*\nIncident {ap.incident_id} "
                f"({ap.zone_name}) was verified as a false alarm by the site "
                f"operator at {datetime.now().strftime('%H:%M:%S')}. "
                "No response is required.")

    # ---------------------------------------------------- channel senders
    def _send_fcm(self, row: Dict) -> Dict:
        p = row["payload"]
        link = (f"{S.RESPONDER_APP_URL}/?incident={row['incident_id']}"
                if S.RESPONDER_APP_URL else "")
        name = G.fcm_send(p["title"], p["body"], p.get("data", {}), link)
        return {"status": "sent", "provider_id": name}

    def _send_pubsub(self, row: Dict) -> Dict:
        body = dict(row["payload"])
        if row.get("media_path") and G.gcs_configured():
            try:
                body["snapshot_url"], _ = WA.hosted_image_url(row)
            except Exception as e:
                body["snapshot_error"] = str(e)[:160]
        mid = G.pubsub_publish(body, {"type": row["kind"],
                                      "incident_id": row["incident_id"],
                                      "site_id": S.SITE_ID, "key": row["key"]})
        return {"status": "sent", "provider_id": mid}

    # ----------------------------------------------------- receipts / acks
    def _on_outbox(self, event: str, row: Dict):
        with self._lock:
            ap = self.approvals.get(row.get("incident_id", ""))
            if ap is None:
                return
            ch = ap.channels.get(row["key"])
            if ch is not None:
                ch.update(status=row["status"], error=row.get("last_error", ""),
                          note=row.get("note") or ch.get("note", ""))
            first_sent = first_deliv = False
            if row["kind"] == "report" and event in ("sent", "dry_run") and not ap.first_sent:
                ap.first_sent, first_sent = time.time(), True
            if (row["kind"] == "report" and event in ("delivered", "read")
                    and not ap.first_delivered):
                ap.first_delivered, first_deliv = time.time(), True
        if first_sent:
            lat = ap.latency()
            self._timeline(ap.incident_id, "response",
                           f"Report {'logged (dry run)' if event == 'dry_run' else 'accepted'} "
                           f"via {row['channel']} — {lat['detect_to_sent_ms']} ms after detection.")
            audit.record("dispatch.sent", f"{ap.incident_id} via {row['channel']}",
                         subject=ap.zone_id, detail={"incident": ap.incident_id,
                                                     "event": event, "latency": lat})
        if first_deliv:
            lat = ap.latency()
            self._timeline(ap.incident_id, "response",
                           f"WhatsApp report delivered — "
                           f"{lat['detect_to_delivered_ms']} ms after detection.")
            audit.record("dispatch.delivered", f"{ap.incident_id} delivered",
                         subject=ap.zone_id, detail={"incident": ap.incident_id,
                                                     "latency": lat})
        if event == "failed":
            self._timeline(ap.incident_id, "note",
                           f"{row['channel']} send failed: {row.get('last_error', '')[:120]}")

    def _poll_twilio(self):
        if WA.provider() != "twilio":
            return
        cutoff = time.time() - 900
        for row in self.outbox.rows(limit=40):
            if (row["channel"] == "whatsapp" and row["status"] == "sent"
                    and row["provider_id"] and (row["sent_at"] or 0) > cutoff):
                st = WA.twilio_status(row["provider_id"])
                s = st.get("status", "")
                if s in ("delivered", "read"):
                    self.outbox.mark_by_provider_id(row["provider_id"], s)
                elif s in ("failed", "undelivered"):
                    self.outbox.mark_by_provider_id(
                        row["provider_id"], "failed",
                        f"twilio {s} {st.get('error_code')}: {st.get('error_message') or ''}")

    def _pull_acks(self):
        if not G.acks_configured():
            return
        for msg in G.pubsub_pull():
            self.handle_remote(msg)

    def handle_remote(self, msg: Dict):
        """Messages relayed by the Cloud Run service: responder acks and
        provider delivery receipts."""
        t = msg.get("type")
        if t == "delivery":
            st = msg.get("status", "")
            if st in ("delivered", "read"):
                self.outbox.mark_by_provider_id(msg.get("provider_id", ""), st)
            elif st in ("failed", "undelivered"):
                self.outbox.mark_by_provider_id(msg.get("provider_id", ""), "failed",
                                                msg.get("error", st))
        elif t == "responder_ack":
            iid = msg.get("incident_id", "")
            with self._lock:
                ap = self.approvals.get(iid)
                if ap is None or ap.responder_ack:
                    return
                ap.responder_ack = {"t": time.time(),
                                    "responder": str(msg.get("responder", "responder"))[:60],
                                    "eta_min": msg.get("eta_min")}
            lat = ap.latency()["detect_to_responder_ack_ms"]
            self._timeline(iid, "response",
                           f"Responder {ap.responder_ack['responder']} acknowledged "
                           f"— {lat} ms after detection"
                           + (f", ETA {msg.get('eta_min')} min" if msg.get("eta_min") else "") + ".")
            audit.record("dispatch.responder_ack", f"{iid} acknowledged",
                         subject=ap.zone_id, detail={"incident": iid, "latency_ms": lat,
                                                     **ap.responder_ack})

    # -------------------------------------------------------------- views
    def snapshot_path(self, incident_id: str) -> Optional[str]:
        ap = self.approvals.get(incident_id)
        if not ap:
            return None
        return ap.dispatch_snapshot or ap.snapshot or None

    def view(self) -> Dict:
        now = time.time()
        with self._lock:
            items = [self.approvals[i].view(now) for i in self._order
                     if i in self.approvals][:12]
        sent = [a["latency"] for a in items if a["latency"]["detect_to_sent_ms"] is not None]
        return {
            "timeout_s": S.APPROVAL_TIMEOUT_S,
            "pending": [a for a in items if a["status"] == "PENDING"],
            "recent": items,
            "outbox": self.outbox.stats(),
            "whatsapp": WA.status(),
            "google": G.status(),
            "latency_summary": _summarise(sent),
        }

    def reset(self):
        with self._lock:
            self.approvals.clear()
            self._order.clear()
            self._muted.clear()


def _summarise(lat: List[Dict]) -> Dict:
    out = {"incidents": len(lat)}
    for k in ("detect_to_alert_ms", "alert_to_decision_ms", "decision_to_sent_ms",
              "sent_to_delivered_ms", "detect_to_sent_ms", "detect_to_delivered_ms",
              "detect_to_responder_ack_ms"):
        vals = sorted(v[k] for v in lat if v.get(k) is not None)
        if vals:
            out[k] = {"median": vals[len(vals) // 2], "max": vals[-1], "n": len(vals)}
    return out


# --------------------------------------------------------------- report
def compose_report(ctx: Dict, ap: Approval, decision: str) -> str:
    z = ctx.get("zone", {}) or {}
    route = ctx.get("route", {}) or {}
    head = ("🧪 *DRILL — NOT A REAL EMERGENCY*\n" if ap.drill else "") + \
           (f"Attention {S.WHATSAPP_TO_NAME},\n" if S.WHATSAPP_TO_NAME else "") + \
           f"🔥 *SAFEX EMERGENCY — {ap.hazard.upper()}*"
    when = datetime.fromtimestamp(ap.detected).strftime("%d %b %Y %H:%M:%S")
    lines = [head,
             f"Incident: *{ap.incident_id}*",
             f"Detected: {when}",
             f"Decision: {decision}",
             "",
             "📍 *Fire origin*",
             f"Site: {ctx.get('org', '')}"]
    if ctx.get("address"):
        lines.append(f"Address: {ctx['address']}")
    lines += [f"Floor: {z.get('floor_name', '?')}",
              f"Room/zone: {ap.zone_name} ({ap.zone_id})"]
    if z.get("x") is not None:
        lines.append(f"Plan position: x={z['x']:.2f}, y={z['y']:.2f} (0-1 floor-plan coords)")
    if ctx.get("maps_url"):
        lines.append(f"Map: {ctx['maps_url']}")
    lines += ["",
              f"⚠️ *Hazard*: {ctx.get('score', ap.score)}/100 {ctx.get('band', ap.severity)}"
              f" · {ap.hazard} detected · incident {ctx.get('incident_status', 'OPEN')}"]
    if ap.gemini and ap.gemini.get("verdict") not in (None, "unavailable"):
        lines.append(f"AI check (Gemini): {ap.gemini['verdict']} "
                     f"{int(ap.gemini.get('confidence', 0) * 100)}%")
    people = ctx.get("people", []) or []
    lines += ["", f"👥 *People*: {ctx.get('occupancy', 0)} in {ap.zone_name}; "
                  f"{ctx.get('people_at_risk', 0)} at risk site-wide"]
    for p in people[:6]:
        pos = f" @({p['x']:.2f},{p['y']:.2f})" if p.get("x") is not None else ""
        lines.append(f"• {p['name']} [{p['floor_name']}]: {p['occupancy']}{pos}")
    lines += ["", "🚪 *Evacuation*"]
    if route.get("path_names"):
        lines.append("Route: " + " → ".join(route["path_names"][:8]))
    if route.get("exit_name"):
        lines.append(f"Nearest safe exit: {route['exit_name']}")
    elif route.get("blocked"):
        lines.append("Route: ALL EXITS BLOCKED from this zone — rescue needed")
    if ctx.get("blocked_names"):
        lines.append("Avoid: " + ", ".join(ctx["blocked_names"][:5]))
    lines += ["", "🚒 *Responder instructions*"]
    lines += [f"• {i}" for i in (ctx.get("instructions") or [])[:4]]
    if ctx.get("responder_url"):
        lines.append(f"Live map: {ctx['responder_url']}/?incident={ap.incident_id}")
    lines.append(f"📷 Camera: {ap.camera or 'no camera covers this zone'}")
    if ap.dispatch_snapshot or ap.snapshot:
        lines.append(f"Snapshot saved on the SAFEX console for {ap.incident_id}.")
    return "\n".join(lines)


dispatch = DispatchCenter()
