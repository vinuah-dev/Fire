#!/usr/bin/env python3
"""
SAFEX AI — Industrial Safety Intelligence Platform
Single-command launcher.

    python run.py

Starts the command-centre server and opens the operations dashboard in your
browser. Runs fully offline in sensor-simulation mode (no cameras required);
computer-vision camera intelligence lights up automatically if the optional
vision dependencies and a camera are present (see `python run.py --camera`).
"""
import argparse
import sys
import threading
import time
import webbrowser

from safex.settings import HOST, PORT, PRODUCT_NAME, PRODUCT_TAGLINE


BANNER = f"""
   ⬢  {PRODUCT_NAME}
      {PRODUCT_TAGLINE}
   ────────────────────────────────────────────────
      Command centre  →  http://{HOST}:{PORT}
      API docs        →  http://{HOST}:{PORT}/api/docs
      Press Ctrl+C to stop.
   ────────────────────────────────────────────────
"""


def _open_browser():
    time.sleep(1.6)
    try:
        webbrowser.open(f"http://{HOST}:{PORT}")
    except Exception:
        pass


def main():
    ap = argparse.ArgumentParser(description=PRODUCT_NAME)
    ap.add_argument("--no-browser", action="store_true",
                    help="don't auto-open the dashboard")
    ap.add_argument("--camera", action="store_true",
                    help="enable live computer-vision camera intelligence")
    args = ap.parse_args()

    print(BANNER)

    if args.camera:
        # Enable real camera capture + YOLO detection. The camera manager will
        # attach the sources listed in config.py CAMERA_SOURCES (USB indices, IP
        # / RTSP URLs) to the plant cameras, in order. Requires `ultralytics`.
        import os
        os.environ["SAFEX_LIVE_CAMERAS"] = "1"
        print("   📷 Live camera intelligence ENABLED.")
        print("      • Sources are read from config.py → CAMERA_SOURCES")
        print("      • Flip the dashboard toggle to ◉ LIVE CAM to let detections")
        print("        drive the plant, or re-map cameras in the Camera Monitor.")
        try:
            import ultralytics  # noqa: F401
        except Exception:
            print("      ⚠  `ultralytics` not installed — feeds will run in DEMO")
            print("         mode until you `pip install ultralytics`.\n")
        else:
            print()

    if not args.no_browser:
        threading.Thread(target=_open_browser, daemon=True).start()

    try:
        from safex.server.app import run
        run()
    except KeyboardInterrupt:
        print("\n   ⬢  SAFEX AI command centre stopped. Stay safe.\n")
        sys.exit(0)


if __name__ == "__main__":
    main()
