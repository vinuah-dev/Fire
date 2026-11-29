"""Small stdlib HTTP client with the error split the outbox needs.

TransientError  -> network down, timeout, 429 or 5xx: queue and retry later.
PermanentError  -> any other 4xx (bad token, bad number): retrying won't help.
"""
from __future__ import annotations
import base64
import json
import socket
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Dict, Optional, Tuple


class TransientError(Exception):
    pass


class PermanentError(Exception):
    pass


def request(method: str, url: str, *, form: Optional[Dict] = None,
            json_body=None, body: Optional[bytes] = None,
            headers: Optional[Dict[str, str]] = None,
            basic_auth: Optional[Tuple[str, str]] = None,
            timeout: float = 10.0):
    """Returns the decoded JSON body (or text). Raises Transient/PermanentError."""
    hdrs = dict(headers or {})
    data = body
    if form is not None:
        data = urllib.parse.urlencode(form, doseq=True).encode()
        hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")
    elif json_body is not None:
        data = json.dumps(json_body).encode()
        hdrs.setdefault("Content-Type", "application/json")
    if basic_auth:
        tok = base64.b64encode(f"{basic_auth[0]}:{basic_auth[1]}".encode()).decode()
        hdrs["Authorization"] = f"Basic {tok}"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        detail = e.read()[:600].decode("utf-8", "replace")
        msg = f"HTTP {e.code}: {detail}"
        if e.code == 429 or e.code >= 500:
            raise TransientError(msg) from None
        raise PermanentError(msg) from None
    except (urllib.error.URLError, socket.timeout, TimeoutError,
            ConnectionError, OSError) as e:
        raise TransientError(f"network: {getattr(e, 'reason', e)}") from None
    text = raw.decode("utf-8", "replace")
    try:
        return json.loads(text) if text else {}
    except ValueError:
        return text


def multipart(fields: Dict[str, str], files: Dict[str, Tuple[str, bytes, str]]):
    """Encode a multipart/form-data body -> (body, content_type)."""
    boundary = uuid.uuid4().hex
    out = bytearray()
    for k, v in fields.items():
        out += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\""
                f"\r\n\r\n{v}\r\n").encode()
    for k, (fname, blob, ctype) in files.items():
        out += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"; "
                f"filename=\"{fname}\"\r\nContent-Type: {ctype}\r\n\r\n").encode()
        out += blob + b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    return bytes(out), f"multipart/form-data; boundary={boundary}"
