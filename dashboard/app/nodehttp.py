"""Every request from the dashboard to a node (Pi) goes through here (Audit P1-26, user 2026-12-21).

Nodes serve HTTPS on 8443 with their own self-signed certificate. The dashboard pins each node's certificate
on first contact (sha256 of the certificate, per host:port, in DATA/node-pins.json, audited) and refuses a
different one afterwards until a global admin trusts it (dashboard button or manage.py trust-node). No
Tailscale needed on the LAN; the tailnet still works the same way.

Plain http:// is refused except to this machine (127.0.0.1 / localhost: tests and dev runs).
"""

import hashlib
import http.client
import contextlib
import json
import os
import ssl
import tempfile
import threading
import time
import urllib.error
from datetime import datetime
from urllib.parse import urlsplit

LOCAL = ("127.0.0.1", "localhost", "::1")


class CertChanged(OSError):
    def __init__(self, hostport, pinned, seen):
        super().__init__(f"node certificate changed at {hostport}: connection blocked until the new certificate is trusted here")
        self.hostport, self.pinned, self.seen = hostport, pinned, seen


class PlainHTTP(OSError):
    pass


class PinStoreError(OSError):
    """The pin file can't be trusted (unreadable or damaged): every node is refused until it's fixed (fail closed,
    Astra round 3 H-G). A damaged file must never make a pinned node look like a first contact."""


class Pins:
    """sha256 pins per host:port in DATA/node-pins.json. The server and manage.py both change it: every
    read-modify-write runs under an inter-process file lock and writes through a unique temp file."""

    def __init__(self, data_dir, on_pin=None, known=None):
        self.path = os.path.join(str(data_dir), "node-pins.json") if data_dir else None
        self.lock = threading.Lock()
        self.on_pin = on_pin            # callable(hostport, fp, kind): audit "pinned" / "changed"
        self.known = known              # callable(hostport) -> bool: was this node ever pinned (audit log)?
        self.d = {}
        self.changed = {}               # hostport -> {"pinned", "seen", "pinned_t", "seen_t"} while refused
        self.mtime = None
        self.broken = None
        with self.lock:
            self._load()

    def _flock(self):
        """An exclusive lock shared with other processes (manage.py), or a no-op where flock doesn't exist."""
        if not self.path:
            return contextlib.nullcontext()
        try:
            import fcntl
        except ImportError:
            return contextlib.nullcontext()

        @contextlib.contextmanager
        def held():
            with open(self.path + ".lock", "a") as lf:
                fcntl.flock(lf, fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(lf, fcntl.LOCK_UN)
        return held()

    def _load(self):
        """(Re)read the pin file when it changed. Missing = no pins yet; unreadable or damaged = broken."""
        if not self.path:
            return
        try:
            m = os.stat(self.path).st_mtime_ns
        except FileNotFoundError:
            self.d, self.mtime, self.broken = {}, None, None
            return
        except OSError as e:
            self.broken = f"pin file unreadable: {e}"
            return
        if m == self.mtime and not self.broken:
            return
        try:
            with open(self.path) as f:
                d = json.load(f)
            if not isinstance(d, dict):
                raise ValueError("not an object")
            for k, v in d.items():
                if not (isinstance(v, dict) and isinstance(v.get("fp"), str) and len(v["fp"]) == 64
                        and all(c in "0123456789abcdef" for c in v["fp"])):
                    raise ValueError(f"bad entry for {k}")
            self.d, self.mtime, self.broken = {str(k): v for k, v in d.items()}, m, None
        except (OSError, ValueError) as e:
            self.broken = f"pin file damaged ({e}); fix or remove {self.path} after checking every Pi"

    def _save(self):
        if not self.path:
            return
        fd, tmp = tempfile.mkstemp(prefix="node-pins.", suffix=".tmp", dir=os.path.dirname(self.path))
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(self.d, f, indent=1)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        try:
            self.mtime = os.stat(self.path).st_mtime_ns
        except OSError:
            pass

    def check(self, hostport, fp):
        with self.lock, self._flock():
            self._load()
            if self.broken:
                raise PinStoreError(self.broken)
            p = self.d.get(hostport)
            if p is None and self.known and self.known(hostport):
                p = {"fp": "0" * 64, "t": None, "lost": True}   # pinned before, pin gone: never a first contact
            if p is None:   # first contact: pin it
                # Write the audit marker first. Losing the pin file must never re-enable TOFU.
                if self.on_pin:
                    self.on_pin(hostport, fp, "pinned")
                self._store_pin(hostport, fp)
            elif p["fp"] == fp:
                self.changed.pop(hostport, None)
                return
            else:
                c = self.changed.get(hostport)
                new = not c or c["seen"] != fp
                self.changed[hostport] = {"pinned": None if p.get("lost") else p["fp"], "seen": fp, "pinned_t": p.get("t"),
                                          "seen_t": (c or {}).get("seen_t") if not new else time.time()}
                if new and self.on_pin:
                    self.on_pin(hostport, fp, "changed")
                raise CertChanged(hostport, p["fp"], fp)

    def _store_pin(self, hostport, fp):
        before = self.d
        self.d = {**before, hostport: {"fp": fp, "t": time.time()}}
        try:
            self._save()
        except OSError:
            self.d = before
            self.mtime = None
            raise

    def trust(self, hostport, fp, expect_pinned=False):
        """Pin fp for hostport. With expect_pinned (the dashboard button): only if fp is still the certificate
        being refused and the pin is still the one the admin saw (None = none/lost); else False, nothing changed
        (Astra round 3 M-A)."""
        with self.lock, self._flock():
            self._load()
            if self.broken and expect_pinned is not False:
                return False
            if expect_pinned is not False:
                c = self.changed.get(hostport)
                cur = (self.d.get(hostport) or {}).get("fp")
                if not c or c["seen"] != fp or cur != expect_pinned:
                    return False
            self._store_pin(hostport, fp)
            self.changed.pop(hostport, None)
            self.broken = None
            return True

    def view(self):
        with self.lock:
            return {k: dict(v) for k, v in self.changed.items()}


def audited_pins(data_dir, db, sites, actor):
    def audit(hp, fp, kind):
        sid = next((s["id"] for s in sites if any(hostport(u) == hp for u in
                    (s.get("node_urls") or [s.get("node_url")]) if u)), None)
        db.audit(actor, "node_cert_pinned" if kind == "pinned" else "node_cert_changed", sid,
                 {"node": hp, "sha256": fp_colons(fp)})
    return Pins(data_dir, audit, known=db.pin_known)


PINS = Pins(None)   # replaced at start by server.py (Pins(DATA, audit))


def hostport(url):
    u = urlsplit(url)
    return f"{u.hostname}:{u.port or (443 if u.scheme == 'https' else 80)}"


def peer_fp(url, timeout=8):
    """sha256 of the certificate a node presents now (no pin check, nothing sent): for manage.py trust-node."""
    u = urlsplit(url)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    conn = http.client.HTTPSConnection(u.hostname, u.port or 443, timeout=timeout, context=ctx)
    try:
        conn.connect()
        return hashlib.sha256(conn.sock.getpeercert(binary_form=True)).hexdigest()
    finally:
        conn.close()


def fp_colons(fp):
    return ":".join(fp[i:i + 2] for i in range(0, len(fp), 2)).upper()


def request(url, data=None, headers=None, method=None, timeout=8):
    """(status, body bytes). Raises urllib.error.HTTPError for 4xx/5xx (callers already handle it), CertChanged,
    PlainHTTP, or OSError for connection trouble."""
    u = urlsplit(url)
    path = (u.path or "/") + (f"?{u.query}" if u.query else "")
    if u.scheme == "https":
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE   # self-signed: trust comes from the pinned fingerprint below
        conn = http.client.HTTPSConnection(u.hostname, u.port or 443, timeout=timeout, context=ctx)
        try:
            conn.connect()
            der = conn.sock.getpeercert(binary_form=True)
            PINS.check(hostport(url), hashlib.sha256(der).hexdigest())   # before a single byte is sent
        except BaseException:
            conn.close()
            raise
    elif u.scheme == "http":
        if u.hostname not in LOCAL:
            raise PlainHTTP(f"{u.hostname}: plain http isn't allowed to a node; use https://<Pi>:8443")
        conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=timeout)
    else:
        raise PlainHTTP(f"unsupported node address {url!r}")
    try:
        conn.request(method or ("POST" if data is not None else "GET"), path, body=data, headers=headers or {})
        r = conn.getresponse()
        body = r.read()
        if r.status >= 400:
            import io
            raise urllib.error.HTTPError(url, r.status, r.reason, r.headers, io.BytesIO(body))
        return r.status, body
    except http.client.HTTPException as e:
        raise OSError(f"bad reply from the node: {e!r}")
    finally:
        conn.close()


_HTML = str.maketrans({"<": "\u2039", ">": "\u203a", '"': "\u201d", "`": "'"})


def clean(v):
    """Node JSON made safe for the page before it's stored or passed on (Astra round 3 H-I): no string from a node
    can open a tag or leave a double-quoted attribute, whatever the page does with it."""
    if isinstance(v, str):
        return v.translate(_HTML)
    if isinstance(v, list):
        return [clean(x) for x in v]
    if isinstance(v, dict):
        return {clean(k) if isinstance(k, str) else k: clean(x) for k, x in v.items()}
    return v


def fetch(url, timeout=8, raw=False):
    _, b = request(url, timeout=timeout)
    return b if raw else clean(json.loads(b))


def when(t):
    return datetime.fromtimestamp(t).strftime("%b %d, %H:%M") if t else "?"
