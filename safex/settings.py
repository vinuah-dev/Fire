"""
Central configuration for the SAFEX AI platform.

Everything tunable lives here so operators can adapt the platform to a real
plant without touching engine code. Values are deliberately conservative and
mirror thresholds used in real process-safety practice.
"""
from __future__ import annotations
import os
from pathlib import Path


def _load_dotenv(path: Path) -> None:
    """Read KEY=VALUE lines from .env into os.environ (real env wins).

    Deliberately tiny so secrets work without adding a dependency."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key, val = key.strip(), val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        elif " #" in val:
            val = val.split(" #", 1)[0].rstrip()
        os.environ.setdefault(key, val)


_load_dotenv(Path(__file__).resolve().parents[1] / ".env")


def _env_bool(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    if v is None or v.strip() == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


# ---------------------------------------------------------------------------
# Branding
# ---------------------------------------------------------------------------
PRODUCT_NAME = "SAFEX AI"
PRODUCT_TAGLINE = "Industrial Safety Intelligence Platform"
ORG_NAME = os.environ.get("SAFEX_ORG", "Meridian Heavy Industries — Plant 4")

# ---------------------------------------------------------------------------
# Real-time loop
#
# The control loop runs far faster than once a second so a flame that appears
# on a camera is reflected in the hazard field, the alerts and the evacuation
# routing within a couple of hundred milliseconds. Sensor *physics* is
# integrated with real elapsed time (dt), so the loop rate can change without
# altering how an incident behaves.
# ---------------------------------------------------------------------------
LOOP_SECONDS = 0.2          # engine control loop  (5 Hz)
STREAM_SECONDS = 0.25       # websocket snapshot push (4 Hz)
ANALYTICS_SECONDS = 1.0     # trend history / forecast cadence (1 Hz)
TICK_SECONDS = LOOP_SECONDS  # legacy alias (used as the client's expectation)
TELEMETRY_HISTORY = 120     # points of history kept per sensor
INCIDENT_HISTORY = 200      # max incidents retained in memory

# ---------------------------------------------------------------------------
# Camera / computer-vision responsiveness
# ---------------------------------------------------------------------------
CAMERA_CAPTURE_FPS = 25       # frame grabbing target (video smoothness)
DETECT_MIN_INTERVAL = 0.05    # floor on time between YOLO passes per camera
PEOPLE_EVERY_N = 2            # run the person model every Nth detection pass
FIRE_CONF_TRIGGER = 0.25      # confidence at which a flame is called
FIRE_HOLD_SECONDS = 2.0       # keep a detection latched this long after it drops
YOLO_IMGSZ_FIRE = 416         # smaller = faster; 416 keeps flame recall high
YOLO_IMGSZ_PEOPLE = 320
# Slightly below the usual 0.3: in a ward, missing a patient matters more than
# briefly over-counting one, and occupancy only amplifies the hazard score —
# it never raises an alarm on its own.
PERSON_CONF = 0.25

# --- smoke is deliberately harder to trigger than fire -----------------------
# Smoke is the ambiguous one: grey, soft-edged and slow, which describes a wall,
# a jumper, a face in dim light and plain sensor noise just as well as it
# describes smoke. So a smoke alarm needs a confident model detection, has to
# survive the sanity checks below, and has to persist — while a flame is still
# called on the very first frame it appears in.
# best.pt scores real smoke low: median 0.23 on its own smoke test images,
# so 0.55 caught 4 of 40. 0.30 + 2-frame persistence + the vetoes below.
SMOKE_CONF_TRIGGER = float(os.environ.get("SAFEX_SMOKE_CONF", "0.30"))
SMOKE_PERSIST_HITS = int(os.environ.get("SAFEX_SMOKE_PERSIST_HITS", "2"))
SMOKE_PERSIST_WINDOW = 2.5    # seconds
SKIN_MAX_IN_BOX = 0.12        # >12% skin-tone pixels ⇒ it's a person, not smoke
PERSON_OVERLAP_VETO = 0.55    # box mostly inside a person ⇒ it's the person

# --- fog / steam discrimination ---------------------------------------------
# best.pt calls anything grey and soft-edged "smoke", which is also a fair
# description of kitchen steam, an autoclave venting, a shower door opening and
# condensation on the dome. A second model (safex/vision/fogsmoke) scores the
# region on the optics that actually differ — smoke absorbs and is warm-tinted
# and unevenly thick, water scatters and is bright and uniform.
#
# It is wired asymmetrically on purpose. On the held-out split it recalls 95.4%
# of real smoke, so roughly one smoke region in twenty is called water — which
# is a fine error to make when you are only *slowing* an alarm and an unforgiven
# one if you cancel it. So a confident "this is water" drops the box, a merely
# doubtful one only removes the early-confirmation shortcut, and if flame is
# visible anywhere in the frame the check is skipped entirely.
FOG_VETO_BELOW = 0.20         # p(smoke) under this ⇒ discard: it is water
FOG_STRICT_BELOW = 0.50       # under this ⇒ keep, but make it persist the full count

# --- steam: the one the still image cannot settle ----------------------------
# Measured per class on the held-out split, the model above throws out 89% of
# fog and 91% of lens haze but only 64% of steam. That gap is structural: every
# spatial cue that convicts fog (no source, no boundary, contrast falling with
# depth) is silent on steam, because steam is a local buoyant plume exactly like
# smoke. What separates them is what happens next — steam re-evaporates as soon
# as it meets cooler air, so a puff peaks and is gone, while a fire keeps
# feeding its plume.
#
# So a second, temporal check (safex/vision/fogsmoke/temporal.py) watches the
# hazy area over a few seconds. It is consulted ONLY for regions the still model
# was already unsure about, so confident smoke is never delayed by it, and it
# reports "unknown" until it has watched long enough to have a real opinion.
#
# These are physical estimates, not fitted values — there is no labelled
# hospital steam footage to fit them to — and they are set conservatively, so a
# plume has to have clearly collapsed before it is called steam.
STEAM_WINDOW_SECONDS = 8.0    # how far back the area history is kept
STEAM_OBSERVE_SECONDS = 2.5   # no opinion at all until this much has been seen
STEAM_DECAY_RATIO = 0.45      # fallen under this share of its peak ⇒ collapsing
STEAM_DECAY_AFTER = 1.2       # ...and the peak must be at least this old

# --- egress / compliance monitoring ------------------------------------------
# A blocked corridor is a static condition, so it is checked on a slow duty
# cycle while the building is calm — the expensive part (YOLO) runs anyway for
# flame detection, and re-deciding the same answer 20 times a second buys
# nothing. The instant fire or smoke is involved it switches to every pass,
# because the question stops being "is this a violation" and becomes "can
# people still get out of here".
EGRESS_IDLE_INTERVAL = 4.0     # seconds between corridor checks when calm
EGRESS_ALERT_INTERVAL = 0.4    # ...and when something is burning

# ---------------------------------------------------------------------------
# Hazard scoring — fusion weights (must sum to ~1.0)
# ---------------------------------------------------------------------------
HAZARD_WEIGHTS = {
    "gas": 0.26,          # combustible / toxic gas concentration
    "temperature": 0.20,  # thermal excursion
    "smoke": 0.18,        # smoke density (sensor + CV)
    "fire": 0.16,         # confirmed flame (CV / flame detector)
    "vibration": 0.10,    # mechanical / structural anomaly
    "occupancy": 0.10,    # people at risk amplifier
}

# Hazard bands (score 0-100)
HAZARD_BANDS = [
    (0, 30, "NORMAL", "#3ddc97"),
    (30, 55, "ELEVATED", "#ffd166"),
    (55, 75, "HIGH", "#ff8c42"),
    (75, 101, "CRITICAL", "#ff5470"),
]

# ---------------------------------------------------------------------------
# Sensor safe-operating envelopes  (baseline, warning, critical)
# ---------------------------------------------------------------------------
SENSOR_ENVELOPE = {
    "temperature": {"unit": "°C", "nominal": 32, "warn": 60, "crit": 85, "max": 140},
    "gas":         {"unit": "ppm", "nominal": 40, "warn": 200, "crit": 400, "max": 900},
    "smoke":       {"unit": "%obs", "nominal": 3, "warn": 25, "crit": 45, "max": 100},
    "vibration":   {"unit": "mm/s", "nominal": 2.0, "warn": 7.0, "crit": 11.0, "max": 20},
    "noise":       {"unit": "dB", "nominal": 74, "warn": 92, "crit": 105, "max": 130},
}

# ---------------------------------------------------------------------------
# AI Safety Copilot — optional LLM backend (falls back to grounded local engine)
# ---------------------------------------------------------------------------
# Set SAFEX_LLM=groq and GROQ_API_KEY (or SAFEX_LLM=gemini and GEMINI_API_KEY)
# to enable LLM-authored narratives.
# With no key set, the Copilot runs a fully offline, state-grounded engine.
LLM_PROVIDER = os.environ.get("SAFEX_LLM", "local").lower()
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")
GROQ_MODEL = os.environ.get("SAFEX_LLM_MODEL", "llama-3.3-70b-versatile")

# ---------------------------------------------------------------------------
# Emergency dispatch (admin approval -> WhatsApp)
#
# A fire/smoke incident asks the operator to approve or dismiss it. Approval,
# or silence for APPROVAL_TIMEOUT_S, dispatches the report over WhatsApp.
# All credentials come from the environment / .env — see .env.example.
# ---------------------------------------------------------------------------
APPROVAL_TIMEOUT_S = float(os.environ.get("SAFEX_APPROVAL_TIMEOUT_S", "10"))
FALSE_ALARM_COOLDOWN_S = float(os.environ.get("SAFEX_FALSE_ALARM_COOLDOWN_S", "60"))
DISPATCH_HAZARDS = ("fire", "smoke")

# twilio | meta | console (console = dry run: logs only, nothing leaves the box)
WHATSAPP_PROVIDER = os.environ.get("WHATSAPP_PROVIDER", "console").strip().lower()
WHATSAPP_TO = os.environ.get("WHATSAPP_TO", "").strip()        # +91XXXXXXXXXX, comma-separated ok
WHATSAPP_TO_NAME = os.environ.get("WHATSAPP_TO_NAME", "").strip()  # greeting, e.g. Shantanu
# provider=desktop drives the logged-in WhatsApp Desktop app on this laptop.
#   link   — opens whatsapp://send?phone=<number> (reliable, default)
#   search — opens WhatsApp, Ctrl+F, types WHATSAPP_SEARCH_TERM, opens the first hit
WHATSAPP_DESKTOP_MODE = os.environ.get("WHATSAPP_DESKTOP_MODE", "link").strip().lower()
WHATSAPP_SEARCH_TERM = os.environ.get("WHATSAPP_SEARCH_TERM", "").strip()
WHATSAPP_DESKTOP_WAIT_S = float(os.environ.get("WHATSAPP_DESKTOP_WAIT_S", "3"))
# image paste has crashed WhatsApp Desktop's WebView: off unless asked for
WHATSAPP_DESKTOP_IMAGE = _env_bool("WHATSAPP_DESKTOP_IMAGE", False)
WHATSAPP_SEND_DRILLS = _env_bool("WHATSAPP_SEND_DRILLS", False)
TWILIO_ACCOUNT_SID = os.environ.get("TWILIO_ACCOUNT_SID", "").strip()
TWILIO_AUTH_TOKEN = os.environ.get("TWILIO_AUTH_TOKEN", "").strip()
TWILIO_WHATSAPP_FROM = os.environ.get("TWILIO_WHATSAPP_FROM", "").strip()  # +14155238886 (sandbox)
META_WA_TOKEN = os.environ.get("META_WA_TOKEN", "").strip()
META_WA_PHONE_NUMBER_ID = os.environ.get("META_WA_PHONE_NUMBER_ID", "").strip()
META_GRAPH_VERSION = os.environ.get("META_GRAPH_VERSION", "v21.0").strip()
META_WEBHOOK_VERIFY_TOKEN = os.environ.get("META_WEBHOOK_VERIFY_TOKEN", "").strip()
# Public https origin that reaches this server (tunnel / Cloud Run). Needed only
# for Twilio image delivery and Twilio status callbacks; never assume localhost.
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/")
MEDIA_URL_TTL_S = float(os.environ.get("SAFEX_MEDIA_URL_TTL_S", "900"))
DISPATCH_MAX_ATTEMPTS = int(os.environ.get("SAFEX_DISPATCH_MAX_ATTEMPTS", "40"))
DISPATCH_BACKOFF_MAX_S = float(os.environ.get("SAFEX_DISPATCH_BACKOFF_MAX_S", "30"))
# where the site is in the world, for the responder's Google Maps link
SITE_ADDRESS = os.environ.get("SAFEX_SITE_ADDRESS", "").strip()
SITE_LAT = os.environ.get("SAFEX_SITE_LAT", "").strip()
SITE_LNG = os.environ.get("SAFEX_SITE_LNG", "").strip()

# ---------------------------------------------------------------------------
# Google Cloud. Each service switches itself on only when its config is set,
# and every call goes through the offline outbox, so a dead uplink never
# blocks detection or the local alarm.
# ---------------------------------------------------------------------------
GCP_PROJECT = os.environ.get("GCP_PROJECT", "").strip()
# service-account JSON used for Pub/Sub, FCM and Cloud Storage
GOOGLE_APPLICATION_CREDENTIALS = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
PUBSUB_TOPIC = os.environ.get("SAFEX_PUBSUB_TOPIC", "").strip()          # e.g. safex-incidents
PUBSUB_ACK_SUBSCRIPTION = os.environ.get("SAFEX_PUBSUB_ACK_SUB", "").strip()  # e.g. safex-acks-edge
FCM_TOPIC = os.environ.get("SAFEX_FCM_TOPIC", "").strip()                # e.g. safex-responders
GCS_BUCKET = os.environ.get("SAFEX_GCS_BUCKET", "").strip()              # snapshot hosting
RESPONDER_APP_URL = os.environ.get("SAFEX_RESPONDER_URL", "").strip().rstrip("/")  # Cloud Run URL
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-flash-latest").strip()
SITE_ID = os.environ.get("SAFEX_SITE_ID", "site-1").strip()

# ---------------------------------------------------------------------------
# Server
# ---------------------------------------------------------------------------
HOST = os.environ.get("SAFEX_HOST", "127.0.0.1")
PORT = int(os.environ.get("SAFEX_PORT", "8000"))


def hazard_band(score: float):
    """Return (label, color) for a 0-100 hazard score."""
    for lo, hi, label, color in HAZARD_BANDS:
        if lo <= score < hi:
            return label, color
    return "CRITICAL", "#ff5470"
