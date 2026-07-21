"""
Central configuration for the SAFEX AI platform.

Everything tunable lives here so operators can adapt the platform to a real
plant without touching engine code. Values are deliberately conservative and
mirror thresholds used in real process-safety practice.
"""
from __future__ import annotations
import os

# ---------------------------------------------------------------------------
# Branding
# ---------------------------------------------------------------------------
PRODUCT_NAME = "SAFEX AI"
PRODUCT_TAGLINE = "Industrial Safety Intelligence Platform"
ORG_NAME = os.environ.get("SAFEX_ORG", "Meridian Heavy Industries — Plant 4")

# ---------------------------------------------------------------------------
# Simulation loop
# ---------------------------------------------------------------------------
TICK_SECONDS = 1.0          # cadence of the plant intelligence loop
TELEMETRY_HISTORY = 120     # points of history kept per sensor (~2 min @1Hz)
INCIDENT_HISTORY = 200      # max incidents retained in memory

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
# Set SAFEX_LLM=groq and GROQ_API_KEY to enable LLM-authored narratives.
# With no key set, the Copilot runs a fully offline, state-grounded engine.
LLM_PROVIDER = os.environ.get("SAFEX_LLM", "local").lower()
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")
GROQ_MODEL = os.environ.get("SAFEX_LLM_MODEL", "llama-3.3-70b-versatile")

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
