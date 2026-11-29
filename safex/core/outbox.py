"""Durable outbound queue: store first, send when the network allows.

Every outbound message (WhatsApp, FCM push, Pub/Sub event) is written to a
local SQLite table *before* any network call, under a unique key such as
`INC-1A2B3C:report:whatsapp:+91...`. That gives three properties the incident
flow depends on:

  * idempotent  — enqueueing the same key twice is a no-op, so approval and
                  timeout racing each other can never send two reports;
  * offline-safe — a send that fails on the network stays queued and retries
                  with backoff; it survives a server restart;
  * auditable   — each row records attempts, errors and the provider's id.

Known limit: if the provider accepted a message but the response was lost on
the way back, the retry can deliver it twice. Providers offer no idempotency
key for WhatsApp sends, so this is at-least-once at the network edge.
"""
from __future__ import annotations
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional

from ..integrations.http import PermanentError, TransientError
from ..settings import DISPATCH_BACKOFF_MAX_S, DISPATCH_MAX_ATTEMPTS

ROOT = Path(__file__).resolve().parents[2]
DB_PATH = ROOT / "data" / "dispatch" / "outbox.db"

_COLS = ("key", "channel", "kind", "incident_id", "target", "payload",
         "media_path", "status", "attempts", "next_try", "last_error", "created",
         "sent_at", "delivered_at", "provider_id", "progress", "note", "drill")
DONE = ("sent", "delivered", "read", "dry_run", "failed", "skipped")


class Outbox:
    def __init__(self, path: Path = DB_PATH):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.execute(f"""CREATE TABLE IF NOT EXISTS outbox(
            key TEXT PRIMARY KEY, channel TEXT, kind TEXT, incident_id TEXT,
            target TEXT, payload TEXT, media_path TEXT, status TEXT,
            attempts INTEGER DEFAULT 0, next_try REAL DEFAULT 0,
            last_error TEXT DEFAULT '', created REAL, sent_at REAL,
            delivered_at REAL, provider_id TEXT DEFAULT '',
            progress TEXT DEFAULT '{{}}', note TEXT DEFAULT '', drill INTEGER DEFAULT 0)""")
        # a crash mid-send leaves rows "sending": they go back in the queue
        self._db.execute("UPDATE outbox SET status='queued' WHERE status='sending'")
        self._db.commit()
        self._lock = threading.RLock()
        self._handlers: Dict[str, Callable[[Dict], Dict]] = {}
        self._periodic: List[list] = []          # [interval, last_run, fn]
        self._listeners: List[Callable[[str, Dict], None]] = []
        self._wake = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.simulated_outage = False
        self.online: Optional[bool] = None
        self.last_ok = 0.0
        self.last_error = ""

    # ----------------------------------------------------------- wiring
    def register(self, channel: str, handler: Callable[[Dict], Dict]):
        self._handlers[channel] = handler

    def every(self, seconds: float, fn: Callable[[], None]):
        self._periodic.append([seconds, 0.0, fn])

    def listen(self, fn: Callable[[str, Dict], None]):
        self._listeners.append(fn)

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, daemon=True,
                                            name="dispatch-outbox")
            self._thread.start()

    def set_outage(self, on: bool):
        self.simulated_outage = bool(on)
        self._wake.set()

    # ------------------------------------------------------------ writes
    def enqueue(self, key: str, channel: str, kind: str, incident_id: str,
                target: str, payload: Dict, media_path: str = "",
                status: str = "queued", drill: bool = False, note: str = "") -> bool:
        """Insert once. Returns False if the key already exists."""
        with self._lock:
            cur = self._db.execute(
                "INSERT OR IGNORE INTO outbox(key,channel,kind,incident_id,target,"
                "payload,media_path,status,created,note,drill) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (key, channel, kind, incident_id, target,
                 json.dumps(payload, default=str), media_path or "", status,
                 time.time(), note, int(drill)))
            self._db.commit()
            inserted = cur.rowcount == 1
        if inserted:
            self._wake.set()
            self._emit("queued", self.get(key))
        return inserted

    def _update(self, key: str, **fields):
        if not fields:
            return
        sets = ",".join(f"{k}=?" for k in fields)
        with self._lock:
            self._db.execute(f"UPDATE outbox SET {sets} WHERE key=?",
                             (*fields.values(), key))
            self._db.commit()

    def mark_by_provider_id(self, provider_id: str, status: str, error: str = ""):
        """Delivery receipt (webhook / poll) for a message we sent."""
        if not provider_id:
            return None
        row = None
        with self._lock:
            r = self._db.execute(f"SELECT {','.join(_COLS)} FROM outbox WHERE provider_id=?",
                                 (provider_id,)).fetchone()
            if r:
                row = self._row(r)
        if not row or row["status"] in ("delivered", "read") and status != "read":
            return row
        fields = {"status": status}
        if status in ("delivered", "read") and not row["delivered_at"]:
            fields["delivered_at"] = time.time()
        if error:
            fields["last_error"] = error[:300]
        self._update(row["key"], **fields)
        row = self.get(row["key"])
        self._emit(status, row)
        return row

    def retry(self, key: str) -> bool:
        row = self.get(key)
        if not row or row["status"] != "failed":
            return False
        self._update(key, status="queued", attempts=0, next_try=0, last_error="")
        self._wake.set()
        return True

    # ------------------------------------------------------------- reads
    def _row(self, r) -> Dict:
        d = dict(zip(_COLS, r))
        for k in ("payload", "progress"):
            try:
                d[k] = json.loads(d[k] or "{}")
            except ValueError:
                d[k] = {}
        d["drill"] = bool(d["drill"])
        return d

    def get(self, key: str) -> Optional[Dict]:
        with self._lock:
            r = self._db.execute(f"SELECT {','.join(_COLS)} FROM outbox WHERE key=?",
                                 (key,)).fetchone()
        return self._row(r) if r else None

    def rows(self, limit: int = 30, incident_id: str = "") -> List[Dict]:
        q = f"SELECT {','.join(_COLS)} FROM outbox"
        args: tuple = ()
        if incident_id:
            q += " WHERE incident_id=?"
            args = (incident_id,)
        q += " ORDER BY created DESC LIMIT ?"
        with self._lock:
            return [self._row(r) for r in self._db.execute(q, (*args, limit))]

    def stats(self) -> Dict:
        with self._lock:
            counts = dict(self._db.execute(
                "SELECT status, COUNT(*) FROM outbox GROUP BY status").fetchall())
        return {"queued": counts.get("queued", 0) + counts.get("sending", 0),
                "failed": counts.get("failed", 0), "by_status": counts,
                "online": self.online, "simulated_outage": self.simulated_outage,
                "last_ok": self.last_ok, "last_error": self.last_error}

    # ------------------------------------------------------------ worker
    def _emit(self, event: str, row: Optional[Dict]):
        if row is None:
            return
        for fn in self._listeners:
            try:
                fn(event, row)
            except Exception as e:
                print(f"[outbox] listener error: {e}")

    def _due(self, now: float) -> List[Dict]:
        with self._lock:
            return [self._row(r) for r in self._db.execute(
                f"SELECT {','.join(_COLS)} FROM outbox WHERE status='queued' "
                "AND next_try<=? ORDER BY created LIMIT 20", (now,))]

    def flush_once(self, now: Optional[float] = None) -> int:
        """Try every due row once. Returns how many left the queue."""
        now = now or time.time()
        done = 0
        for row in self._due(now):
            handler = self._handlers.get(row["channel"])
            if handler is None:
                self._update(row["key"], status="failed",
                             last_error=f"no handler for {row['channel']}")
                continue
            key = row["key"]
            row["_save"] = lambda k=key, r=row: self._update(
                k, progress=json.dumps(r["progress"]))
            self._update(key, status="sending", attempts=row["attempts"] + 1)
            try:
                if self.simulated_outage:
                    raise TransientError("simulated network outage")
                res = handler(row)
            except TransientError as e:
                n = row["attempts"] + 1
                self.online, self.last_error = False, str(e)[:200]
                gone = n >= DISPATCH_MAX_ATTEMPTS
                self._update(key, status="failed" if gone else "queued",
                             last_error=str(e)[:300],
                             progress=json.dumps(row["progress"]),
                             next_try=time.time() + min(DISPATCH_BACKOFF_MAX_S, 2 ** min(n, 6) / 2))
                print(f"[outbox] {key} attempt {n} deferred: {str(e)[:120]}")
                self._emit("failed" if gone else "retry", self.get(key))
                if not gone:
                    break         # the link is down: don't hammer every row now
                continue
            except PermanentError as e:
                self._update(key, status="failed", last_error=str(e)[:300],
                             progress=json.dumps(row["progress"]))
                print(f"[outbox] {key} FAILED: {str(e)[:160]}")
                self._emit("failed", self.get(key))
                continue
            except Exception as e:                  # a bug, not the network
                self._update(key, status="failed", last_error=f"error: {e}"[:300])
                print(f"[outbox] {key} error: {e}")
                self._emit("failed", self.get(key))
                continue
            if res.get("status") != "dry_run":
                self.online, self.last_ok = True, time.time()
            self._update(key, status=res.get("status", "sent"), sent_at=time.time(),
                         provider_id=res.get("provider_id", ""),
                         note=res.get("note", "")[:200],
                         progress=json.dumps(row["progress"]), last_error="")
            done += 1
            self._emit(res.get("status", "sent"), self.get(key))
        return done

    def run_periodic(self, now: Optional[float] = None):
        now = now or time.time()
        if self.simulated_outage:
            return
        for job in self._periodic:
            if now - job[1] >= job[0]:
                job[1] = now
                try:
                    job[2]()
                except TransientError as e:
                    self.online, self.last_error = False, str(e)[:200]
                except Exception as e:
                    print(f"[outbox] periodic job error: {str(e)[:160]}")

    def _loop(self):
        while True:
            self._wake.wait(0.5)
            self._wake.clear()
            try:
                self.flush_once()
                self.run_periodic()
            except Exception as e:
                print(f"[outbox] loop error: {e}")
