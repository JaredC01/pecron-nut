"""Signed power actions from the dashboard to a node (user, 2026-12-16).

Each Pi makes its own random control key (/var/lib/pecron-node/control.key). The user reads it once on the Pi
with `sudo cat` and enters it here with `manage.py node-key <site>` at a hidden prompt; it is kept in
/data/node-keys.json (owner-only), one per node URL. Requests carry X-PNUT-Time and X-PNUT-Sig =
HMAC-SHA256(key, "POST\\n<path>\\n<unix time>\\n<sha256 of the body>"), so the key never crosses the network.
The same signing code is in node/acjob.py."""

import hashlib
import hmac
import json
import os
import secrets
import time
import threading
import urllib.error
import urllib.request

import nodehttp
from pathlib import Path

PATH = "/api/v1/control/ac"


class ControlError(Exception):
    def __init__(self, msg, code=None):
        super().__init__(msg)
        self.code = code


class ForceCodes:
    """A short-lived, single-use confirmation scoped to one admin, site, job and exact units."""
    def __init__(self):
        self.lock = threading.Lock()
        self.pending = {}

    def confirm(self, admin, user, site, job, units, issue, code=None):
        if not admin:
            raise ControlError("site admins only", 403)
        if not isinstance(job, str) or not job or len(job) > 32 or not units:
            raise ControlError("reload the current power action", 400)
        key = (user, site)
        with self.lock:
            old = self.pending.pop(key, None)
            if issue:
                value = str(1000 + secrets.randbelow(9000))
                self.pending[key] = (job, tuple(units), value, time.monotonic() + 60)
                return value
            if not old or old[:3] != (job, tuple(units), str(code)) or time.monotonic() >= old[3]:
                raise ControlError("confirmation invalid or expired. Reopen the dialog.", 400)


def path(data_dir):
    return Path(data_dir) / "node-keys.json"


def keys(data_dir):
    p = path(data_dir)
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except ValueError:
        return {}


def has_key(data_dir, node_url):
    return bool(keys(data_dir).get(node_url.rstrip("/")))


def save_key(data_dir, node_url, key):
    k = keys(data_dir)
    if key:
        k[node_url.rstrip("/")] = key
    else:
        k.pop(node_url.rstrip("/"), None)
    p = path(data_dir)
    tmp = p.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(k, f)
    os.replace(tmp, p)
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass


def sign(key, method, path_, ts, body):
    msg = f"{method.upper()}\n{path_}\n{int(ts)}\n{hashlib.sha256(body or b'').hexdigest()}".encode()
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def send(data_dir, node_url, obj, timeout=10, key=None):
    """POST a signed control request to a node. Returns the node's JSON; raises ControlError with the
    node's reason (code 409 = refused, 401 = key not accepted) or a connection error."""
    key = key or keys(data_dir).get(node_url.rstrip("/"))
    if not key:
        raise ControlError("no control key for this Pi yet (manage.py node-key)", 0)
    body = json.dumps(dict(obj, nonce=secrets.token_hex(8))).encode()
    ts = int(time.time())
    hdr = {"Content-Type": "application/json", "X-PNUT-Time": str(ts),
           "X-PNUT-Sig": sign(key.encode(), "POST", PATH, ts, body)}
    try:
        _, rb = nodehttp.request(node_url.rstrip("/") + PATH, body, hdr, "POST", timeout=timeout)
        return nodehttp.clean(json.loads(rb))
    except (nodehttp.CertChanged, nodehttp.PinStoreError) as e:
        raise ControlError(str(e), None)
    except urllib.error.HTTPError as e:
        try:
            msg = nodehttp.clean(json.loads(e.read()).get("error") or str(e))
        except ValueError:
            msg = str(e)
        if e.code == 401:
            msg = f"the Pi didn't accept the dashboard's key ({msg})"
        raise ControlError(msg, e.code)
    except (urllib.error.URLError, OSError) as e:
        raise ControlError(f"couldn't reach the Pi: {getattr(e, 'reason', e)}", None)
