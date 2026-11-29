"""WhatsApp Business delivery: Twilio, Meta Cloud API, or a console dry run.

Image delivery differs by provider, and neither can read a localhost URL:
  * Meta  — the JPEG is uploaded to Meta's /media endpoint and sent by id;
            nothing on this machine has to be reachable from the internet.
  * Twilio — needs a public URL. Preference order: a short-lived signed
            Cloud Storage URL (bucket stays private), else a one-time token
            URL on PUBLIC_BASE_URL (a tunnel / Cloud Run), else text only and
            the message says so.
"""
from __future__ import annotations
import base64
import hashlib
import hmac
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Dict, Optional, Tuple

from .. import settings as S
from . import google_cloud as G
from .http import PermanentError, TransientError, multipart, request


def provider() -> str:
    p = S.WHATSAPP_PROVIDER
    if p == "desktop" and os.name == "nt":
        return "desktop"
    if p == "twilio" and S.TWILIO_ACCOUNT_SID and S.TWILIO_AUTH_TOKEN and S.TWILIO_WHATSAPP_FROM:
        return "twilio"
    if p == "meta" and S.META_WA_TOKEN and S.META_WA_PHONE_NUMBER_ID:
        return "meta"
    return "console"


def recipients():
    # a placeholder like +91XXXXXXXXXX is "not configured", never a number
    return [r.strip() for r in S.WHATSAPP_TO.split(",")
            if sum(ch.isdigit() for ch in r) >= 10 and "x" not in r.lower()]


def status() -> Dict:
    p = provider()
    return {"provider": p, "requested": S.WHATSAPP_PROVIDER,
            "recipients": len(recipients()),
            "misconfigured": p != S.WHATSAPP_PROVIDER,
            "send_drills": S.WHATSAPP_SEND_DRILLS,
            "image_route": _image_route(p)}


def _image_route(p: str) -> str:
    if p == "meta":
        return "meta-media-upload"
    if p == "desktop":
        return "clipboard-paste"
    if p == "twilio":
        if G.gcs_configured():
            return "gcs-signed-url"
        if S.PUBLIC_BASE_URL.startswith("https://"):
            return "public-token-url"
        return "none (set SAFEX_GCS_BUCKET or PUBLIC_BASE_URL)"
    return "local-file"


# --------------------------------------------- one-time media URLs (Twilio)
_media: Dict[str, Tuple[str, float]] = {}
_media_lock = threading.Lock()


def media_token(path: str) -> str:
    tok = secrets.token_urlsafe(24)
    with _media_lock:
        now = time.time()
        for k in [k for k, (_, exp) in _media.items() if exp < now]:
            _media.pop(k, None)
        _media[tok] = (path, now + S.MEDIA_URL_TTL_S)
    return tok


def media_path(token: str) -> Optional[str]:
    with _media_lock:
        hit = _media.get(token)
    if not hit or hit[1] < time.time():
        return None
    return hit[0]


def hosted_image_url(row: Dict) -> Tuple[str, str]:
    """(url, how) for the row's snapshot, cached in row progress."""
    prog = row["progress"]
    if prog.get("media_url") and prog.get("media_url_exp", 0) > time.time() + 60:
        return prog["media_url"], prog.get("media_how", "")
    path = row.get("media_path")
    if not path or not Path(path).exists():
        return "", "no snapshot"
    if G.gcs_configured():
        name = f"{S.SITE_ID}/snapshots/{Path(path).name}"
        url = G.gcs_upload_signed(name, Path(path).read_bytes(),
                                  ttl_s=int(S.MEDIA_URL_TTL_S))
        how = "gcs-signed-url"
    elif S.PUBLIC_BASE_URL.startswith("https://"):
        url = f"{S.PUBLIC_BASE_URL}/api/dispatch/media/{media_token(path)}.jpg"
        how = "public-token-url"
    else:
        return "", "no public image host configured"
    prog.update(media_url=url, media_how=how,
                media_url_exp=time.time() + S.MEDIA_URL_TTL_S)
    return url, how


# --------------------------------------------------------------- senders
def send(row: Dict) -> Dict:
    """Send one outbox row. Returns {status, provider_id, note}."""
    p = provider()
    if p == "twilio":
        return _send_twilio(row)
    if p == "meta":
        return _send_meta(row)
    if p == "desktop":
        return _send_desktop(row)
    return _send_console(row)


# ------------------------------------------------- WhatsApp Desktop (local)
# Stop-gap until a Business API account is set up: drives the WhatsApp app
# that is already logged in on this laptop. It needs an unlocked, interactive
# desktop, it takes keyboard focus for a few seconds, and it cannot report
# delivery — the row is marked "sent" once the keystrokes are done.
_desktop_lock = threading.Lock()


def _foreground_is_whatsapp() -> bool:
    import win32gui
    title = win32gui.GetWindowText(win32gui.GetForegroundWindow()) or ""
    return "whatsapp" in title.lower()


def _whatsapp_hwnd():
    import win32gui
    found = []

    def cb(h, _):
        t = win32gui.GetWindowText(h) or ""
        if win32gui.IsWindowVisible(h) and t.startswith("WhatsApp") and "GDI+" not in t:
            found.append(h)
    win32gui.EnumWindows(cb, None)
    return found[0] if found else None


def _wait_responsive(timeout: float = 12.0) -> bool:
    """WhatsApp Desktop hangs for seconds at a time when RAM is tight
    ("Not Responding"); keystrokes sent into a hung window are what broke
    it. Wait until it answers again."""
    import ctypes
    end = time.time() + timeout
    while time.time() < end:
        h = _whatsapp_hwnd()
        if h and not ctypes.windll.user32.IsHungAppWindow(h):
            return True
        time.sleep(0.5)
    return False


def _focus_whatsapp() -> bool:
    import ctypes
    import pyautogui
    import win32api
    import win32con
    import win32gui
    import win32process
    u32 = ctypes.windll.user32
    for _ in range(4):
        if _foreground_is_whatsapp():
            return True
        h = _whatsapp_hwnd()
        if h:
            try:
                if win32gui.IsIconic(h):
                    win32gui.ShowWindow(h, win32con.SW_RESTORE)
                # Windows only lets the foreground thread hand focus over:
                # borrow its input queue for the switch, then give it back
                me = win32api.GetCurrentThreadId()
                fg = win32process.GetWindowThreadProcessId(win32gui.GetForegroundWindow())[0]
                u32.AttachThreadInput(me, fg, True)
                try:
                    pyautogui.press("alt")
                    win32gui.BringWindowToTop(h)
                    win32gui.SetForegroundWindow(h)
                finally:
                    u32.AttachThreadInput(me, fg, False)
            except Exception:
                pass
        time.sleep(0.6)
    return _foreground_is_whatsapp()


def _clip_text(text: str):
    import win32clipboard
    import win32con
    win32clipboard.OpenClipboard()
    try:
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
    finally:
        win32clipboard.CloseClipboard()


def _clip_image(path: str) -> bool:
    """Put the snapshot on the clipboard the way Explorer's "Copy" does (a
    file drop list) plus PNG and DIB bitmaps. WhatsApp Desktop is a WebView
    app and ignores a bare CF_DIB, which is why images were not arriving."""
    import struct
    import cv2
    import numpy as np
    import win32clipboard
    import win32con
    img = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return False
    ok_png, png = cv2.imencode(".png", img)
    ok_bmp, bmp = cv2.imencode(".bmp", img)
    # "bitmap" = what a browser's Copy image puts there (PNG + DIB);
    # "file" = what Explorer's Copy puts there (a file drop list)
    as_file = os.environ.get("WHATSAPP_DESKTOP_IMAGE_FORMAT", "bitmap").lower() == "file"
    win32clipboard.OpenClipboard()
    try:
        win32clipboard.EmptyClipboard()
        if as_file:
            # DROPFILES header: pFiles=20, pt=(0,0), fNC=0, fWide=1, UTF-16 paths
            files = (str(Path(path).resolve()) + "\0\0").encode("utf-16-le")
            win32clipboard.SetClipboardData(
                win32con.CF_HDROP, struct.pack("<IiiII", 20, 0, 0, 0, 1) + files)
            win32clipboard.SetClipboardData(
                win32clipboard.RegisterClipboardFormat("Preferred DropEffect"),
                struct.pack("<I", 1))
            return True
        if ok_png:
            win32clipboard.SetClipboardData(
                win32clipboard.RegisterClipboardFormat("PNG"), png.tobytes())
        if ok_bmp:
            win32clipboard.SetClipboardData(win32con.CF_DIB, bmp.tobytes()[14:])
    finally:
        win32clipboard.CloseClipboard()
    return True


def _click_compose():
    """Click WhatsApp's message box (bottom of the chat pane). Opening a chat
    from a link does not always put the cursor there, and a paste into an
    unfocused window silently goes nowhere."""
    import pyautogui
    import win32gui
    l, t, r, b = win32gui.GetWindowRect(win32gui.GetForegroundWindow())
    # middle of the box: the bottom-right corner is where Windows shows
    # WhatsApp's reply toasts, and clicking one steals focus from the chat
    pyautogui.click(l + int((r - l) * 0.55), b - 45)
    time.sleep(0.4)


def _wait_for_whatsapp(timeout: float) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if _focus_whatsapp():
            return True
        time.sleep(0.5)
    return False


def _paste_and_send(what: str):
    """Ctrl+V, Enter — but only into WhatsApp. If anything else has focus
    (a terminal!) nothing is typed and the row goes back in the queue."""
    import pyautogui
    if not _wait_responsive():
        raise TransientError(f"WhatsApp is not responding — {what} not pasted")
    if not _focus_whatsapp():
        raise TransientError(f"WhatsApp window not in front — {what} not pasted")
    _click_compose()
    # a hang can leave an unsent part in the box; a click lands the caret in
    # the middle of it and the next paste interleaves (seen live). Clear it.
    pyautogui.hotkey("ctrl", "a")
    pyautogui.press("backspace")
    time.sleep(0.2)
    pyautogui.hotkey("ctrl", "v")
    time.sleep(1.5)
    # From here on the text may already be in the box (or queued in a hung
    # window's input), so an automatic retry is what produced the duplicate
    # and interleaved messages seen live: fail for good and let the operator
    # decide, instead of retrying blind.
    if not _wait_responsive(15):
        raise PermanentError(f"WhatsApp hung while pasting {what} — not retried "
                             "(would duplicate); check the chat")
    if not _foreground_is_whatsapp():
        _focus_whatsapp()          # a hang can bounce focus; the text is still there
    if not _foreground_is_whatsapp():
        raise PermanentError(f"focus left WhatsApp while pasting {what} — not "
                             "retried (would duplicate); check the chat")
    pyautogui.press("enter")


_PLAIN = {"→": "->", "•": "-", "·": "-", "—": "-", "–": "-", "°": " deg",
          "‘": "'", "’": "'", "“": '"', "”": '"'}


def _desktop_chunks(text: str):
    """Plain-ASCII sections, one WhatsApp message each.

    Pasting the full emoji-laden report in one go crashed WhatsApp Desktop
    (the process restarted mid-paste); short ASCII pastes go through."""
    plain = "".join(_PLAIN.get(ch, ch if (ord(ch) < 128) else "") for ch in text)
    lines = [ln.strip() for ln in plain.splitlines()]
    chunks, cur = [], []
    for ln in lines + [""]:
        if not ln:
            if cur:
                chunks.append("\n".join(cur))
                cur = []
            continue
        cur.append(ln)
    # Every paste+Enter is another chance to hit one of WhatsApp's RAM hangs,
    # so pack the sections into as few messages as possible (~2), each still
    # far below the size of the paste that crashed it.
    out, cur = [], ""
    for c in chunks:
        if cur and len(cur) + 2 + len(c) > 1800:
            out.append(cur)
            cur = c
        else:
            cur = f"{cur}\n\n{c}" if cur else c
    if cur:
        out.append(cur)
    return out


def _send_chunks(row: Dict):
    prog = row["progress"]
    chunks = _desktop_chunks(row["payload"]["text"])
    for i in range(prog.get("chunks_done", 0), len(chunks)):
        _clip_text(chunks[i])
        _paste_and_send(f"report part {i + 1}/{len(chunks)}")
        prog["chunks_done"] = i + 1
        row["_save"]()
        time.sleep(0.8)
    prog["text_done"] = True
    row["_save"]()


def _send_desktop(row: Dict) -> Dict:
    try:
        import pyautogui
        import win32clipboard  # noqa: F401
        import pygetwindow  # noqa: F401
    except ImportError as e:
        raise PermanentError(f"desktop mode needs pyautogui + pywin32: {e}") from None
    digits = "".join(ch for ch in row["target"] if ch.isdigit())
    if not digits:
        raise PermanentError(f"bad WhatsApp number: {row['target']}")
    try:
        with _desktop_lock:
            return _desktop_steps(row, digits)
    except (TransientError, PermanentError):
        raise
    except Exception as e:      # clipboard busy, window vanished, ...
        raise TransientError(f"desktop automation: {e}") from None


def _desktop_steps(row: Dict, digits: str) -> Dict:
    import pyautogui
    prog = row["progress"]
    if S.WHATSAPP_DESKTOP_MODE == "alttab":
        # demo mode: the recipient's chat is already open in WhatsApp, which
        # is the window Alt+Tab returns to. Paste, send, Alt+Tab back.
        if not prog.get("text_done"):
            pyautogui.hotkey("alt", "tab")
            time.sleep(1.0)
            if not _foreground_is_whatsapp() and not _focus_whatsapp():
                raise TransientError("Alt+Tab did not land on WhatsApp")
            _send_chunks(row)
            time.sleep(0.5)
            pyautogui.hotkey("alt", "tab")       # back to the dashboard
        return {"status": "sent", "provider_id": "",
                "note": "WhatsApp Desktop (Alt+Tab) — delivery not confirmed"}
    if not prog.get("text_done"):
        if S.WHATSAPP_DESKTOP_MODE == "search":
            os.startfile("whatsapp:")
            time.sleep(S.WHATSAPP_DESKTOP_WAIT_S)
            if not _focus_whatsapp():
                raise TransientError("WhatsApp window did not come to the front")
            pyautogui.hotkey("ctrl", "f")
            time.sleep(0.7)
            _clip_text(S.WHATSAPP_SEARCH_TERM or row["target"])
            pyautogui.hotkey("ctrl", "v")
            time.sleep(1.5)
            pyautogui.press("down")
            pyautogui.press("enter")
        else:
            os.startfile(f"whatsapp://send?phone={digits}")
        time.sleep(S.WHATSAPP_DESKTOP_WAIT_S)
        if not _wait_for_whatsapp(8):
            raise TransientError("WhatsApp window did not come to the front")
        _send_chunks(row)
        time.sleep(1.0)
    path = row.get("media_path")
    if not S.WHATSAPP_DESKTOP_IMAGE:
        path = None          # image paste can crash WhatsApp Desktop's WebView
    if path and Path(path).exists() and not prog.get("image_done") and _clip_image(path):
        # pasting an image opens WhatsApp's preview with the caption box focused
        if not _focus_whatsapp():
            raise TransientError("WhatsApp window not in front — snapshot not pasted")
        _click_compose()
        pyautogui.hotkey("ctrl", "v")
        time.sleep(3.0)                  # media preview takes a moment to open
        caption = row["payload"].get("caption", "")
        if caption:
            _clip_text(caption)
            pyautogui.hotkey("ctrl", "v")
            time.sleep(0.5)
        if not _foreground_is_whatsapp():
            raise TransientError("focus left WhatsApp before sending the image")
        pyautogui.press("enter")
        prog["image_done"] = True
        row["_save"]()
    return {"status": "sent", "provider_id": "",
            "note": "WhatsApp Desktop automation — delivery not confirmed"
                    + (" · image sent" if prog.get("image_done") else "")}


def _send_console(row: Dict) -> Dict:
    print("\n" + "=" * 64 + f"\n[whatsapp:DRY-RUN] to {row['target']}  ({row['key']})\n"
          + row["payload"].get("text", "") +
          (f"\n[image] {row.get('media_path')}" if row.get("media_path") else "")
          + "\n" + "=" * 64, flush=True)
    return {"status": "dry_run", "provider_id": "", "note": "console provider"}


def _wa(num: str) -> str:
    num = num.strip()
    return num if num.startswith("whatsapp:") else f"whatsapp:{num}"


def _send_twilio(row: Dict) -> Dict:
    text = row["payload"]["text"]
    form = {"From": _wa(S.TWILIO_WHATSAPP_FROM), "To": _wa(row["target"])}
    note = ""
    if row.get("media_path"):
        try:
            url, how = hosted_image_url(row)
        except PermanentError as e:
            url, how = "", f"image hosting failed: {e}"
        if url:
            form["MediaUrl"] = url
            note = how
        else:
            text += "\n📷 Snapshot: on the SAFEX console (no public image host configured)"
            note = how
    form["Body"] = text[:1590]
    cb = ""
    if S.RESPONDER_APP_URL.startswith("https://"):
        cb = f"{S.RESPONDER_APP_URL}/twilio/status"
    elif S.PUBLIC_BASE_URL.startswith("https://"):
        cb = f"{S.PUBLIC_BASE_URL}/api/dispatch/twilio/status"
    if cb:
        form["StatusCallback"] = cb
    res = request("POST", f"https://api.twilio.com/2010-04-01/Accounts/"
                  f"{S.TWILIO_ACCOUNT_SID}/Messages.json", form=form,
                  basic_auth=(S.TWILIO_ACCOUNT_SID, S.TWILIO_AUTH_TOKEN))
    return {"status": "sent", "provider_id": res.get("sid", ""), "note": note}


def twilio_status(sid: str) -> Dict:
    res = request("GET", f"https://api.twilio.com/2010-04-01/Accounts/"
                  f"{S.TWILIO_ACCOUNT_SID}/Messages/{sid}.json",
                  basic_auth=(S.TWILIO_ACCOUNT_SID, S.TWILIO_AUTH_TOKEN), timeout=8)
    return {"status": res.get("status", ""), "error_code": res.get("error_code"),
            "error_message": res.get("error_message")}


def twilio_signature_ok(url: str, params: Dict[str, str], signature: str) -> bool:
    if not S.TWILIO_AUTH_TOKEN:
        return False
    data = url + "".join(k + params[k] for k in sorted(params))
    mac = hmac.new(S.TWILIO_AUTH_TOKEN.encode(), data.encode(), hashlib.sha1).digest()
    return hmac.compare_digest(base64.b64encode(mac).decode(), signature or "")


def _meta_url(path: str) -> str:
    return (f"https://graph.facebook.com/{S.META_GRAPH_VERSION}/"
            f"{S.META_WA_PHONE_NUMBER_ID}/{path}")


def _send_meta(row: Dict) -> Dict:
    hdr = {"Authorization": f"Bearer {S.META_WA_TOKEN}"}
    to = "".join(ch for ch in row["target"] if ch.isdigit())
    prog = row["progress"]
    # progress is persisted after every step, so a retry resumes where the
    # last attempt stopped instead of re-sending the text part
    if not prog.get("text_id"):
        res = request("POST", _meta_url("messages"), headers=hdr, json_body={
            "messaging_product": "whatsapp", "to": to, "type": "text",
            "text": {"preview_url": True, "body": row["payload"]["text"][:4000]}})
        prog["text_id"] = ((res.get("messages") or [{}])[0]).get("id", "")
        row["_save"]()
    path = row.get("media_path")
    if path and Path(path).exists() and not prog.get("image_id"):
        if not prog.get("media_id"):
            body, ctype = multipart(
                {"messaging_product": "whatsapp", "type": "image/jpeg"},
                {"file": (Path(path).name, Path(path).read_bytes(), "image/jpeg")})
            res = request("POST", _meta_url("media"), body=body,
                          headers={**hdr, "Content-Type": ctype}, timeout=20)
            prog["media_id"] = res.get("id", "")
            row["_save"]()
        res = request("POST", _meta_url("messages"), headers=hdr, json_body={
            "messaging_product": "whatsapp", "to": to, "type": "image",
            "image": {"id": prog["media_id"],
                      "caption": row["payload"].get("caption", "")[:1000]}})
        prog["image_id"] = ((res.get("messages") or [{}])[0]).get("id", "")
        row["_save"]()
    return {"status": "sent", "provider_id": prog.get("text_id", ""),
            "note": "meta-media-upload" if prog.get("image_id") else ""}
