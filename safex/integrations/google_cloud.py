"""Google Cloud: Pub/Sub, Firebase Cloud Messaging, Cloud Storage, Gemini.

REST calls over the shared stdlib client; google-auth (already a dependency
of the vision stack) only mints the OAuth token from the service account.
Each service is "configured" only when its settings are present, and callers
check that first, so an unconfigured service is skipped, not failed.
"""
from __future__ import annotations
import base64
import binascii
import hashlib
import json
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from typing import Dict, Optional

from .. import settings as S
from .http import PermanentError, TransientError, request

_SCOPES = ["https://www.googleapis.com/auth/cloud-platform",
           "https://www.googleapis.com/auth/firebase.messaging"]
_creds = None
_creds_lock = threading.Lock()


# ------------------------------------------------------------------ auth
def _credentials():
    global _creds
    with _creds_lock:
        if _creds is None:
            try:
                if S.GOOGLE_APPLICATION_CREDENTIALS:
                    from google.oauth2 import service_account
                    _creds = service_account.Credentials.from_service_account_file(
                        S.GOOGLE_APPLICATION_CREDENTIALS, scopes=_SCOPES)
                else:
                    import google.auth
                    _creds, _ = google.auth.default(scopes=_SCOPES)
            except Exception as e:
                raise PermanentError(f"Google credentials unavailable: {e}") from None
        return _creds


def _token() -> str:
    creds = _credentials()
    with _creds_lock:
        if not creds.valid:
            try:
                from google.auth.transport.requests import Request
                creds.refresh(Request())
            except Exception as e:
                # token endpoint unreachable looks exactly like being offline
                raise TransientError(f"Google token refresh failed: {e}") from None
        return creds.token


def _auth_headers() -> Dict[str, str]:
    return {"Authorization": f"Bearer {_token()}"}


# ---------------------------------------------------------------- config
def pubsub_configured() -> bool:
    return bool(S.GCP_PROJECT and S.PUBSUB_TOPIC)


def acks_configured() -> bool:
    return bool(S.GCP_PROJECT and S.PUBSUB_ACK_SUBSCRIPTION)


def fcm_configured() -> bool:
    return bool(S.GCP_PROJECT and S.FCM_TOPIC)


def gcs_configured() -> bool:
    return bool(S.GCS_BUCKET)


def gemini_configured() -> bool:
    return bool(S.GEMINI_API_KEY)


def status() -> Dict[str, bool]:
    return {"pubsub": pubsub_configured(), "pubsub_acks": acks_configured(),
            "fcm": fcm_configured(), "cloud_storage": gcs_configured(),
            "gemini": gemini_configured(),
            "responder_app": bool(S.RESPONDER_APP_URL)}


# --------------------------------------------------------------- Pub/Sub
def pubsub_publish(event: Dict, attributes: Dict[str, str]) -> str:
    url = (f"https://pubsub.googleapis.com/v1/projects/{S.GCP_PROJECT}"
           f"/topics/{S.PUBSUB_TOPIC}:publish")
    data = base64.b64encode(json.dumps(event, default=str).encode()).decode()
    res = request("POST", url, headers=_auth_headers(), json_body={
        "messages": [{"data": data,
                      "attributes": {k: str(v) for k, v in attributes.items()}}]})
    ids = (res or {}).get("messageIds") or []
    return ids[0] if ids else ""


def pubsub_pull(max_messages: int = 20):
    """Pull + ack messages from the edge's ack subscription (responder acks,
    delivery receipts relayed by the Cloud Run service)."""
    base = (f"https://pubsub.googleapis.com/v1/projects/{S.GCP_PROJECT}"
            f"/subscriptions/{S.PUBSUB_ACK_SUBSCRIPTION}")
    res = request("POST", base + ":pull", headers=_auth_headers(),
                  json_body={"maxMessages": max_messages}, timeout=8)
    got = (res or {}).get("receivedMessages") or []
    out, ack_ids = [], []
    for m in got:
        ack_ids.append(m.get("ackId"))
        msg = m.get("message") or {}
        try:
            body = json.loads(base64.b64decode(msg.get("data") or b"").decode() or "{}")
        except Exception:
            body = {}
        body.setdefault("_attributes", msg.get("attributes") or {})
        out.append(body)
    if ack_ids:
        request("POST", base + ":acknowledge", headers=_auth_headers(),
                json_body={"ackIds": ack_ids}, timeout=8)
    return out


# ------------------------------------------------------------------- FCM
def fcm_send(title: str, body: str, data: Dict[str, str], link: str = "") -> str:
    url = f"https://fcm.googleapis.com/v1/projects/{S.GCP_PROJECT}/messages:send"
    msg = {
        "topic": S.FCM_TOPIC,
        "notification": {"title": title[:120], "body": body[:900]},
        "data": {k: str(v) for k, v in data.items()},
        "android": {"priority": "HIGH"},
        "webpush": {"headers": {"Urgency": "high", "TTL": "600"}},
    }
    if link.startswith("https://"):
        msg["webpush"]["fcm_options"] = {"link": link}
    res = request("POST", url, headers=_auth_headers(), json_body={"message": msg})
    return (res or {}).get("name", "")


# --------------------------------------------------------- Cloud Storage
def gcs_upload_signed(path: str, blob: bytes, content_type: str = "image/jpeg",
                      ttl_s: int = 900) -> str:
    """Upload a private object and return a short-lived V4 signed GET URL.

    The bucket stays private: whoever holds the URL can read this one image
    until it expires, which is exactly what Twilio's media fetch needs."""
    url = (f"https://storage.googleapis.com/upload/storage/v1/b/"
           f"{urllib.parse.quote(S.GCS_BUCKET, safe='')}/o?uploadType=media&name="
           f"{urllib.parse.quote(path, safe='')}")
    request("POST", url, body=blob,
            headers={**_auth_headers(), "Content-Type": content_type}, timeout=20)
    return _sign_v4(S.GCS_BUCKET, path, int(ttl_s))


def _sign_v4(bucket: str, obj: str, expires: int) -> str:
    creds = _credentials()
    if not hasattr(creds, "sign_bytes") or not getattr(creds, "service_account_email", ""):
        raise PermanentError("signed URLs need a service-account key "
                             "(GOOGLE_APPLICATION_CREDENTIALS)")
    now = datetime.now(timezone.utc)
    stamp, day = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    scope = f"{day}/auto/storage/goog4_request"
    host = "storage.googleapis.com"
    uri = f"/{bucket}/{urllib.parse.quote(obj, safe='/~')}"
    params = {
        "X-Goog-Algorithm": "GOOG4-RSA-SHA256",
        "X-Goog-Credential": f"{creds.service_account_email}/{scope}",
        "X-Goog-Date": stamp,
        "X-Goog-Expires": str(min(expires, 604800)),
        "X-Goog-SignedHeaders": "host",
    }
    query = "&".join(f"{urllib.parse.quote(k, safe='')}={urllib.parse.quote(v, safe='')}"
                     for k, v in sorted(params.items()))
    canonical = "\n".join(["GET", uri, query, f"host:{host}\n", "host",
                           "UNSIGNED-PAYLOAD"])
    to_sign = "\n".join(["GOOG4-RSA-SHA256", stamp, scope,
                         hashlib.sha256(canonical.encode()).hexdigest()])
    sig = binascii.hexlify(creds.sign_bytes(to_sign.encode())).decode()
    return f"https://{host}{uri}?{query}&X-Goog-Signature={sig}"


# ----------------------------------------------------------------- Gemini
_GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent"

_VERIFY_PROMPT = (
    "You are a fire-safety verification assistant for a building alarm system. "
    "An on-site detector flagged '{hazard}' in room '{room}'. Look at the camera "
    "image and judge whether it shows real fire or smoke. Common false alarms: "
    "steam, fog, dust, sunlight glare, red/orange objects, screens showing fire, "
    "candles or a stove in normal use. Answer only with the JSON schema. "
    "When unsure, say 'uncertain' — never guess 'no_fire'.")

_VERIFY_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "verdict": {"type": "STRING",
                    "enum": ["fire", "smoke", "no_fire", "uncertain"]},
        "confidence": {"type": "NUMBER"},
        "reason": {"type": "STRING"},
    },
    "required": ["verdict", "confidence", "reason"],
}


def gemini_generate(parts, schema: Optional[Dict] = None, timeout: float = 12,
                    temperature: float = 0.2) -> str:
    cfg = {"temperature": temperature}
    if schema:
        cfg.update({"responseMimeType": "application/json",
                    "responseSchema": schema})
    # a model can be overloaded (503) or retired (404) on the day of a demo:
    # fall through to the rolling aliases rather than losing the check
    models = list(dict.fromkeys([S.GEMINI_MODEL, "gemini-flash-latest",
                                 "gemini-flash-lite-latest"]))
    err: Exception = PermanentError("no Gemini model tried")
    for model in models:
        try:
            res = request("POST", _GEMINI_URL.format(m=model),
                          headers={"x-goog-api-key": S.GEMINI_API_KEY},
                          json_body={"contents": [{"role": "user", "parts": parts}],
                                     "generationConfig": cfg},
                          timeout=timeout)
        except TransientError as e:
            err = e
            continue
        except PermanentError as e:
            if "HTTP 404" not in str(e):
                raise
            err = e
            continue
        try:
            return res["candidates"][0]["content"]["parts"][0]["text"]
        except Exception:
            raise PermanentError(f"unexpected Gemini response: {str(res)[:200]}") from None
    raise err


def gemini_verify(image_jpeg: bytes, hazard: str, room: str) -> Dict:
    """Advisory second opinion on a detection. Never used to suppress an
    alarm by itself — it is shown to the operator inside the approval window."""
    t0 = time.time()
    text = gemini_generate(
        [{"text": _VERIFY_PROMPT.format(hazard=hazard, room=room)},
         {"inline_data": {"mime_type": "image/jpeg",
                          "data": base64.b64encode(image_jpeg).decode()}}],
        schema=_VERIFY_SCHEMA, timeout=25, temperature=0)
    out = json.loads(text)
    out["confidence"] = max(0.0, min(1.0, float(out.get("confidence", 0))))
    out["latency_ms"] = int((time.time() - t0) * 1000)
    return out
