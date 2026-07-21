<div align="center">

# ⬢ SAFEX AI
### Industrial Safety Intelligence Platform

**Real-time hazard intelligence for manufacturing plants — fusing computer vision and an IoT sensor mesh into live risk scoring, predictive analysis, automated incident management, intelligent evacuation routing and an AI Safety Copilot.**

*ET AI Hackathon 2026 · Problem Statement 1 · Industrial Safety Intelligence*

</div>

---

## What it is

Industrial plants generate a flood of safety signals — flame detectors, gas
sensors, thermal readings, camera feeds, headcounts — but they sit in silos.
When something goes wrong, operators are left correlating alarms by hand while
the clock runs.

**SAFEX AI is the intelligence layer that sits on top of all of it.** It fuses
every signal into a single, explainable **Hazard Score** per zone, predicts
where risk is *heading*, opens and documents incidents automatically, routes
every worker to the safest exit, and lets an operator simply *ask* the AI
Safety Copilot what's happening and what to do next.

It is built to look and behave like software that could be deployed in a real
plant control room today — while running entirely on a laptop with **one
command and zero hardware**.

---

## Run it (60 seconds, no hardware)

```bash
pip install -r requirements.txt
python run.py
```

The command centre opens at **http://127.0.0.1:8000**. That's it — the plant
digital twin, sensor mesh and AI are all running locally in
**sensor-simulation mode**. No camera, GPU, database, cloud account or API key
required.

> **Live camera mode (optional).** To drive the platform from a real webcam /
> IP camera using the bundled YOLOv8 fire & people models:
> ```bash
> pip install ultralytics opencv-python numpy pyttsx3
> python run.py --camera
> ```

---

## The 90-second demo

1. The dashboard boots into a calm **green plant** — every zone nominal.
2. In the **Scenario Console** (right), pick `Solvent Storage`, hit **🔥 Fire**.
3. Watch the platform react, live:
   - the zone heats up on the **floor hazard map** and starts to pulse red;
   - the **Plant Hazard Index** climbs and the band shifts to HIGH → CRITICAL;
   - an **incident opens** with a timestamped timeline;
   - **evacuation routes** animate from occupied zones, *bending around* the fire;
   - a **smart alert** fires and is **spoken aloud**;
   - the **predictive watchlist** flags neighbouring zones before they escalate.
4. Ask the **AI Safety Copilot**: *"What should I do now?"* — it answers from
   live plant state, in priority order.
5. Click **Deploy response** on the incident → suppression begins, the score
   falls, the incident **auto-resolves**, and **MTTR** updates.
6. Click **Report** → a filing-ready **incident report** is generated instantly.

A full script is in [`DEMO_SCRIPT.md`](DEMO_SCRIPT.md).

---

## What's inside

| Capability | What it does |
|---|---|
| **Risk Intelligence Engine** | Fuses gas, temperature, smoke, vibration, flame (CV) and occupancy into an explainable 0–100 Hazard Score per zone, with a per-factor breakdown. Consequence-aware: crowded and critical-asset zones weigh heavier. |
| **Live Plant Floor Map** | A control-room heat-map of 16 zones + 4 muster points, coloured by hazard band, with live occupancy and animated evacuation routes. |
| **Predictive Risk Analysis** | Projects each zone's score forward from its recent trajectory and raises a watchlist *before* thresholds are crossed. |
| **Intelligent Evacuation Router** | Hazard-aware A\* over the plant zone graph — routes bend around fire/gas and re-plan every tick; flags blocked egress. |
| **Automated Incident Management** | Detects → escalates → tracks response → resolves, with a full audit timeline and one-click **incident report** generation. |
| **Smart Alerts + Voice** | De-duplicated, prioritised alerts with cooldowns; critical alerts are spoken via the browser (no OS TTS needed). |
| **AI Safety Copilot** | A conversational safety officer grounded in live plant state — always answers offline; optionally upgrades to LLaMA-3.3 via Groq. |
| **Safety Analytics** | Executive KPIs: Safety Index, active incidents, people at risk, workers protected, MTTR, monitoring uptime. |
| **Mock IoT Sensor Mesh** | Physically plausible sensor signals with an event engine — makes the whole platform demoable with zero hardware. |
| **Computer Vision (optional)** | The project's original YOLOv8 fire/smoke + people detection, bridged in as a live sensor source. |

---

## Architecture

```
                 ┌─────────────────────────────────────────────┐
   Cameras  ┐    │              PLANT ENGINE (1 Hz)             │
  (YOLOv8)  ├──▶ │  sensors → hazard → incidents → alerts →     │
 IoT mesh   ┘    │           evacuation → analytics            │
                 └───────────────┬──────────────┬──────────────┘
                                 │ snapshot()   │ commands
                        WebSocket│ (1 Hz)       │ (REST)
                                 ▼              ▼
                 ┌─────────────────────────────────────────────┐
                 │        FastAPI command-centre server         │
                 └───────────────────────┬─────────────────────┘
                                         ▼
                 ┌─────────────────────────────────────────────┐
                 │   Control-room dashboard (SPA, no build)     │
                 │  floor map · KPIs · trend · copilot · alerts │
                 └─────────────────────────────────────────────┘
```

The engine holds all state in memory behind a lock; the browser is a thin,
real-time view. No database, no auth, no external services. See
[`ARCHITECTURE.md`](ARCHITECTURE.md) for module-by-module detail.

---

## Project layout

```
safex_ai2/
├── run.py                 ← single entry point
├── requirements.txt
├── config.py              ← camera/grid config (used by CV mode)
├── best.pt · yolov8n.pt   ← bundled YOLOv8 models
│
├── safex/                 ← the platform
│   ├── settings.py            tunable thresholds, weights, branding
│   ├── sensors/               plant digital twin + mock IoT mesh
│   ├── core/                  hazard engine, incidents, alerts,
│   │                          evacuation, copilot, orchestrator
│   ├── analytics/             KPIs + predictive risk
│   ├── vision/                optional CV bridge (reuses original YOLO)
│   └── server/                FastAPI app + WebSocket + report renderer
│
├── web/                   ← control-room dashboard (SPA)
│   ├── index.html
│   ├── css/style.css
│   └── js/  app · floor · panels · copilot · controls
│
├── legacy/                ← original project, preserved & runnable
└── simulation/            ← original pygame evacuation simulations
```

---

## Design decisions (why it's built this way)

- **Runs with zero hardware.** The mock IoT mesh means a demo never depends on
  starting a fire in front of a webcam. The *same* engine accepts real camera
  input when it's available — CV is just another sensor.
- **Explainable, not a black box.** The Hazard Score is auditable maths a plant
  HSE team can tune, and every score ships with its drivers. The Copilot is
  grounded in that state and cannot hallucinate plant numbers.
- **No build step, no cloud.** The dashboard is dependency-light vanilla JS so
  it can't fail to compile mid-demo; the backend is a single FastAPI process.
- **The original CV work is preserved,** not discarded — it lives in `legacy/`
  and is wired back in through `safex/vision/`.

---

## Configuration (optional)

| Env var | Default | Purpose |
|---|---|---|
| `SAFEX_PORT` | `8000` | server port |
| `SAFEX_ORG` | *(demo plant name)* | plant name shown in the header/reports |
| `SAFEX_LLM` | `local` | set to `groq` to enable LLM narratives |
| `GROQ_API_KEY` | — | required only if `SAFEX_LLM=groq` |

Hazard weights, sensor envelopes and hazard bands are all tunable in
`safex/settings.py`.

---

<div align="center">
Built for the ET AI Hackathon 2026. &nbsp;·&nbsp; Local. Real-time. Explainable.
</div>

---

## Live Camera Intelligence 📹

SAFEX AI ships with a fully integrated multi-camera computer-vision layer. The
original YOLOv8 fire / smoke / person pipeline is preserved and wired directly
into the platform — no separate OpenCV window, everything lives in the browser.

**Two modes, one toggle** (top bar):

| Mode | What drives the plant | Cameras |
|------|----------------------|---------|
| **⎔ Simulation** *(default)* | IoT sensor mesh + scenario injections | Feeds still render, **mirroring** each zone's live state so you literally see the fire on the assigned camera |
| **◉ Live Camera** | **Real camera detections** — fire / smoke / person counts drive `cv_flame`, `cv_smoke`, `cv_people` for the assigned zone | Authoritative source; hazard, heatmap, incidents, evacuation and Copilot all react to the cameras |

Switching modes never removes anything — simulation stays fully intact.

**What the camera layer does**

- **Live feeds** on the dashboard + a dedicated **Camera Monitor** page (grid of
  every camera with fire / people / smoke / FPS and a LIVE / DEMO badge).
- **Camera → zone mapping.** Each camera belongs to exactly one zone; its
  detections only ever affect that zone, and the engine propagates the rest
  (neighbour smoke bleed, incidents, evacuation).
- **Person tracking.** Per-camera centroid tracking for stable counts, plus
  cross-camera movement inference — if a worker leaves one zone and an adjacent
  zone's camera gains one, that movement is logged; occupancy is maintained per
  zone (workers in-zone / evacuated / at risk).
- **Everything a sim event does, a detection does too:** hazard score, heatmap,
  alerts, incident timeline, evacuation routing and the AI Copilot.

**Default fleet** (re-map or add your own at runtime):

```
CAM-01 → Reactor Hall A     (Z1)
CAM-02 → Chemical Warehouse (Z7)
CAM-03 → Boiler Room        (Z9)
```

### Pointing it at real cameras

Out of the box, feeds run in **synthetic mode** (server-rendered surveillance
frames with real detection overlays) so the whole system is demoable on any
laptop with zero hardware. To use **real cameras + real YOLO detection**:

1. `pip install ultralytics pyttsx3` (models `best.pt` + `yolov8n.pt` already ship
   at the repo root).
2. Connect a camera and re-map a stream — either edit `config.py`
   (`CAMERA_SOURCES`) or hit the config endpoint at runtime:

   ```bash
   # USB webcam index 0 → Chemical Warehouse
   curl -X POST localhost:8000/api/cameras/config \
        -H 'Content-Type: application/json' \
        -d '{"camera_id":"CAM-02","source":"0","zone_id":"Z7"}'

   # IP / RTSP camera
   -d '{"camera_id":"CAM-02","source":"rtsp://user:pass@10.0.0.5/stream1","zone_id":"Z7"}'

   # Video file for a repeatable demo
   -d '{"camera_id":"CAM-02","source":"demo/warehouse_fire.mp4","zone_id":"Z7"}'
   ```

SAFEX auto-detects the source type (USB / IP / RTSP / file), and the **exact same
pipeline** then runs real detection — no code changes.

### Using real cameras & phone cameras — step by step

Everything below happens **in the browser** (no curl needed).

**1. Start in live-camera mode**
```bash
pip install ultralytics          # enables real YOLO (best.pt + yolov8n.pt ship here)
python run.py --camera           # attaches config.py CAMERA_SOURCES to the plant cameras
```
Then flip the top-bar toggle to **◉ LIVE CAM**. Now camera detections drive the plant.

**2. Attach your cameras to rooms** — open **◱ Cameras**, and on any tile click **⚙**:
- **Camera source:**
  - `0`, `1`, `2` … → a **USB / laptop webcam** (index).
  - `http://192.168.x.x:8080/video` → an **Android phone** running the **IP Webcam** app (start server, use the `/video` URL). Great for wireless multi-camera.
  - **DroidCam** → appears as a USB webcam, so just use its index (`1`, `2` …).
  - `rtsp://user:pass@10.0.0.5/stream1` → an **IP / CCTV camera**.
  - `demo/warehouse.mp4` → a **video file** for a repeatable demo.
- **Assigned room:** pick any zone (Reactor Hall, Chemical Warehouse, Canteen, …).
- Click **Apply**. Need more rooms? Use the **＋ Add camera / room** tile.

Each tile shows a badge: **LIVE** (real camera open), **DEMO** (synthetic feed), or
**OFFLINE** (a real source was set but couldn't open — check the index/URL).

**3. It behaves exactly like your original project.** The feed runs your original
detection: `best.pt` for **fire**, the classical OpenCV method for **smoke**, and
`yolov8n.pt` (with the same size/area/aspect/centre filters) for **people count**.

**4. Real detection → real response.** Point the Chemical-Warehouse camera at a
flame (e.g. a lighter). The moment YOLO detects fire:
- that camera's tile flips to **Fire: YES** with a red box + confidence,
- **Chemical Warehouse turns red** on the heatmap, smoke bleeds to neighbours,
- an **incident opens**, **evacuation routes animate**, **occupancy** (from the
  people detector) updates, a **spoken alert** fires, and the **Copilot** can
  explain it — identical to a simulated event, but driven by your camera.

> **Multi-camera movement:** if a person leaves one room's camera and an adjacent
> room's camera gains one, SAFEX infers the movement between those zones and keeps
> per-zone occupancy (workers in-zone / evacuated / at risk) in sync.

Switch back to **⎔ SIM** any time — simulation mode is fully preserved.
#   F i r e  
 #   F i r e  
 