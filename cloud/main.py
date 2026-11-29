"""SAFEX Responder — the cloud side of SAFEX AI, built for Cloud Run.

    edge laptop ──Pub/Sub push──▶ /pubsub/push ──▶ Firestore (incidents)
    responder phone ◀── FCM (sent by the edge to topic) ── tap opens this app
    responder phone ── "I'm responding" ──▶ /api/ack ──Pub/Sub──▶ edge
    Twilio receipts ──▶ /twilio/status ──Pub/Sub──▶ edge

The app shows each incident on Google Maps (site, volunteers' live positions,
Routes-API ETA) and on the building's own floor plan (fire room, people per
room, evacuation route). Every Google client is optional and lazily created:
without Firestore it keeps state in memory, which is fine for local testing
and *not* for Cloud Run with more than one instance.
"""
from __future__ import annotations
import base64
import hashlib
import hmac
import json
import os
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

PROJECT = os.environ.get("GCP_PROJECT") or os.environ.get("GOOGLE_CLOUD_PROJECT", "")
ACK_TOPIC = os.environ.get("SAFEX_ACK_TOPIC", "safex-acks")
FCM_TOPIC = os.environ.get("SAFEX_FCM_TOPIC", "safex-responders")
PUSH_TOKEN = os.environ.get("PUSH_TOKEN", "")            # secret on the push URL
RESPONDER_PIN = os.environ.get("RESPONDER_PIN", "")      # optional shared PIN
MAPS_BROWSER_KEY = os.environ.get("MAPS_BROWSER_KEY", "")  # referrer-restricted
MAPS_SERVER_KEY = os.environ.get("MAPS_SERVER_KEY", "")    # Routes API, server only
MAPS_MAP_ID = os.environ.get("MAPS_MAP_ID", "DEMO_MAP_ID")
FIREBASE_CONFIG = os.environ.get("FIREBASE_CONFIG", "")  # web app config JSON
FIREBASE_VAPID_KEY = os.environ.get("FIREBASE_VAPID_KEY", "")
TWILIO_AUTH_TOKEN = os.environ.get("TWILIO_AUTH_TOKEN", "")
SERVICE_URL = os.environ.get("SERVICE_URL", "").rstrip("/")   # this service's https URL

STATIC = Path(__file__).resolve().parent / "static"
app = FastAPI(title="SAFEX Responder", docs_url="/api/docs")


# ------------------------------------------------------------------ storage
class Store:
    """Firestore when available, memory otherwise."""

    def __init__(self):
        self._db = None
        self._tried = False
        self._lock = threading.Lock()
        self.mem_inc: dict = {}
        self.mem_vol: dict = {}

    @property
    def db(self):
        if not self._tried:
            self._tried = True
            try:
                from google.cloud import firestore
                self._db = firestore.Client(project=PROJECT or None)
                print("[store] Firestore connected")
            except Exception as e:
                print(f"[store] Firestore unavailable, using memory: {e}")
        return self._db

    @property
    def backend(self) -> str:
        return "firestore" if self.db else "memory"

    def upsert_incident(self, iid: str, patch: dict, event: dict = None):
        if self.db:
            doc = self.db.collection("incidents").document(iid)
            if event:
                from google.cloud import firestore
                patch = {**patch, "events": firestore.ArrayUnion([event])}
            doc.set(patch, merge=True)
            return
        with self._lock:
            cur = self.mem_inc.setdefault(iid, {"events": []})
            cur.update(patch)
            if event:
                cur["events"].append(event)

    def incidents(self, limit: int = 20) -> list:
        if self.db:
            from google.cloud import firestore
            q = (self.db.collection("incidents")
                 .order_by("updated", direction=firestore.Query.DESCENDING).limit(limit))
            return [d.to_dict() for d in q.stream()]
        with self._lock:
            return sorted(self.mem_inc.values(), key=lambda d: -d.get("updated", 0))[:limit]

    def put_volunteer(self, vid: str, data: dict):
        if self.db:
            self.db.collection("volunteers").document(vid).set(data, merge=True)
            return
        with self._lock:
            self.mem_vol[vid] = {**self.mem_vol.get(vid, {}), **data}

    def volunteers(self, since: float) -> list:
        if self.db:
            q = self.db.collection("volunteers").where("t", ">=", since)
            return [d.to_dict() for d in q.stream()]
        with self._lock:
            return [v for v in self.mem_vol.values() if v.get("t", 0) >= since]


store = Store()
_publisher = None


def publish_ack(event: dict) -> str:
    """Send a message back to the edge over the acks topic."""
    global _publisher
    if not PROJECT:
        return ""
    try:
        if _publisher is None:
            from google.cloud import pubsub_v1
            _publisher = pubsub_v1.PublisherClient()
        fut = _publisher.publish(_publisher.topic_path(PROJECT, ACK_TOPIC),
                                 json.dumps(event).encode(), type=event.get("type", ""))
        return fut.result(timeout=10)
    except Exception as e:
        print(f"[pubsub] ack publish failed: {e}")
        return ""


_fb_ready = False


def _firebase():
    global _fb_ready
    import firebase_admin
    if not _fb_ready:
        if not firebase_admin._apps:
            firebase_admin.initialize_app(options={"projectId": PROJECT} if PROJECT else None)
        _fb_ready = True
    from firebase_admin import messaging
    return messaging


def _pin_ok(request: Request) -> bool:
    return not RESPONDER_PIN or hmac.compare_digest(
        request.headers.get("X-Responder-Pin", ""), RESPONDER_PIN)


def _deny():
    return JSONResponse({"ok": False, "error": "PIN required"}, status_code=401)


# -------------------------------------------------------------------- pages
def _client_cfg() -> dict:
    try:
        fb = json.loads(FIREBASE_CONFIG) if FIREBASE_CONFIG else None
    except ValueError:
        fb = None
    return {"mapsKey": MAPS_BROWSER_KEY, "mapId": MAPS_MAP_ID, "firebase": fb,
            "vapidKey": FIREBASE_VAPID_KEY, "pinRequired": bool(RESPONDER_PIN)}


@app.get("/", response_class=HTMLResponse)
async def index():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    cfg = json.dumps(_client_cfg()).replace("</", "<\\/")
    return HTMLResponse(html.replace("/*__CFG__*/", f"window.CFG={cfg};"),
                        headers={"Cache-Control": "no-store"})


@app.get("/firebase-messaging-sw.js")
async def fcm_sw():
    """FCM background handler. Notifications carrying a `notification` block
    are shown by the SDK itself; this only routes the tap to the incident."""
    cfg = json.dumps(_client_cfg()["firebase"] or {})
    js = f"""
importScripts('https://www.gstatic.com/firebasejs/10.12.2/firebase-app-compat.js');
importScripts('https://www.gstatic.com/firebasejs/10.12.2/firebase-messaging-compat.js');
const CFG = {cfg};
if (CFG.apiKey) {{ firebase.initializeApp(CFG); firebase.messaging(); }}
self.addEventListener('notificationclick', e => {{
  e.notification.close();
  const d = (e.notification.data && (e.notification.data.FCM_MSG || {{}}).data) || e.notification.data || {{}};
  const url = '/?incident=' + encodeURIComponent(d.incident_id || '');
  e.waitUntil(clients.openWindow(url));
}});
"""
    return Response(js, media_type="application/javascript",
                    headers={"Cache-Control": "no-store"})


@app.get("/healthz")
async def healthz():
    return {"ok": True, "store": store.backend, "project": PROJECT or None,
            "maps": bool(MAPS_BROWSER_KEY), "routes": bool(MAPS_SERVER_KEY),
            "fcm": bool(FIREBASE_CONFIG and FIREBASE_VAPID_KEY)}


# ------------------------------------------------------------- Pub/Sub in
@app.post("/pubsub/push")
async def pubsub_push(request: Request, token: str = ""):
    if PUSH_TOKEN and not hmac.compare_digest(token, PUSH_TOKEN):
        return Response(status_code=403)
    env = await request.json()
    msg = (env or {}).get("message") or {}
    try:
        ev = json.loads(base64.b64decode(msg.get("data", "")).decode() or "{}")
    except Exception:
        return Response(status_code=204)            # unparseable: ack and drop
    inc = ev.get("incident") or {}
    iid = inc.get("incident_id")
    if not iid:
        return Response(status_code=204)
    kind = ev.get("type", "")
    patch = {"id": iid, "site_id": ev.get("site_id", ""),
             "zone_id": inc.get("zone_id"), "zone_name": inc.get("zone_name"),
             "hazard": inc.get("hazard"), "severity": inc.get("severity"),
             "score": inc.get("score"), "drill": inc.get("drill", False),
             "status": "DISMISSED" if kind == "incident.false_alarm" else inc.get("status"),
             "detected": inc.get("detected"), "updated": time.time(),
             "last_event": kind}
    if ev.get("context"):
        patch["context"] = ev["context"]
    if ev.get("text"):
        patch["text"] = ev["text"]
    if ev.get("decision"):
        patch["decision"] = ev["decision"]
    if ev.get("snapshot_url"):
        patch["snapshot_url"] = ev["snapshot_url"]
    # edge publish time -> cloud receive time: the uplink leg of the latency
    lag = round((time.time() - float(ev.get("ts") or time.time())) * 1000)
    store.upsert_incident(iid, patch, {"type": kind, "t": time.time(), "uplink_ms": lag})
    return Response(status_code=204)


# ------------------------------------------------------------- responder API
@app.get("/api/incidents")
async def api_incidents(request: Request):
    if not _pin_ok(request):
        return _deny()
    return {"incidents": store.incidents(), "store": store.backend, "now": time.time()}


@app.post("/api/ack")
async def api_ack(request: Request):
    if not _pin_ok(request):
        return _deny()
    b = await request.json()
    iid = str(b.get("incident_id", ""))[:40]
    who = str(b.get("responder", "responder"))[:60] or "responder"
    if not iid:
        return JSONResponse({"ok": False, "error": "incident_id required"}, status_code=400)
    ack = {"responder": who, "eta_min": b.get("eta_min"), "t": time.time()}
    store.upsert_incident(iid, {"updated": time.time()}, {"type": "responder_ack", **ack})
    mid = publish_ack({"type": "responder_ack", "incident_id": iid, **ack})
    return {"ok": True, "relayed_to_site": bool(mid)}


@app.post("/api/volunteers")
async def api_volunteer(request: Request):
    if not _pin_ok(request):
        return _deny()
    b = await request.json()
    vid = str(b.get("id", ""))[:40]
    try:
        lat, lng = float(b["lat"]), float(b["lng"])
    except (KeyError, TypeError, ValueError):
        return JSONResponse({"ok": False, "error": "lat/lng required"}, status_code=400)
    if not vid:
        return JSONResponse({"ok": False, "error": "id required"}, status_code=400)
    store.put_volunteer(vid, {"id": vid, "name": str(b.get("name", "Volunteer"))[:40],
                              "role": str(b.get("role", "volunteer"))[:20],
                              "lat": lat, "lng": lng, "t": time.time()})
    return {"ok": True}


@app.get("/api/volunteers")
async def api_volunteers(request: Request):
    if not _pin_ok(request):
        return _deny()
    return {"volunteers": store.volunteers(time.time() - 1800)}


@app.post("/api/eta")
async def api_eta(request: Request):
    """Drive time from the responder to the site — Google Routes API."""
    if not _pin_ok(request):
        return _deny()
    if not MAPS_SERVER_KEY:
        return JSONResponse({"ok": False, "error": "MAPS_SERVER_KEY not set"}, status_code=501)
    b = await request.json()
    try:
        o = {"latitude": float(b["from"]["lat"]), "longitude": float(b["from"]["lng"])}
        d = {"latitude": float(b["to"]["lat"]), "longitude": float(b["to"]["lng"])}
    except (KeyError, TypeError, ValueError):
        return JSONResponse({"ok": False, "error": "from/to lat,lng required"}, status_code=400)
    req = urllib.request.Request(
        "https://routes.googleapis.com/directions/v2:computeRoutes",
        data=json.dumps({"origin": {"location": {"latLng": o}},
                         "destination": {"location": {"latLng": d}},
                         "travelMode": "DRIVE",
                         "routingPreference": "TRAFFIC_AWARE"}).encode(),
        headers={"Content-Type": "application/json",
                 "X-Goog-Api-Key": MAPS_SERVER_KEY,
                 "X-Goog-FieldMask": "routes.duration,routes.distanceMeters"})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            res = json.loads(r.read())
        route = (res.get("routes") or [{}])[0]
        secs = int(str(route.get("duration", "0s")).rstrip("s") or 0)
        return {"ok": True, "eta_min": round(secs / 60, 1),
                "distance_km": round(route.get("distanceMeters", 0) / 1000, 2)}
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)[:200]}, status_code=502)


@app.post("/api/fcm/register")
async def api_fcm_register(request: Request):
    """Subscribe a browser's FCM token to the responders topic (the edge
    sends every emergency push to that topic)."""
    if not _pin_ok(request):
        return _deny()
    b = await request.json()
    tok = str(b.get("token", ""))
    if not tok:
        return JSONResponse({"ok": False, "error": "token required"}, status_code=400)
    try:
        res = _firebase().subscribe_to_topic([tok], FCM_TOPIC)
        return {"ok": res.success_count == 1, "topic": FCM_TOPIC,
                "errors": [e.reason for e in res.errors]}
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)[:200]}, status_code=502)


# -------------------------------------------------- Twilio delivery receipts
@app.post("/twilio/status")
async def twilio_status(request: Request):
    raw = (await request.body()).decode("utf-8", "replace")
    form = dict(urllib.parse.parse_qsl(raw, keep_blank_values=True))
    url = SERVICE_URL + "/twilio/status"
    data = url + "".join(k + form[k] for k in sorted(form))
    sig = base64.b64encode(hmac.new(TWILIO_AUTH_TOKEN.encode(), data.encode(),
                                    hashlib.sha1).digest()).decode()
    if not (TWILIO_AUTH_TOKEN and SERVICE_URL and
            hmac.compare_digest(sig, request.headers.get("X-Twilio-Signature", ""))):
        return Response(status_code=403)
    publish_ack({"type": "delivery", "provider": "twilio",
                 "provider_id": form.get("MessageSid", ""),
                 "status": form.get("MessageStatus", ""),
                 "error": form.get("ErrorCode", "")})
    return Response(status_code=204)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8080")))
