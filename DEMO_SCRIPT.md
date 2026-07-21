# 🎬 SAFEX AI — Demo Script

A tight, high-impact walkthrough for judges. **Total time: ~3 minutes.**
Every step is a single click — no typing except the Copilot question.

> **Before you start:** `python run.py` → the dashboard opens at
> http://127.0.0.1:8000. Give it ~2 seconds to boot into the green state.
> Make sure your volume is on (voice alerts land well with judges).

---

## Act 1 — "This is a plant running normally" (20s)

- Point at the **floor map**: 16 operational zones + 4 muster points, all green.
- Point at the **Plant Hazard Index** (top centre): low, band **NORMAL**.
- Point at the **KPI strip**: Safety Index ~90, 0 incidents, 0 people at risk.
- One line: *"This is a live digital twin of a plant. Every zone is being scored
  in real time from an IoT sensor mesh — and optionally live cameras."*

## Act 2 — "Something goes wrong" (45s)

- In the **Scenario Console** (top right), the zone is pre-set to **Canteen**
  (20 workers on shift, fire-prone). Click **🔥 Fire**.
- Narrate what happens *without touching anything*:
  - The zone **heats up and starts pulsing red** on the map.
  - The **Plant Hazard Index climbs**; the band steps up to **HIGH / CRITICAL**.
  - An **incident opens** in the Incident Log with a live timeline.
  - **Evacuation routes animate** out of occupied zones — note they **bend around
    the fire** toward safe exits.
  - A **Smart Alert** appears *and is spoken aloud*.
  - The **Predictive Watchlist** flags neighbouring zones **before** they cross
    the alarm line — *"it's telling us where this is going, not just where it is."*

## Act 3 — "The AI tells us what to do" (30s)

- Click a suggestion chip or type into the **AI Safety Copilot**:
  > *"What should I do now?"*
- It responds in **priority order**, grounded in the live state (evacuate the
  right zone, pre-position response, inspect the predicted-to-escalate zone).
- Optional: ask *"Which zone is most dangerous?"* and *"Show the evacuation plan."*
- One line: *"This is grounded in real plant state — it can't make up numbers."*

## Act 4 — "We respond, and it documents itself" (35s)

- In the Incident Log, click **Deploy response**.
  - Suppression begins, the zone's score **falls**, routes clear, and the
    incident **auto-resolves**.
  - **MTTR** (Avg Response) updates in the KPI strip.
- Click **Report** on the incident → a **filing-ready incident report** opens in
  a new tab: root cause, full timeline, corrective actions.
- One line: *"The paper trail a plant is legally required to keep — generated in
  seconds, not hours."*

## Act 5 — Close (10s)

- Click **Reset plant** → back to green.
- One line: *"Runs on a laptop, no cloud, no hardware — but the same engine takes
  live camera and sensor feeds in production. Local, real-time, explainable."*

---

## Backup / extra beats (if judges want more)

- **Multi-hazard:** trigger **Gas leak** in *Chemical Warehouse* and **Overheat**
  in *Boiler Room* at once → watch the plant index integrate multiple incidents
  and the Copilot prioritise between them.
- **Blocked egress:** trigger **Fire** in a corridor zone (*Central Corridor*)
  to force a route to re-plan / flag a blocked exit.
- **Click any zone** → the detail drawer shows live sensor bars, the score
  composition breakdown, hazard drivers and that zone's evacuation route.
- **Predictive lead time:** trigger an event and immediately read the watchlist —
  it shows the ETA (in seconds) to the alarm threshold.

## If asked "is the AI real?"

- The **Copilot** is a grounded reasoning engine over live plant state (works
  fully offline). It optionally upgrades to **LLaMA-3.3 via Groq** with an API
  key — the grounded engine stays as the safety net so it never fails live.
- The **computer vision** is real YOLOv8 (bundled `best.pt` fire model +
  `yolov8n.pt` people model); run `python run.py --camera` with a webcam to show
  it driving the same dashboard.

## Talking points (judging criteria)

- **Innovation:** sensor + vision fusion into one explainable score; predictive
  watchlist; grounded safety copilot.
- **Technical excellence:** hazard-aware A\* routing, real-time WebSocket engine,
  clean modular package, preserved + integrated original CV.
- **Business impact:** faster response (MTTR), auto-generated compliance reports,
  fewer missed hazards via prediction.
- **UX:** one-command run, control-room dashboard, voice alerts, zero training
  needed to read it.
- **Scalability:** zones/sensors/weights are all config; the engine is stateless
  per-tick and horizontally shardable by plant area.
- **Demo quality:** works with zero hardware, every beat is one click.

---

## Act 4 — "Now with real cameras" — Live Camera mode (45s)

This is the computer-vision showcase. It proves the same plant intelligence runs
off live detections, not just simulated sensors.

1. In the top bar, flip the toggle from **⎔ SIM** to **◉ LIVE CAM**.
   - The Copilot line and scenario console update: *detections now drive the plant.*
2. Click **◱ Cameras** (top bar) to open the **Camera Monitor** — a grid of live
   feeds, each mapped to a plant zone, with **Fire / People / Smoke / FPS** and a
   **LIVE / DEMO** badge. *"Three cameras, each watching a different zone —
   Reactor Hall, Chemical Warehouse, Boiler Room."*
3. On **CAM-02 (Chemical Warehouse)** click **⚡ Fire**.
   > On real hardware you'd simply hold a flame up to the camera — the bundled
   > YOLOv8 model fires here instead so it's repeatable on stage.
4. Close the monitor and narrate the **same** cascade, now camera-driven:
   - Chemical Warehouse **turns red** on the heatmap; neighbours pick up smoke.
   - An **incident opens**; **evacuation routes animate**; **occupancy drains** as
     workers leave — all from a *camera detection*.
5. Ask the Copilot: **"Camera detections?"**
   - It answers with the live fleet and: *"Fire detected in Chemical Warehouse.
     N workers remain, 1 safe exit route — recommend immediate evacuation."*
6. Flip back to **⎔ SIM** — simulation is untouched and fully intact.

**The one-liner:** *"Sensors or cameras, simulation or live — it's the same
control room, the same intelligence, one toggle."*

> **Pointing at a real camera during the demo:** `POST /api/cameras/config` with a
> USB index, IP/RTSP URL or video-file path (see README). No restart, no code
> change — the feed and detections just become real.
