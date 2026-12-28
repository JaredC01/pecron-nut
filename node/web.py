"""Read-only HTTP server for the node (standard library only).

GET /                      local read-only page
GET /static/<file>         page assets
GET /api/v1/status         live status (everything decoded)
GET /api/v1/history        ?hours=24  or  ?since_id=N   (1-minute rows; since_id is for backfill)
GET /api/v1/charge-events  ?hours=24
GET /api/v1/events         ?since_id=N  or  ?limit=200
GET /api/v1/epaper.png     the frame the e-paper panel should be showing
GET /api/v1/epaper         frame time plus panel status
GET /api/v1/units          the units this Pi reads: [{id, name, model, pair, paired_with}]
GET /api/v1/units/<id>/... any of the above for one unit; the plain paths answer for the first unit
GET /api/v1/control/job    the running (or last) power action
POST /api/v1/control/ac    SIGNED by the dashboard (acjob.py): {"action": "cycle"|"on"|"cycle_now"|"force_cycle"|"skip_hosts"|"cancel_skip", "units": [...],
                           "mode": "hard"|"graceful", "off_s": 15-300, "by": username}
The page itself has no controls; the only writes are the dashboard's signed power actions.
"""

import json
import os
import mimetypes
import ssl
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import acjob
import spreadstats
import units as unitcfg
import threading
import time

STATIC = Path(__file__).resolve().parent / "static"


def serve(units, cfg, host, port, jobs=None, verifier=None):
    by_id = {u.id.upper(): u for u in units}
    spread_cache, spread_lock = {}, threading.Lock()
    def num(q, k, d, lo, hi, kind=int):
        """A query number clamped to [lo, hi] (Audit 2026-12-21: no unbounded history reads on a Pi)."""
        try:
            return max(lo, min(hi, kind(q.get(k, d))))
        except (TypeError, ValueError):
            return d

    class H(BaseHTTPRequestHandler):
        server_version = "pecron-node/0.1"
        timeout = 30   # a stalled client is dropped instead of holding a thread for ever

        def log_message(self, *a):
            pass

        def send(self, code, body, ctype="application/json", cache="no-store"):
            if isinstance(body, (dict, list)):
                body = json.dumps(body, default=str).encode()
            elif isinstance(body, str):
                body = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            try:
                if u.path in ("/", "/index.html"):
                    return self.send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
                if u.path.startswith("/static/"):
                    f = (STATIC / u.path[8:]).resolve()
                    if STATIC in f.parents and f.is_file():
                        return self.send(200, f.read_bytes(), mimetypes.guess_type(f.name)[0] or "application/octet-stream")
                    return self.send(404, {"error": "not found"})
                path, unit = u.path, units[0]
                if path == "/api/v1/control/job":
                    return self.send(200, jobs.view() if jobs else None)
                if path == "/api/v1/units":
                    ucfgs = [x.cfg for x in units]
                    return self.send(200, [dict(x.cfg["unit"], paired_with=unitcfg.paired(ucfgs, x.id)) for x in units])
                if path.startswith("/api/v1/units/"):
                    rest = path[len("/api/v1/units/"):]
                    uid, _, tail = rest.partition("/")
                    unit = by_id.get(uid.upper())
                    if not unit or not tail:
                        return self.send(404, {"error": "unknown unit"})
                    path = "/api/v1/" + tail
                state, store = unit.state, unit.store
                if path == "/api/v1/status":
                    return self.send(200, state.status())
                if path == "/api/v1/battery":
                    return self.send(*store.battery.read(q))
                if path == "/api/v1/history":
                    if "since_id" in q:
                        return self.send(200, store.minutes(since_id=num(q, "since_id", 0, 0, 1 << 62),
                                                            limit=num(q, "limit", 5000, 1, 10000)))
                    fields = q["fields"].split(",")[:200] if q.get("fields") else None
                    return self.send(200, store.minutes(hours=num(q, "hours", 24, 0, 24 * 31, float), fields=fields,
                                                        step=num(q, "step", 1, 1, 1440), rollup=q.get("rollup") == "1"))
                if path == "/api/v1/spread":
                    days = num(q, "days", 30, 1, 31)
                    key = (days, int(time.time() // 600))
                    key = (unit.id,) + key
                    val = spread_cache.get(key)   # keyed per unit + days: threads never hand one unit another's
                    if val is None:
                        packs = [p["name"] for p in state.ordered_packs() if p.get("cells")]
                        sc = unit.cfg.get("spread") or {}
                        lim = {k: float(sc.get(k, d)) for k, d in (("rest_max_a", 1.0), ("flat_max_v", 3.37), ("top_min_v", 3.50))}
                        rows = store.minutes(hours=days * 24, fields=spreadstats.fields_for(packs))
                        val = {**lim, "packs": packs, "days": spreadstats.resting_daily(rows, packs, **lim)}
                        with spread_lock:
                            for k in [k for k in spread_cache if k[2] != key[2]]:   # old 10-min slots
                                del spread_cache[k]
                            spread_cache[key] = val
                    return self.send(200, val)
                if path == "/api/v1/daily":
                    return self.send(200, store.daily(num(q, "days", 30, 1, 400)))
                if path == "/api/v1/charge-events":
                    return self.send(200, store.charge_events(num(q, "hours", 24, 1, 24 * 31)))
                if path == "/api/v1/events":
                    if "since_id" in q:
                        return self.send(200, store.events(since_id=num(q, "since_id", 0, 0, 1 << 62), limit=num(q, "limit", 1000, 1, 5000)))
                    return self.send(200, store.events(limit=num(q, "limit", 200, 1, 5000)))
                if path in ("/api/v1/epaper", "/api/v1/epaper.png"):
                    if not unit.cfg.get("epaper", {}).get("enabled", True):
                        if path.endswith(".png"):
                            return self.send(404, {"error": "display disabled"})
                        return self.send(200, {"frame_at": None, "panel": {"installed": False, "enabled": False}})
                    import epaper_view
                    png, at = epaper_view.png_multi(units) if len(units) > 1 else epaper_view.png(state.status, unit.cfg)
                    if path.endswith(".png"):
                        return self.send(200, png, "image/png")
                    try:   # written by the separate pecron-epaper service (epaper/epaperd.py)
                        pst = json.loads(open("/run/pecron-epaper/status.json").read())
                        pst["stale"] = time.time() - os.path.getmtime("/run/pecron-epaper/status.json") > 120
                    except (OSError, ValueError):
                        pst = {"installed": False, "note": "display service not running"}
                    return self.send(200, {"frame_at": at, "panel": pst})
                return self.send(404, {"error": "not found"})
            except Exception as e:
                return self.send(500, {"error": repr(e)})

        def do_POST(self):
            try:
                n = int(self.headers.get("Content-Length") or 0)
                if n > 4096:
                    return self.send(413, {"error": "too large"})
                body = self.rfile.read(n) if n else b""
                if urlparse(self.path).path != "/api/v1/control/ac":
                    return self.send(404, {"error": "not found"})
                if not (jobs and verifier):
                    return self.send(503, {"error": "control not available"})
                bad = verifier.check("POST", self.path, self.headers.get("X-PNUT-Time"), self.headers.get("X-PNUT-Sig"), body)
                if bad:
                    for x in units[:1]:
                        x.state.on_event("control_refused", {"why": bad, "from": self.client_address[0]})
                    return self.send(401, {"error": bad})
                try:
                    req = json.loads(body or b"{}")
                    act = req.get("action")
                    if act == "ping":   # the dashboard checking its key (manage.py node-key)
                        return self.send(200, {"ok": True, "units": [x.id for x in units]})
                    if act in ("skip_hosts", "cancel_skip"):   # hosts bypass, one unit
                        u_ = by_id.get(str((req.get("units") or [""])[0]).upper())
                        sd = u_ and u_.state.shutdown
                        if not sd:
                            return self.send(409, {"error": "unknown unit, or no shutdown logic"})
                        why = (sd.skip if act == "skip_hosts" else sd.cancel_skip)(time.time(), req.get("by") or "?")
                        if why:
                            return self.send(409, {"error": f"{u_.id}: {why}"})
                        return self.send(200, {"ok": True, "shutdown": sd.status()})
                    if act == "force_cycle":
                        return self.send(200, jobs.force_cycle(req.get("by"), req.get("job"), req.get("units")))
                    if act == "cycle_now":
                        return self.send(200, jobs.cycle_now(req.get("by"), req.get("job")))
                    return self.send(200, jobs.start(act, req.get("units") or [], req.get("by"),
                                                     req.get("off_s", 15), req.get("mode", "hard")))
                except acjob.Refused as e:
                    return self.send(409, {"error": str(e)})
                except ValueError:
                    return self.send(400, {"error": "bad JSON"})
            except Exception as e:
                return self.send(500, {"error": repr(e)})

    srv = ThreadingHTTPServer((host, port), H)
    srv.daemon_threads = True
    srv.handler = H
    return srv


# ---- HTTPS for the dashboard link (Audit P1-26, user 2026-12-21: HTTPS 8443 on the LAN, plain HTTP 8080 only on
# the Pi itself for the e-paper service; the dashboard pins this certificate and refuses a changed one until an
# admin trusts it again). Self-signed, made once with openssl; the key never leaves the Pi.
LOOPBACK = ("127.0.0.1", "localhost", "::1")


def ensure_cert(data_dir):
    d = Path(data_dir) / "tls"
    cert, key = d / "cert.pem", d / "key.pem"
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    if not (cert.exists() and key.exists()):
        tmp = d / "key.pem.new"
        old = os.umask(0o077)
        try:
            subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                            "-nodes", "-days", "3650", "-subj", "/CN=pecron-node", "-keyout", str(tmp), "-out", str(cert)],
                           check=True, capture_output=True, timeout=60)
        finally:
            os.umask(old)
        os.chmod(tmp, 0o600)
        os.replace(tmp, key)
    os.chmod(key, 0o600)
    return cert, key


def serve_https(plain, cert, key, host, port):
    """A second listener with the same handler as the plain server, over TLS. The handshake runs in the request's
    own thread (one slow client can't stall accept), and failed handshakes from scanners are dropped quietly."""
    base = plain.handler

    class HS(base):
        def setup(self):
            self.request.settimeout(15)
            self.request.do_handshake()
            super().setup()

        def handle(self):
            try:
                super().handle()
            except (ssl.SSLError, ConnectionError, TimeoutError, OSError):
                pass

    srv = ThreadingHTTPServer((host, port), HS)
    srv.daemon_threads = True
    srv.handle_error = lambda request, address: None
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(str(cert), str(key))
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True, do_handshake_on_connect=False)
    return srv
