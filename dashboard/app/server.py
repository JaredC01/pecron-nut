"""Central dashboard: HTTPS, user accounts with per-site roles, audit log,
history copied from every site node. Standard library only.

Run: python server.py            (reads config.ini in PNUT_DATA, default /data)
First admin: python manage.py add-user <name> --admin   (prompts for the password)
"""

import json
from datetime import datetime
import os
import re
import secrets
import ssl
import subprocess
import sys
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse

from db import DB, ROLES, check_pw
import alerts
import channels
import control
import mailer
import nodehttp
import pushover
import totp
import tsinfo
try:
    import spreadstats
    import stamp
except ImportError:  # running from the source tree: they live in node/
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "node"))
    import spreadstats
    import stamp
from poller import SitePoller
import simpleconf
import fleet
import guest
import dispatch

HERE = Path(__file__).resolve().parent
STATIC = HERE / "static"
COMMON = Path(os.environ.get("PNUT_COMMON", HERE.parent.parent / "node" / "static"))
DATA = Path(os.environ.get("PNUT_DATA", "/data"))
# version stamp: the dashboard's own code plus its copy of the page; page = just the shared page files
_vfiles = stamp.files_in(HERE, COMMON, Path(spreadstats.__file__), Path(stamp.__file__),
                         Path(spreadstats.__file__).with_name("history_windows.py"),
                         patterns=("*.py", "*.js", "*.css", "*.html", "*.png"))
DASH_VERSION = stamp.stamp(_vfiles, Path(os.path.commonpath([str(f) for f in _vfiles])))
PAGE_VERSION = stamp.PageFingerprint(COMMON)
COOKIE = "pnut_session"
ISSUER = "Pecron NUT"
RANK = {r: i for i, r in enumerate(ROLES)}


def load_config():
    cfg = simpleconf.load(DATA / "config.ini")
    cfg.setdefault("https_port", 8443)
    cfg.setdefault("detail_days", 30)
    cfg.setdefault("summary_days", 183)
    cfg.setdefault("session_idle_min", 720)
    cfg.setdefault("session_max_days", 30)
    cfg.setdefault("tls_names", [])
    # extra certificate names/IPs from the container settings (e.g. the Unraid server's IP)
    cfg["tls_names"] += [x.strip() for x in os.environ.get("PNUT_TLS_NAMES", "").split(",") if x.strip()]
    # address used in alert links: config, else the container setting, else the tailnet name in the certificate
    if not cfg.get("public_url"):
        ts = [n for n in cfg["tls_names"] if n.endswith(".ts.net")]
        cfg["public_url"] = os.environ.get("PNUT_PUBLIC_URL") or (f"https://{ts[0]}" if ts else "")
    return cfg


EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


def valid_email(e):
    return isinstance(e, str) and len(e) <= 254 and bool(EMAIL_RE.fullmatch(e))


def cert_names(cert):
    """Names (DNS and IP) in an existing certificate, or None if it can't be read."""
    try:
        out = subprocess.run(["openssl", "x509", "-in", str(cert), "-noout", "-ext", "subjectAltName"],
                             check=True, capture_output=True, text=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return None
    return set(re.findall(r"(?:DNS|IP Address):([^,\s]+)", out))


def ensure_cert(cfg):
    d = DATA / "certs"
    d.mkdir(parents=True, exist_ok=True)
    cert, key = d / "cert.pem", d / "key.pem"
    names = ["localhost", "pecron-dashboard"] + list(dict.fromkeys(cfg["tls_names"]))
    have = cert_names(cert) if cert.exists() else None
    # remake it when a wanted name is missing (e.g. a tailnet name added to PNUT_TLS_NAMES)
    if have is None or not key.exists() or not set(names) <= have:
        if have is not None:
            print("certificate is missing", ", ".join(sorted(set(names) - have)), "- making a new one")
        san = ",".join(("IP:" if re.fullmatch(r"[\d.]+", n) else "DNS:") + n for n in names)
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "3650",
                        "-keyout", str(key), "-out", str(cert), "-subj", "/CN=pecron-dashboard",
                        "-addext", f"subjectAltName={san}"], check=True, capture_output=True)
        os.chmod(key, 0o600)
    return str(cert), str(key)


class Fails:
    """Slow down repeated failed logins per client address."""
    def __init__(self):
        self.d, self.lock = {}, threading.Lock()

    def wait_s(self, ip):
        with self.lock:
            n, t = self.d.get(ip, (0, 0))
            if n >= 10 and time.time() - t < 300:
                return None  # locked out for 5 minutes
            return min(n, 5)

    def add(self, ip):
        with self.lock:
            n, _ = self.d.get(ip, (0, 0))
            self.d[ip] = (n + 1, time.time())

    def clear(self, ip):
        with self.lock:
            self.d.pop(ip, None)


class Pending:
    """Logins that passed the password and still need a 2FA code: 5 minutes, 5 tries."""
    def __init__(self):
        self.d, self.lock = {}, threading.Lock()

    def add(self, uid):
        tok = secrets.token_urlsafe(24)
        with self.lock:
            self.prune()
            self.d[tok] = {"uid": uid, "t": time.time(), "tries": 0}
        return tok

    def get(self, tok):
        with self.lock:
            p = self.d.get(str(tok or ""))
            if p and time.time() - p["t"] < 300 and p["tries"] < 5:
                return p
            self.d.pop(str(tok or ""), None)
            return None

    def fail(self, tok):
        with self.lock:
            if tok in self.d:
                self.d[tok]["tries"] += 1

    def done(self, tok):
        with self.lock:
            self.d.pop(tok, None)

    def prune(self):
        t = time.time()
        for k in [k for k, v in self.d.items() if t - v["t"] >= 300]:
            self.d.pop(k, None)


def needs_2fa(db, u):
    """2FA is required for anyone who is an operator or admin on any site."""
    return ("reenroll" in u.keys() and bool(u["reenroll"])) or any(
        r in ("operator", "admin") for r in db.roles(u["id"]).values())


def links_ok(status):
    links = status.get("links") or {}
    return (links.get("ble", {}).get("ok") is True
            and ((status.get("capabilities") or {}).get("rs485") is False
                 or links.get("rs485", {}).get("ok") is True))


def adapter_status(config, status, elapsed):
    """Use the node's freshness decision for this assignment, even between polls."""
    link = (status.get("links") or {}).get("rs485") or {}
    age, packs = None, 0
    if (config["port"] and config.get("generation") == link.get("generation")
            and link.get("age_s") is not None and 0 <= elapsed < 30):
        age = round(link["age_s"] + elapsed, 1)
        packs = sum(1 for p in status.get("packs") or []
                    if p.get("age_s") is not None and p["age_s"] <= 10)
    return dict(port=config["port"], ok=bool(link.get("ok") and packs), age_s=age, packs=packs)


def _nominal_pack_wh(model, addr, reported):
    """Display hint only. A page 03 weight isn't a label or a model number."""
    if type(reported) is not int:
        return None
    if addr != "FF":
        # The 4,900 Wh match is provisional, based on the F5000 host alone.
        return {3650: 3840, 3070: 3072, 4900: 5120}.get(reported)
    if not isinstance(model, str):
        return None
    match = re.fullmatch(r"(?:PECRON[ -]*)?(E3800|F5000)(?:[ -]*LFP)?", model.strip(), re.I)
    if match:
        return {("E3800", 3650): 3840, ("F5000", 4900): 5120}.get((match[1].upper(), reported))
    return None


def adapter_view(config, status, elapsed):
    view = adapter_status(config, status, elapsed)
    if view["ok"] and elapsed < 10:
        view["telemetry"] = {
            p["addr"]: {k: p["bms"].get(k) for k in
                        ("reported_wh", "charging_flag", "counter", "counter_delta", "discharge_ah")}
            for p in status.get("packs") or []
            if isinstance(p.get("bms"), dict) and isinstance(p.get("addr"), str)
            and re.fullmatch(r"FF|0[0-5]", p["addr"]) and p.get("age_s") is not None
            and 0 <= p["age_s"] <= 10 - elapsed}
        unit = status.get("unit")
        model = unit.get("model") if isinstance(unit, dict) else None
        for addr, sample in view["telemetry"].items():
            sample["nominal_wh"] = _nominal_pack_wh(model, addr, sample["reported_wh"])
            if addr != "FF" and sample["nominal_wh"] == 5120:
                sample["nominal_provisional"] = True
    if config.get("saved_ratings"):
        view["saved_ratings"] = config["saved_ratings"]
    if "ratings" in config:
        link = (status.get("links") or {}).get("rs485") or {}
        current = config.get("generation") == link.get("generation") and 0 <= elapsed < 30
        packs = (status.get("packs") or []) if current else []
        addresses = sorted({p["addr"] for p in packs if isinstance(p.get("addr"), str)
                            and re.fullmatch(r"FF|0[0-5]", p["addr"])}, key=lambda a: (a != "FF", a))
        # Use ages at the same poll. The monitor checks live freshness again at commit.
        fresh = {p.get("addr") for p in packs if p.get("age_s") is not None and 0 <= p["age_s"] <= 10}
        counted = set(link.get("counted", ())) if current else set()
        missing = bool(counted - fresh)
        ready = (view["ok"] and elapsed < 10 and "FF" in addresses and len(addresses) == len(packs)
                 and set(addresses) == fresh == counted)
        view["ratings"] = dict(config["ratings"], addresses=addresses, ready=ready, missing_counted=missing)
    return view


def unit_inventory(sites, pollers, roles):
    """Read-only site admin inventory, including older nodes without an identity overlay."""
    result = []
    for sid, site in sites.items():
        if roles.get(sid) != "admin":
            continue
        rows = []
        for u in pollers[sid].units:
            st, info = u.status or {}, u.info()
            unit = st.get("unit") or {}
            groups = []
            if ((st.get("links") or {}).get("nut") or {}).get("enabled"):
                groups = (st.get("thresholds") or {}).get("groups") or (st.get("plan") or {}).get("groups") or []
            rows.append(dict(id=u.id, short_code=info["short_code"], name=info["name"], model=info["model"],
                             reachable=u.reachable, capacity_wh=unit.get("capacity_wh") or (st.get("plan") or {}).get("full_wh"),
                             nut_ids=[f"{info['short_code']}-{g['name']}" for g in groups],
                             legacy_nut_ids=[f"{c}-{g['name']}" for c in unit.get("nut_aliases", []) for g in groups
                                             if f"{c}-{g['name']}" not in unit.get("retired_nut_ids", [])]))
        result.append(dict(location=dict(name=site["name"], code=site.get("code") or sid), units=rows))
    return result


def load_based_points(units, poller, expected=None):
    """Use the monitor's own thresholds, including load adjustments during an outage."""
    rows = []
    for uid, name in units:
        row = dict(id=uid, name=name, plan=None)
        rows.append(row)
        u = poller.unit(uid)
        if not u or not u.reachable or not u.status_t or not 0 <= time.time() - u.status_t < 15:
            continue
        status = u.status or {}
        unit = status.get("unit") or {}
        if unit.get("id") != uid:
            continue
        row["name"] = unit.get("name") or name
        # A save can precede both the safety tick and the next local poll.
        # Compare the inputs, since the live Wh values vary with battery load.
        if expected and uid in expected and status.get("thresholds") != expected[uid]:
            row["pending"] = True
            continue
        plan = status.get("plan") or {}
        if (status.get("grid") or {}).get("present") is None or not plan.get("groups"):
            continue
        row["plan"] = dict(cut_wh=plan["cut_wh"], cut_cell_v=plan.get("cut_cell_v"),
                           restore_min=plan.get("restore_min"),
                           groups=[{k: g.get(k) for k in ("label", "wh", "shutdown_min", "backup_cell_v")}
                                   for g in plan["groups"]])
    return dict(kind="load_based", units=rows)


def main():
    cfg = load_config()
    standalone = cfg.get("standalone") == "yes"
    # The installer sets standalone on the Pi in both Standalone and Hybrid mode.
    admin_role = "Pi admin" if standalone else "Global admin"
    password_min = 12 if standalone else 10
    initial = DATA / "first-login"
    installed = DATA / "configured" / "node.yaml"
    pending_setup = standalone and not installed.exists()
    lookups = None
    points_path = installed.with_name("practice.json")
    if standalone:
        import provision
        import recovery
    if pending_setup:
        lookups = provision.Lookups()
    db = DB(str(DATA / "dashboard.db"))
    stop = threading.Event()
    sites = {s["id"]: s for s in cfg["sites"]}
    identities = provision.Identities(installed, sites["local"]) if standalone and "local" in sites else None
    db.site_ids = list(sites)
    db.netinfo = tsinfo.lookup  # tailnet sign-ins: device, owner, direct public address or relay
    for name in db.promote_full_admins():  # runs once ever: admins of every site become global
        db.audit("system", "user_changed", None, {"user": name, "global_admin": True, "why": "admin on every site"})
        print(f"{name} now has the {admin_role} role", flush=True)
    # node certificates: pinned on first contact, a changed one refused until a global admin trusts it (P1-26)
    nodehttp.PINS = nodehttp.audited_pins(DATA, db, sites.values(), "system")
    pollers = {}
    for s in cfg["sites"]:
        p = SitePoller(s, db, cfg, stop)
        pollers[s["id"]] = p
    links = fleet.Fleet(DATA, db, pollers, standalone, DASH_VERSION["stamp"], stop, cfg["https_port"])
    if standalone and links.recovery.resume_setup:
        links.recovery.finish_restore()
    engine = alerts.Engine(db, sites, pollers, DATA, cfg["public_url"], stop)
    engine.delegated = links.delegated
    recovery_message = {"restoring": True, "error": "Settings saved. The Pi is retrying the remaining steps. "
                        "Local alerts are paused. Reload in a moment. Do not submit again."}

    def start_monitoring():
        if identities:
            try:
                identities.load_location()
            except (OSError, ValueError, KeyError, TypeError, RecursionError):
                print("Location unavailable. Keeping the configured site name.", flush=True)
        if pending_setup:
            engine.begin_setup_wait()
        for poller in pollers.values():
            poller.start()
        engine.start()
        threading.Thread(target=links.run, daemon=True, name="fleet").start()

    def restored():
        # Caller holds the delivery lock. Tests made before restore are obsolete.
        mailer.clear_token()
        pushover.reset_delivery_group()
        engine.last_ok.clear()
        engine.errors.clear()
        engine.next_secret_check = engine.next_quota_check = 0
        row = db.q("SELECT v FROM meta WHERE k='alert_links'", one=True)
        if row:
            engine.link_choice = row[0]
        start_monitoring()

    def retry_restore():
        while not stop.wait(5):
            with engine.lock:
                try:
                    links.recovery.finish_restore()
                except Exception:
                    continue
                restored()
                links.recovery.resume_setup = True
                links.recovery.retrying = False
                return

    def execute_local(request):
        detail = dict(unit=request["id"], action=request["action"])
        try:
            db.audit(request["by"], "local_request", "local", detail)
            if request["action"] == "points":
                if request["role"] != "admin" or time.time() >= request["expires"]:
                    raise provision.Invalid("Admin approval expired.")
                response = dict(ok=True, points=provision.points(points_path, request["values"]))
            else:
                response = identities._command(request)
        except provision.Invalid as exc:
            response = {"error": str(exc)}
        except Exception:
            response = {"error": "Unconfirmed. Check the Pi before retrying."}
        db.audit(request["by"], "local_result", "local", dict(detail, accepted=response.get("ok") is True))
        return response

    if standalone:
        links.execute_local = execute_local
    if not pending_setup:
        start_monitoring()
    fails = Fails()
    nut_reset_lock = threading.Lock()
    nut_reset_fails = Fails()
    pending = Pending()
    tests = {}  # last test time per user and channel
    force_codes = control.ForceCodes()
    codes = {}  # (user id, site) -> (number to type back, expires): one per open power dialog

    def cleanup():  # hourly: drop expired sessions and stale login steps
        while not stop.wait(3600):
            try:
                n = db.purge_sessions(cfg["session_idle_min"] * 60, cfg["session_max_days"] * 86400)
                if lookups:
                    lookups.prune(db)
                with pending.lock:
                    pending.prune()
                if n:
                    print(f"removed {n} expired session(s)", flush=True)
            except Exception as e:
                print("session cleanup failed:", repr(e), flush=True)
    threading.Thread(target=cleanup, daemon=True).start()

    def display_request(handler, user, change=False):
        if not identities or not db.is_global(user["id"]):
            return handler.send(403, {"error": "Pi admin required."})
        if not installed.exists():
            return handler.send(409, {"error": "Complete setup first."})
        try:
            values = handler.body() if change else None
        except (ValueError, TypeError, RecursionError):
            return handler.send(400, {"error": "Invalid display settings."})
        try:
            if change and not isinstance(values, dict):
                return handler.send(400, {"error": "Invalid display settings."})
            view = provision.display(installed, values)
        except provision.Invalid as e:
            return handler.send(400, {"error": str(e)})
        except (OSError, KeyError, TypeError, ValueError, RecursionError):
            return handler.send(500, {"error": "Unable to load or save display settings."})
        if change:
            db.audit(user["username"], "display_changed", "local", values, ip=handler.ip())
        return handler.send(200, view)

    def identity_request(handler, user, change=False):
        if not standalone and not change:
            inventory = unit_inventory(sites, pollers, db.roles(user["id"]))
            if inventory:
                return handler.send(200, {"sites": inventory})
        if not identities or not db.is_global(user["id"]):
            return handler.send(403, {"error": "Pi admin required."})
        if not installed.exists():
            return handler.send(409, {"error": "Complete setup first."})
        body = None
        if change:
            try:
                body = handler.body()
            except (TypeError, ValueError, RecursionError):
                body = None
            if not isinstance(body, dict):
                return handler.send(400, {"error": "Invalid unit configuration request."})
        try:
            view = identities.view(handler.sess["th"], body, connections=True)
        except provision.Invalid as e:
            return handler.send(400, {"error": str(e)})
        except (OSError, TypeError, KeyError, ValueError, RecursionError):
            return handler.send(500, {"error": "Unable to load or save unit configuration."})
        if change and body["action"] == "apply":
            db.audit(user["username"], "unit_configuration_saved", "local", ip=handler.ip())
        p = pollers["local"]
        for row in view["units"]:
            u = p.unit(row["id"])
            status = u.status if u and u.reachable and u.status else {}
            row["ble_mapping"] = provision.mapping_status(installed, row["id"], status)
            links = status.get("links") or {}
            elapsed = time.time() - u.status_t if status and u.status_t else float("inf")
            row["rs485"] = adapter_view(row["rs485"], status, elapsed)
            nut = links.get("nut") or {}
            if nut.get("enabled") and isinstance(nut.get("clients"), dict):
                row["active_nut_ids"] = sorted(nut["clients"])
        view["pending"] = any(not u or not u.reachable or
                              ((u.status or {}).get("unit") or {}).get("identity_revision") != view["revision"]
                              for u in (p.unit(row["id"]) for row in view["units"]))
        return handler.send(200, view)

    class H(BaseHTTPRequestHandler):
        server_version = "pecron-dashboard/0.1"

        def log_message(self, *a):
            pass

        def setup(self):
            self.request.settimeout(15)
            self.request.do_handshake()   # TLS handshake here, in this request's own thread
            super().setup()

        def handle(self):
            try:
                super().handle()
            except (ssl.SSLError, ConnectionError, TimeoutError, OSError):
                pass

        # ---- helpers
        def ip(self):
            peer = self.client_address[0]
            # Tailscale Serve runs inside this container and connects from localhost; it passes the
            # real tailnet address in X-Forwarded-For. Only trusted from localhost (nobody else can
            # connect from there), so LAN clients can't fake it.
            if peer in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
                fwd = (self.headers.get("X-Forwarded-For") or "").split(",")[-1].strip()
                if fwd and re.fullmatch(r"[0-9a-fA-F.:]{2,45}", fwd):
                    return fwd
            return peer

        def send(self, code, body, ctype="application/json", headers=None):
            if isinstance(body, (dict, list)):
                body = json.dumps(body, default=str).encode()
            elif isinstance(body, str):
                body = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Strict-Transport-Security", "max-age=31536000")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def redirect(self, to):
            self.send_response(303)
            self.send_header("Location", to)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def token(self):
            c = SimpleCookie(self.headers.get("Cookie", ""))
            return c[COOKIE].value if COOKIE in c else None

        def user(self):
            u, self.sess = db.session(self.token(), cfg["session_idle_min"] * 60, cfg["session_max_days"] * 86400, self.ip())
            return u

        def blocked(self, user):
            """True when this user must set up 2FA before using anything but their account page."""
            return not user["totp_secret"] and needs_2fa(db, user)

        def start_session(self, u, how):
            tok = db.new_session(u["id"], self.ip(), self.headers.get("User-Agent", ""))
            fails.clear(self.ip())
            db.audit(u["username"], "login", ip=self.ip(), detail={"2fa": how} if how else None)
            return self.send(200, {"ok": True, "setup_2fa": self.blocked(u)}, headers={
                "Set-Cookie": f"{COOKIE}={tok}; Path=/; HttpOnly; Secure; SameSite=Strict; Max-Age={cfg['session_max_days'] * 86400}"})

        def second_factor(self, u, code):
            """Check a 2FA code or a recovery code for this user. Returns 'totp', 'recovery' or None."""
            if not u["totp_secret"]:
                return None
            step = totp.match(u["totp_secret"], code, u["totp_last"])
            if step:
                db.set_totp_last(u["id"], step)
                return "totp"
            if totp.looks_like_recovery(code) and db.use_recovery(u["id"], totp.hash_recovery(code)):
                return "recovery"
            return None

        def sess_list(self, uid):
            cur = self.sess["id"] if self.sess else None
            return [{**x, "current": x["id"] == cur} for x in db.sessions_of(uid)]

        def is_admin(self, user):
            return "admin" in db.roles(user["id"]).values()

        def admin_sites(self, user):
            if db.is_global(user["id"]):
                return set(sites)
            return {s for s, r in db.stored_roles(user["id"]).items() if r == "admin" and s in sites}

        def can_manage(self, user, tid):
            """Password, 2FA, sessions, disable: global admins manage everyone; a site admin manages only
            users whose site access lies entirely within sites they administer (never a global admin)."""
            if tid == user["id"] or db.is_global(user["id"]):
                return True
            if db.is_global(tid):
                return False
            mine = self.admin_sites(user)
            return bool(mine) and {s for s in db.stored_roles(tid) if s in sites} <= mine

        def no_manage(self, target):
            return self.send(403, {"error": f"You cannot manage {target['username']}. Ask a {admin_role} for help."})

        def body(self, limit=100000):
            n = int(self.headers.get("Content-Length") or 0)
            if not 0 <= n <= limit:
                raise ValueError("body too large")
            return json.loads(self.rfile.read(n) or b"{}")

        def role(self, u, site):
            return db.roles(u["id"]).get(site)

        def can(self, u, site, need):
            r = self.role(u, site)
            return r is not None and RANK[r] >= RANK[need]

        def page(self, name):
            return (STATIC / name).read_text(encoding="utf-8").replace("__PNUT_PASSWORD_MIN__", str(password_min))

        def dash_page(self):
            html = (COMMON / "index.html").read_text(encoding="utf-8")
            html = html.replace('href="/static/app.css"', 'href="/static/common/app.css"')
            html = html.replace('<div class="sites">', '<div id="sitePills" style="display:none"><span id="siteName"></span><span id="siteLine"></span><span id="siteDot"></span></div><div class="sites" id="pillsHost">', 1)
            html = html.replace('<div class="user">Local read-only view</div>',
                                '<div class="user" id="userBox"></div>')
            html = html.replace('<script src="/static/units.js"></script><script src="/static/app.js"></script>',
                                '<script src="/static/alerts.js"></script><script src="/static/shell.js"></script>')
            for script in ("battery-data.js", "battery.js"):
                html = html.replace(f'<script src="/static/{script}"></script>', '')
            return html

        # ---- GET
        def do_GET(self):
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            path = u.path
            if standalone and links.recovery.retrying:
                if path.startswith("/api/"):
                    return self.send(503, recovery_message)
                return self.send(503, recovery_message["error"], "text/plain; charset=utf-8")
            try:
                if path == "/login":
                    return self.send(200, self.page("login.html"), "text/html; charset=utf-8")
                if path.startswith("/static/"):
                    base, rel = (COMMON, path[15:]) if path.startswith("/static/common/") else (STATIC, path[8:])
                    f = (base / rel).resolve()
                    if base.resolve() in f.parents and f.is_file():
                        ctype = {"js": "text/javascript", "css": "text/css", "html": "text/html", "png": "image/png"}.get(f.suffix[1:], "application/octet-stream")
                        return self.send(200, f.read_bytes(), ctype)
                    return self.send(404, {"error": "not found"})
                user = self.user()
                if standalone and installed.exists() and not initial.exists():
                    if path == "/api/guest-settings" and user and not self.blocked(user) and db.is_global(user["id"]):
                        return self.send(200, {"network": guest.network(db)})
                    if path in ("/guest", "/api/guest", "/") and guest.allowed(db, self.client_address[0], self.headers):
                        if path == "/api/guest":
                            return self.send(200, guest.summary(pollers["local"].units))
                        if path == "/guest":
                            return self.send(200, self.page("guest.html"), "text/html; charset=utf-8")
                        if not user:
                            return self.redirect("/guest")
                if not user:
                    if path.startswith("/api/"):
                        return self.send(401, {"error": "login required"})
                    return self.redirect("/login?admin=1" if standalone and path == "/admin" else "/login")
                if standalone and initial.exists():
                    if path.startswith("/api/"):
                        return self.send(403, {"error": "Change the installation password first."})
                    if path != "/setup" or q.get("password") != "1":
                        return self.redirect("/setup?password=1")
                    return self.send(200, (HERE / "setup.html").read_bytes(), "text/html; charset=utf-8")
                if path == "/account":
                    return self.send(200, self.page("account.html"), "text/html; charset=utf-8")
                if self.blocked(user) and path not in ("/api/me", "/api/me/sessions"):
                    if path.startswith("/api/"):
                        return self.send(403, {"error": "set up two-factor sign-in first (Account page)"})
                    return self.redirect("/account?admin=1" if standalone and path == "/admin" else "/account")
                if standalone and path == "/setup" and installed.exists():
                    if links.recovery.resume_setup and db.is_global(user["id"]):
                        active = mailer.load(DATA) or pushover.load(DATA) or channels.hook(DATA)
                        history = "&history=1" if db.q("SELECT 1 FROM meta WHERE k='restored_history'", one=True) else ""
                        return self.redirect("/admin?mode=standalone&restored=" + ("1" if active else "quiet") + history + "#fleet")
                    return self.redirect("/")
                if (standalone and path in ("/", "/setup") and not installed.exists()
                        and db.is_global(user["id"])):
                    if path != "/setup" or q:
                        return self.redirect("/setup")
                    return self.send(200, (HERE / "setup.html").read_bytes(), "text/html; charset=utf-8")
                if path == "/":
                    return self.send(200, self.dash_page(), "text/html; charset=utf-8")
                if path == "/admin":
                    if standalone and q.get("restored") in ("1", "quiet") and db.is_global(user["id"]):
                        links.recovery.resume_setup = False
                    return self.send(200, self.page("admin.html"), "text/html; charset=utf-8")
                if path == "/api/notifications":
                    return self.notifications(user)
                if path == "/api/setup/display":
                    return display_request(self, user)
                if path == "/api/setup/identity":
                    return identity_request(self, user)
                if path == "/api/setup/dynamic":
                    if not standalone or not db.is_global(user["id"]):
                        return self.send(403, {"error": "Pi admin required."})
                    try:
                        return self.send(200, provision.dynamic(points_path))
                    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
                        return self.send(500, {"error": "Unable to read dynamic settings."})
                if path == "/api/setup/points":
                    if not standalone or not db.is_global(user["id"]):
                        return self.send(403, {"error": "Pi admin required."})
                    kind, units = provision.point_source(points_path)
                    if not kind:
                        return self.send(404, {"error": "Shutdown groups are unavailable."})
                    try:
                        if kind == "load_based":
                            cfg = json.loads(installed.read_text(encoding="utf8"))
                            expected = {u["id"]: u["thresholds"] for u in cfg["units"] if u.get("calibrated")}
                            points = load_based_points(units, pollers["local"], expected)
                        else:
                            points = provision.points(points_path)
                        if points.get("mode") == "dynamic":
                            cfg = json.loads(installed.read_text(encoding="utf8"))
                            units = [(u["id"], u["name"]) for u in cfg["units"]]
                            template = dict(capacity_wh=points["capacity_wh"], configured=False,
                                            reserve_wh=None, full_load_w=None, margin_pct=points["margin_pct"],
                                            groups=[dict(name=g["name"], label=g["label"], wh=None, shutdown_min=None)
                                                    for g in points["groups"]])
                            thresholds = provision.practice.stored_thresholds(
                                cfg["thresholds"]["groups"], points["capacity_wh"], points,
                                cells=all(u["rs485"]["enabled"] for u in cfg["units"]))
                            expected = {uid: thresholds for uid, _ in units}
                            points = dict(load_based_points(units, pollers["local"], expected), fixed_template=template)
                    except (OSError, ValueError, KeyError, TypeError, AttributeError, provision.Invalid, RecursionError):
                        return self.send(500, {"error": "Unable to read shutdown points."})
                    return self.send(200, points)
                if path == "/api/me":
                    roles = db.roles(user["id"])
                    return self.send(200, {"username": user["username"], "roles": roles,
                                           "is_admin": "admin" in roles.values(), "global_admin": db.is_global(user["id"]),
                                           "unit_config": bool(identities and db.is_global(user["id"]) and installed.exists()),
                                           "unit_inventory": not standalone and "admin" in roles.values(),
                                           "nut_points": standalone and db.is_global(user["id"]) and bool(provision.point_source(points_path)[0]),
                                           "twofa": bool(user["totp_secret"]), "twofa_required": needs_2fa(db, user),
                                           "setup_2fa": self.blocked(user), "recovery_left": db.recovery_left(user["id"]),
                                           "sites": {k: v["name"] for k, v in sites.items()},
                                           "email_required": bool(mailer.load(DATA)),
                                           "email": user["email"], "alerts": {s: db.alerts_on(user["id"], s) for s in roles},
                                           "version": DASH_VERSION["stamp"], "page": PAGE_VERSION.current()})
                if path == "/api/me/sessions":
                    return self.send(200, self.sess_list(user["id"]))
                if path == "/api/alerts":
                    return self.send(200, self.alerts_view(user))
                if path == "/api/notify":
                    return self.notify_view(user)
                m = re.fullmatch(r"/api/users/(\d+)/sessions", path)
                if m:
                    if not self.is_admin(user) or not self.can_manage(user, int(m.group(1))):
                        return self.send(403, {"error": "not a user you manage"})
                    return self.send(200, self.sess_list(int(m.group(1))))
                if path == "/api/sites":
                    roles = db.roles(user["id"])
                    out = []
                    for sid, s in sites.items():
                        if sid not in roles:
                            continue
                        p = pollers[sid]
                        st = p.status or {}
                        us = []
                        for u in p.units:
                            ust = u.status or {}
                            us.append({**u.info(), "reachable": u.reachable, "reported": u.status_t is not None,
                                       "mode": ust.get("mode"),
                                       "grid": (ust.get("grid") or {}).get("present"),
                                       "load_w": (ust.get("power") or {}).get("load_w"),
                                       "links_ok": links_ok(ust)})
                        loads = [x["load_w"] for x in us if isinstance(x["load_w"], (int, float))]
                        grids = [x["grid"] for x in us]
                        out.append({"id": sid, "name": s["name"], "unit": (st.get("unit") or {}).get("name"), "role": roles[sid], "reachable": p.reachable,
                                    "age_s": round(time.time() - p.status_t, 1) if p.status_t else None,
                                    "mode": "on_battery" if any(x["mode"] == "on_battery" for x in us) else st.get("mode"),
                                    "grid": False if False in grids else (True if grids and all(grids) else None),
                                    "load_w": sum(loads) if loads else None,
                                    "batt_v": (st.get("battery") or {}).get("v"),
                                    "links_ok": p.reachable and all(x["links_ok"] and x["reachable"] for x in us),
                                    "units": us, "nodes": [n.url for n in p.nodes], "clash": p.clash})
                    return self.send(200, out)
                if path == "/api/audit":
                    if "admin" not in db.roles(user["id"]).values():
                        return self.send(403, {"error": "admin only"})
                    limit = int(q.get("limit", 500))
                    if db.is_global(user["id"]):
                        return self.send(200, db.audit_rows(limit))
                    # site admins: entries for their sites, and account entries by or about users they manage
                    mine = self.admin_sites(user)
                    names = {u["username"] for u in db.users() if self.can_manage(user, u["id"])}
                    def visible(x):
                        if x["site"]:
                            return x["site"] in mine
                        if x["username"] in names:
                            return True
                        try:
                            d = json.loads(x["detail"] or "null")
                        except ValueError:
                            d = None
                        return isinstance(d, dict) and d.get("user") in names
                    return self.send(200, [x for x in db.audit_rows(min(limit * 10, 20000)) if visible(x)][:limit])
                if path == "/api/users":
                    if "admin" not in db.roles(user["id"]).values():
                        return self.send(403, {"error": "admin only"})
                    mine, glob = self.admin_sites(user), db.is_global(user["id"])
                    out = []
                    for x in db.users():
                        own = {k for k in x["stored_roles"] if k in sites}
                        if glob or x["id"] == user["id"] or x["global_admin"] or not own or own & mine:
                            x["manage"] = self.can_manage(user, x["id"])
                            if not glob:  # only show roles on sites this admin runs
                                x["roles"] = {k: v for k, v in x["roles"].items() if k in mine}
                                x["alerts"] = {k: v for k, v in x["alerts"].items() if k in mine}
                                x["other_sites"] = len(own - mine)
                            x.pop("stored_roles", None)
                            out.append(x)
                    return self.send(200, {"users": out, "me_global": glob, "local_pi": standalone,
                                           "sites": [{"id": k, "name": v["name"]} for k, v in sites.items() if k in mine]})
                m = re.fullmatch(r"/api/sites/([\w-]+)(?:/units/(\w+))?/v1/(charge-events|\w+(?:\.png)?)", path)
                if m:
                    sid, uid, what = m.groups()
                    if sid not in sites or not self.can(user, sid, "viewer"):
                        return self.send(403, {"error": "no access to this site"})
                    return self.site_get(sid, what, q, user, uid)
                return self.send(404, {"error": "not found"})
            except Exception as e:
                return self.send(500, {"error": repr(e)})

        def alerts_view(self, user):
            """Everything the banner, tab and pop-ups need, for the sites this user can see."""
            now = time.time()
            roles = db.roles(user["id"])
            out = []
            initializing = pending_setup and "local" in roles and engine.initializing()
            for inc in db.recent_incidents(now - 1800):
                sid = inc["site"]
                if sid not in roles or sid not in sites:
                    continue
                state = "back" if inc["ended_t"] else "acked" if inc["acked_t"] else "alert" if inc["alerted_t"] else "pending"
                if state == "back" and (not inc["alerted_t"] or inc["stats"].get("quiet")):
                    continue
                p = pollers[sid]
                kind, _, kuid = inc["kind"].partition(":")
                if initializing and sid == "local" and state == "pending" and (
                        kind == "node" or (kind == "safety" and inc["stats"].get("awaiting_readings"))):
                    continue
                if kind in ("power", "acon"):   # manual power actions: the job is the detail, not a unit
                    out.append({"id": inc["id"], "site": sid, "name": sites[sid]["name"], "kind": kind,
                                "state": "notice" if kind == "power" else state, "job": inc["stats"].get("job"),
                                "off": inc["stats"].get("off"), "started_t": inc["started_t"], "alerted_t": inc["alerted_t"],
                                "acked_t": inc["acked_t"], "acked_by": inc["acked_by"], "ack_via": inc["ack_via"],
                                "ended_t": inc["ended_t"], "next_po_t": (inc["last_po"] + db.alert_settings(sid)["po_min"] * 60)
                                if inc["receipt"] and state == "alert" else None,
                                "can_ack": RANK.get(roles[sid], -1) >= RANK["operator"], "can_mute": False,
                                "can_act": RANK.get(roles[sid], -1) >= RANK["operator"]})
                    continue
                ku = p.unit(kuid) if kuid and kind != "battery" else None
                st = (ku.status if ku else p.status) or {}
                multi = len(p.units) > 1
                code = alerts.display_code(ku) if ku else kuid
                name = sites[sid]["name"] + (f" · {code}" if kuid and (multi or kind == "battery") else "")
                if kind == "node" and inc["stats"].get("silent"):
                    name += " · " + ", ".join(inc["stats"]["silent"])
                if kind == "float":
                    live = alerts.float_snapshot(st) if (ku or p).reachable and not inc["ended_t"] else inc["stats"].get("last") or {}
                elif kind == "battery" and multi:
                    live = inc["stats"].get("last") or {}
                else:
                    live = alerts.snapshot(st) if kind == "battery" and p.reachable else inc["stats"].get("last") or {}
                set_ = db.alert_settings(sid)
                s = inc["stats"]
                out.append({"id": inc["id"], "site": sid, "name": name,
                            "unit": None if multi and not kuid else (st.get("unit") or {}).get("name"),
                            "kind": kind, "units": inc["stats"].get("units") if kind == "battery" and multi else None, "state": state, "started_t": inc["started_t"], "alerted_t": inc["alerted_t"],
                            "acked_t": inc["acked_t"], "acked_by": inc["acked_by"], "ack_via": inc["ack_via"], "ended_t": inc["ended_t"],
                            "after_s": set_["after_s"] if kind == "battery" else ((alerts.SAFETY_CRIT_S if s.get("on_batt") else alerts.SAFETY_WARN_S)
                                                                                         if kind == "safety" else alerts.NODE_SILENT_S),
                            "next_po_t": (inc["last_po"] + set_["po_min"] * 60) if inc["receipt"] and state == "alert" else None,
                            "live": live, "min_est": s.get("min_est"), "min_cell": s.get("min_cell"),
                            "min_charge": s.get("min_charge"), "min_source": s.get("min_source"),
                            "has_cells": s.get("has_cells"),
                            "can_ack": RANK.get(roles[sid], -1) >= RANK["operator"] and (kind not in ("float", "safety") or bool(s.get("crit_t"))),
                            "can_mute": RANK.get(roles[sid], -1) >= RANK["operator"],
                            **({"level": s.get("level"), "crit": bool(s.get("crit_t")), "crit_t": s.get("crit_t"), "warned_t": s.get("warned_t"),
                                "warn_pct": s.get("warn_pct"), "start_pct": s.get("start_pct"), "first_soc": s.get("first_soc"),
                                "min_soc": s.get("min_soc")} if kind == "float" else {}),
                            **({"crit": bool(s.get("crit_t")), "crit_t": s.get("crit_t"), "what": s.get("what") or [],
                                "grid": s.get("grid"), "on_batt": s.get("on_batt"), "batt_t": s.get("batt_t")} if kind == "safety" else {}),
                            **({"rec": s.get("rec") or {}, "ac_unit": s.get("unit"), "grid_ok_since": s.get("grid_ok_since"),
                                "can_act": RANK.get(roles[sid], -1) >= RANK["operator"]} if kind in ("acrestore", "accut") else {})})
                if kind == "battery":   # hosts bypass in force: shown in the on-battery banner
                    sk = []
                    for x in p.units:
                        xs = x.status or {}
                        k = (xs.get("shutdown") or {}).get("skip")
                        if k and k.get("active"):
                            gs = (xs.get("plan") or {}).get("groups") or []
                            sk.append({"unit": x.id if multi else None, "by": k.get("by"),
                                       "label": gs[0].get("label") if gs else k.get("group"),
                                       "at_wh": gs[1].get("wh") if len(gs) > 1 else None})
                    out[-1]["skips"] = sk
            jobs, seen = [], set()   # power actions running now, or finished fine in the last 30 min
            for sid in sites:
                if sid not in roles:
                    continue
                for u in pollers[sid].units:
                    j = (u.status or {}).get("ac_job")
                    if not isinstance(j, dict) or j.get("id") in seen:
                        continue
                    seen.add(j["id"])
                    if j.get("ended") and (j.get("result") != "ok" or
                                           now - (j.get("ended_t") or 0) > 1800):
                        continue
                    acs = {x.id: ((x.status or {}).get("switches") or {}).get("ac") for x in pollers[sid].units if x.id in j.get("units", [])}
                    jobs.append({"site": sid, "name": sites[sid]["name"], "job": j, "ac": acs,
                                 "can_act": RANK.get(roles[sid], -1) >= RANK["operator"],
                                 "can_force": sid in self.admin_sites(user),
                                 "node_time": (u.status or {}).get("time")})
            mutes = []
            for sid in sites:
                m = db.mute(sid) if sid in roles else None
                if m:
                    mutes.append({"site": sid, "name": sites[sid]["name"], "until": m["until"], "note": m["note"], "by": m["username"],
                                  "can_end": RANK.get(roles[sid], -1) >= RANK["operator"]})
            warnings = []
            mine = self.admin_sites(user)
            if mine:
                seen = set()
                for e in reversed(engine.errors):
                    if now - e["t"] > 3600 or e["channel"] in seen or (e["site"] and e["site"] not in mine) \
                            or engine.last_ok.get(e["channel"], 0) > e["t"]:
                        continue
                    seen.add(e["channel"])
                    warnings.append(f"Alert {e['channel']} failed at {alerts.hm(e['t'])}"
                                    f"{' (' + sites[e['site']]['name'] + ')' if e['site'] in sites else ''}: {e['text']}")
            if db.is_global(user["id"]):
                email_on = bool(mailer.load(DATA))
                if not pushover.load(DATA) and not channels.hook(DATA):
                    missing = [sid for sid in sites if not email_on or not db.recipients(sid)]
                    if missing:
                        warnings.append("Dashboard only. No external alert destination for "
                                        + ", ".join(sites[sid]["name"] for sid in missing)
                                        + ". Configure notifications in Admin.")
                left = engine.secret_days_left()
                if left is not None and left <= 30:
                    warnings.append("The email client secret has expired: alert emails stop working until it's renewed in Admin notification settings."
                                    if left < 0 else f"The email client secret expires in {left} day{'s' if left != 1 else ''}: "
                                    "create a new one in Entra and save it in Admin notification settings.")
            certs, changed, glob = [], nodehttp.PINS.view(), db.is_global(user["id"])
            for sid in sites:
                if sid not in roles:
                    continue
                for n in pollers[sid].nodes:
                    if getattr(n, "paired", False) is True:
                        continue
                    c = changed.get(nodehttp.hostport(n.url))
                    if c:
                        certs.append({"site": sid, "name": sites[sid]["name"], "node": nodehttp.hostport(n.url),
                                      "pinned": nodehttp.fp_colons(c["pinned"]) if c["pinned"] else "(the saved pin is missing)",
                                      "seen": nodehttp.fp_colons(c["seen"]),
                                      "pinned_at": nodehttp.when(c.get("pinned_t")), "can_trust": glob})
            if nodehttp.PINS.broken:   # fail closed: every node refused until the pin file is fixed (Astra round 3 H-G)
                warnings.append(f"Node certificate pins can't be read, so no Pi is contacted: {nodehttp.PINS.broken}")
            return {"now": now, "incidents": out, "mutes": mutes, "warnings": warnings, "jobs": jobs, "certs": certs,
                    "initializing": initializing}

        def notifications(self, user, change=False):
            # Applies to this dashboard only. No status or configuration calls to a monitored Pi.
            if not db.is_global(user["id"]):
                return self.send(403, {"error": f"{admin_role} required."})
            paths = {"email": mailer.path(DATA), "pushover": pushover.path(DATA), "webhook": DATA / "webhook.json"}
            try:
                b = self.body() if change else {}
                channels.require(isinstance(b, dict), "Expected notification settings.")
                with engine.lock:
                    email = user["email"] or ""
                    if change:
                        action, channel = b.get("action"), b.get("channel")
                        if action == "recipient":
                            email = channels.field(b, "email")
                            channels.require(valid_email(email) or (not email and not mailer.load(DATA)),
                                             "Enter a valid recipient email address.")
                            db.set_email(user["id"], email)
                            db.audit(user["username"], "email_changed", ip=self.ip())
                        elif action == "links":
                            if engine.set_links(b):
                                db.audit(user["username"], "alert_links_changed", None,
                                         {"mode": channels.field(b, "mode")}, self.ip())
                        elif channel not in paths:
                            return self.send(400, {"error": "Unknown channel."})
                        elif action == "save":
                            old = channels.read(paths[channel])
                            new = channels.updated(channel, b, old)
                            if new != old:
                                if channel == "pushover" and db.pushover_in_use(time.time()):
                                    return self.send(409, {"error": "Acknowledge active Pushover alerts before changing delivery."})
                                channels.write(paths[channel], new)
                                engine.last_ok.pop(channel, None)
                                for e in list(engine.errors):
                                    if e["channel"] == channel:
                                        engine.errors.remove(e)
                                if channel == "email":
                                    mailer.clear_token()
                                    engine.next_secret_check = 0
                                elif channel == "pushover":
                                    pushover.reset_delivery_group()
                                    engine.next_quota_check = 0
                                db.audit(user["username"], "notification_changed", None, {"channel": channel}, self.ip())
                        elif action in ("test", "test_fallback"):
                            fallback = action == "test_fallback"
                            to = channels.field(b, "to") or email
                            if fallback:
                                # A normal-priority delivery check. Never create an incident or
                                # force a handoff, and never expand a test to a mailing list.
                                if not standalone or channel not in ("email", "pushover"):
                                    return self.send(400, {"error": "Use a Hybrid Pi with email or Pushover."})
                                with db.lock:
                                    row = db.hybrid_recipients()
                                    people = db.recipients("local")
                                    if (not row or engine.delegated() or db.mute("local") or
                                            len(people) != 1 or json.loads(row[1]) != [people[0][1]] or
                                            people[0][1].casefold() != channels.field(b, "to").casefold()):
                                        return self.send(409, {"error": "Check fallback status and the synced recipient."})
                            if channel == "email":
                                channels.require(mailer.load(DATA), "Set up email before testing.")
                                channels.require(valid_email(to), "Enter a test recipient email address.")
                            elif channel == "pushover":
                                channels.require(pushover.load(DATA), "Set up Pushover before testing.")
                            elif channel == "webhook":
                                channels.require(channels.hook(DATA), "Set up the webhook before testing.")
                            key = (user["id"], channel)
                            if time.time() - tests.get(key, 0) < 20:
                                return self.send(429, {"error": "Wait 20 seconds between tests of this channel."})
                            tests[key] = time.time()
                            title = "Pecron NUT fallback test" if fallback else "Pecron NUT test"
                            text = "Test notification from this dashboard. No power event occurred."
                            if channel == "email":
                                ok = engine.email(None, title, text + engine.link_lines(None, "Dashboard"),
                                                  to=people if fallback else [(user["username"], to)])
                            elif channel == "pushover":
                                ok = engine.push(None, title, text) is not False
                            else:
                                ok = engine.webhook(None, "test", title, text)
                            db.audit(user["username"], "alert_test", None, {"channel": channel, "ok": bool(ok),
                                                                         "fallback": fallback}, self.ip())
                            if not ok:
                                return self.send(502, {"error": "Test failed. Check saved settings and delivery status."})
                        else:
                            return self.send(400, {"error": "Unknown notification action."})
                    active = {"email": mailer.load(DATA), "pushover": pushover.load(DATA), "webhook": channels.hook(DATA)}
                    result = {k: channels.public_view(k, channels.read(path), active[k], engine)
                              for k, path in paths.items()}
                    result.update(standalone=standalone, recipient=email, links=engine.link_settings(),
                                  alerts_delegated=engine.delegated(),
                                  hybrid_recipients=bool(standalone and db.hybrid_recipients()),
                                  email_required=bool(active["email"]),
                                  recipients=len({a.lower() for sid in sites for _, a in db.recipients(sid)}))
            except channels.Invalid as e:
                return self.send(400, {"error": str(e)})
            except (ValueError, TypeError):
                return self.send(400, {"error": "Check your notification settings."})
            except Exception:
                return self.send(500, {"error": "Unable to process notification settings. Reload and check the saved status."})
            return self.send(200, result)

        def notify_view(self, user):
            mine = self.admin_sites(user)
            if not mine:
                return self.send(403, {"error": "admin only"})
            out = {"sites": [], "channels": None}
            for sid in sites:
                if sid not in mine:
                    continue
                m = db.mute(sid)
                out["sites"].append({"id": sid, "name": sites[sid]["name"], **db.alert_settings(sid),
                                     "recipients": len(db.recipients(sid)),
                                     "mute": {"until": m["until"], "note": m["note"], "by": m["username"]} if m else None})
            if db.is_global(user["id"]):
                mc, pc = mailer.load(DATA), pushover.load(DATA)
                last_err = {}
                for e in engine.errors:
                    last_err[e["channel"]] = e
                out["channels"] = {
                    "email": {"set": bool(mc), "sender": mc and mc["sender"], "secret_expires": mc and mc.get("secret_expires"),
                              "days_left": engine.secret_days_left(), "last_ok": engine.last_ok.get("email"),
                              "error": last_err.get("email")},
                    "pushover": {"set": bool(pc), "group": "set" if pc else None, "quota": dict(pushover.quota),
                                 "last_ok": engine.last_ok.get("pushover"), "error": last_err.get("pushover")},
                    "public_url": engine.base_url(),
                    "public_url_auto": engine.link_choice == "auto" and not cfg["public_url"]}
            return self.send(200, out)

        def site_get(self, sid, what, q, user, uid=None):
            p = pollers[sid]
            u = p.unit(uid)
            if uid and not u:
                return self.send(404, {"error": "unknown unit"})
            if not u:
                return self.send(503, {"error": "no data from this node yet", "detail": p.error})
            key = p.key(u)
            if what == "status":
                if not u.status:
                    return self.send(503, {"error": "no data from this node yet", "detail": u.error})
                st = dict(u.status)
                st["site"] = dict(st.get("site", {}), id=sid, name=sites[sid]["name"])
                st["unit"] = dict(st.get("unit") or {}, id=u.id, pair=u.meta.get("pair"), paired_with=u.meta.get("paired_with") or [])
                st["dash"] = {"reachable": u.reachable, "age_s": round(time.time() - u.status_t, 1),
                              "error": u.error, "last_sync": u.last_sync, "role": self.role(user, sid), "node": u.node.url}
                if not standalone:
                    st["dash"].update(fleet.admin_link(u, st["dash"]["role"], time.time()))
                return self.send(200, st)
            if what == "battery":
                return self.send(*db.battery.read(q, key))
            if what == "history":
                fields = q["fields"].split(",")[:200] if q.get("fields") else None
                try:
                    step = max(1, min(1440, int(q.get("step", 1))))
                except (TypeError, ValueError):
                    step = 1
                try:
                    hours = max(0, min(24 * 31, float(q.get("hours", 24))))
                except (TypeError, ValueError):
                    hours = 24
                return self.send(200, db.minutes(key, hours, fields, step,
                                                 rollup=q.get("rollup") == "1"))
            if what == "charge-events":
                try:
                    hours = max(1, min(24 * 31, int(q.get("hours", 24))))
                except (TypeError, ValueError):
                    hours = 24
                return self.send(200, db.charge_events(key, hours))
            if what == "events":
                return self.send(200, db.events(key, int(q.get("limit", 300))))
            if what == "spread":
                days = int(q.get("days", 30))
                packs = [x["name"] for x in (u.status or {}).get("packs", []) if x.get("cells")]
                lim = {k: float(cfg.get("spread_" + k, d)) for k, d in (("rest_max_a", 1.0), ("flat_max_v", 3.37), ("top_min_v", 3.50))}
                rows = db.minutes(key, days * 24, spreadstats.fields_for(packs), 1)
                return self.send(200, {**lim, "packs": packs,
                                       "days": spreadstats.resting_daily(rows, packs, **lim)})
            if what == "daily":
                return self.send(200, db.daily(key, int(q.get("days", 30))))
            if what == "summary":
                return self.send(200, db.summary(key, int(q.get("days", cfg["summary_days"]))))
            if what in ("epaper.png", "epaper"):
                if getattr(u.node, "paired", False) is True:
                    return self.send(404, {"error": "display unavailable"})
                try:
                    result = p.epaper(u, png=what == "epaper.png")
                except HTTPError as e:
                    e.close()
                    if e.code == 404:
                        return self.send(404, {"error": "display unavailable"})
                    return self.send(503, {"error": "display request failed"})
                except Exception:
                    return self.send(503, {"error": "node unreachable"})
                return self.send(200, result, "image/png") if what == "epaper.png" else self.send(200, result)
            return self.send(404, {"error": "not found"})

        # ---- POST
        def do_POST(self):
            if standalone and links.recovery.retrying:
                return self.send(503, recovery_message)
            path = urlparse(self.path).path
            if self.headers.get("X-PNUT") != "1":
                return self.send(400, {"error": "missing request header"})
            try:
                if path == "/api/fleet/report":
                    if standalone:
                        return self.send(404, {"error": "Unavailable."})
                    try:
                        # Use the TCP peer, never a forwarded header or a URL supplied by the Pi.
                        response = links.receive(self.body(fleet.MAX_REPORT), report_ip=self.client_address[0])
                    except Exception:
                        return self.send(403, {"error": "Report rejected."})
                    return self.send(200, response)
                if path == "/api/login":
                    w = fails.wait_s(self.ip())
                    if w is None:
                        return self.send(429, {"error": "too many failed logins; try again in 5 minutes"})
                    time.sleep(w)
                    b = self.body()
                    u = db.user(username=str(b.get("username", "")).strip())
                    if not u or u["disabled"] or not check_pw(str(b.get("password", "")), u["pw"]):
                        fails.add(self.ip())
                        db.audit(str(b.get("username", ""))[:64], "login_failed", ip=self.ip())
                        return self.send(401, {"error": "wrong username or password"})
                    if u["totp_secret"]:
                        return self.send(200, {"need_code": True, "pending": pending.add(u["id"])})
                    return self.start_session(u, None)
                if path == "/api/login/code":
                    w = fails.wait_s(self.ip())
                    if w is None:
                        return self.send(429, {"error": "too many failed logins; try again in 5 minutes"})
                    time.sleep(w)
                    b = self.body()
                    pt = str(b.get("pending", ""))
                    p = pending.get(pt)
                    if not p:
                        return self.send(401, {"error": "sign-in timed out; enter your password again", "restart": True})
                    u = db.user(uid=p["uid"])
                    if not u or u["disabled"]:
                        pending.done(pt)
                        return self.send(401, {"error": "sign-in failed", "restart": True})
                    how = self.second_factor(u, b.get("code", ""))
                    if not how:
                        pending.fail(pt)
                        fails.add(self.ip())
                        db.audit(u["username"], "login_failed", detail={"step": "2fa"}, ip=self.ip())
                        return self.send(401, {"error": "wrong code"})
                    pending.done(pt)
                    if how == "recovery":
                        db.audit(u["username"], "recovery_code_used", detail={"left": db.recovery_left(u["id"])}, ip=self.ip())
                    return self.start_session(u, how)
                user = self.user()
                if not user:
                    return self.send(401, {"error": "login required"})
                first = standalone and initial.exists()
                if first and path not in ("/api/logout", "/api/me/password"):
                    return self.send(403, {"error": "Change the installation password first."})
                if self.blocked(user) and path not in ("/api/logout", "/api/me/password", "/api/me/2fa/start",
                                                       "/api/me/2fa/confirm", "/api/me/email") and not path.startswith("/api/me/sessions"):
                    return self.send(403, {"error": "set up two-factor sign-in first (Account page)"})
                if path == "/api/guest-settings":
                    if not standalone or not installed.exists() or not db.is_global(user["id"]):
                        return self.send(403, {"error": "Pi admin required."})
                    try:
                        net = guest.validate(self.body().get("network"))
                    except (ValueError, AttributeError):
                        return self.send(400, {"error": "Use a private IPv4 network in CIDR notation."})
                    db.x("INSERT OR REPLACE INTO meta(k,v) VALUES('guest_network',?)", (net,))
                    db.audit(user["username"], "guest_access_changed", "local", {"enabled": bool(net)}, self.ip())
                    return self.send(200, {"network": net, "ok": True})
                if path == "/api/fleet":
                    if not db.is_global(user["id"]):
                        return self.send(403, {"error": f"{admin_role} required."})
                    try:
                        # Only an authenticated global admin on an unconfigured
                        # Pi can submit a large replacement archive.
                        b = self.body(recovery.LIMIT + 65536 if standalone and not installed.exists() else 650000)
                        action = b["action"]
                        if standalone and action == "restore":
                            with engine.lock:
                                try:
                                    result = links.admin(b, self.sess["th"], lookups)
                                except recovery.RestorePending:
                                    links.recovery.retrying = True
                                    threading.Thread(target=retry_restore, daemon=True, name="restore").start()
                                    return self.send(503, recovery_message)
                                restored()
                        else:
                            result = links.admin(b, self.sess["th"], lookups, actor=user["id"])
                    except fleet.Invalid as e:
                        return self.send(400, {"error": str(e)})
                    except Exception:
                        return self.send(400, {"error": "Check the files, settings and access. Reopen review if it expired."})
                    if action != "view":
                        db.audit(user["username"], "fleet_" + action, ip=self.ip())
                    return self.send(200, result)
                if path == "/api/notifications":
                    return self.notifications(user, change=True)
                if path == "/api/setup/display":
                    return display_request(self, user, change=True)
                if path == "/api/setup/ble-map":
                    if not identities or not db.is_global(user["id"]):
                        return self.send(403, {"error": "Pi admin required."})
                    if not installed.exists():
                        return self.send(409, {"error": "Complete setup first."})
                    try:
                        provision.refresh_switches(installed, self.body())
                    except provision.Invalid as e:
                        return self.send(400, {"error": str(e)})
                    except Exception:
                        return self.send(400, {"error": "Unable to refresh the Bluetooth switch map."})
                    db.audit(user["username"], "bluetooth_mapping_refreshed", "local", ip=self.ip())
                    return self.send(200, {"ok": True})
                if path == "/api/setup/identity":
                    return identity_request(self, user, change=True)
                if path == "/api/setup/nut-password":
                    if not identities or not db.is_global(user["id"]):
                        return self.send(403, {"error": "Pi admin required."})
                    if not installed.exists():
                        return self.send(409, {"error": "Complete setup first."})
                    try:
                        body = self.body(4096)
                    except (ValueError, TypeError, RecursionError):
                        return self.send(400, {"error": "Invalid password request."})
                    if (not isinstance(body, dict) or set(body) != {"admin_password", "password", "acknowledge"}
                            or body["acknowledge"] is not True or not isinstance(body["admin_password"], str)):
                        return self.send(400, {"error": "Confirm the monitor password reset."})
                    if not nut_reset_lock.acquire(blocking=False):
                        return self.send(409, {"error": "Another password reset is in progress."})
                    try:
                        uid = user["id"]
                        delay = nut_reset_fails.wait_s(uid)
                        if delay is None:
                            return self.send(429, {"error": "Too many failed attempts. Try again in five minutes."})
                        time.sleep(delay)
                        # The session, permissions or password may have changed during backoff.
                        user = self.user()
                        if not user or user["id"] != uid:
                            return self.send(401, {"error": "Sign in again."})
                        if self.blocked(user) or not db.is_global(uid):
                            return self.send(403, {"error": "Pi admin required."})
                        if not check_pw(body["admin_password"], user["pw"]):
                            nut_reset_fails.add(uid)
                            db.audit(user["username"], "nut_password_reset_denied", "local", ip=self.ip())
                            return self.send(403, {"error": "Current admin password is wrong."})
                        nut_reset_fails.clear(uid)
                        if body["password"] == body["admin_password"]:
                            return self.send(400, {"error": "Choose a different password from your admin password."})
                        identities.reset_monitor(body["password"])
                        db.audit(user["username"], "nut_password_reset", "local", ip=self.ip())
                    except provision.Invalid as exc:
                        return self.send(400, {"error": str(exc)})
                    except Exception:
                        return self.send(503, {"error": "Reset could not be confirmed. Check monitoring before retrying."})
                    finally:
                        nut_reset_lock.release()
                    return self.send(200, {"ok": True})
                if path in ("/api/setup/rs485", "/api/setup/retire", "/api/setup/ratings", "/api/setup/calibration"):
                    if not identities or not db.is_global(user["id"]):
                        return self.send(403, {"error": "Pi admin required."})
                    if not installed.exists():
                        return self.send(409, {"error": "Complete setup first."})
                    retire = path == "/api/setup/retire"
                    ratings = path == "/api/setup/ratings"
                    try:
                        body = self.body()
                        if path == "/api/setup/calibration":
                            result = identities.calibration(body)
                            if body["action"] != "status":
                                db.audit(user["username"], "calibration_" + body["action"], "local",
                                         {"unit": body["id"]}, ip=self.ip())
                            return self.send(200, result)
                        result = identities.manage(self.sess["th"], body, retire=retire, ratings=ratings)
                    except provision.Invalid as e:
                        return self.send(400, {"error": str(e)})
                    except (OSError, ValueError, TypeError, KeyError, RecursionError):
                        return self.send(503, {"error": "Check that monitoring is running. Refresh before retrying."})
                    if ratings:
                        db.audit(user["username"], "pack_ratings_saved", "local", {"unit": body["id"]}, ip=self.ip())
                    elif retire or body.get("action") == "apply":
                        db.audit(user["username"], "nut_id_retired" if retire else "rs485_changed",
                                 "local", {"unit": body["id"], "nut_id": body["nut_id"]} if retire
                                 else {"unit": body["id"], "enabled": bool(body["port"])}, ip=self.ip())
                    return self.send(200, result)
                if path == "/api/setup/dynamic":
                    if not standalone or not db.is_global(user["id"]):
                        return self.send(403, {"error": "Pi admin required."})
                    try:
                        body = self.body()
                        preview = provision.dynamic(points_path, body)
                        if body["action"] == "preview":
                            return self.send(200, preview)
                        if body.get("ack") is not True:
                            return self.send(400, {"error": "Confirm your review before saving."})
                    except provision.practice.Changed as e:
                        return self.send(409, {"error": str(e)})
                    except provision.Invalid as e:
                        return self.send(400, {"error": str(e)})
                    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
                        return self.send(400, {"error": "Check the dynamic shutdown settings."})
                    try:
                        provision.save_plan(identities, body["id"], body["revision"], body["values"])
                    except provision.practice.Changed as e:
                        return self.send(409, {"error": str(e)})
                    except provision.Invalid as e:
                        return self.send(400, {"error": str(e)})
                    except (OSError, ValueError, TypeError, RecursionError):
                        return self.send(503, {"error": "Unable to confirm the save. Reload before retrying."})
                    db.audit(user["username"], "dynamic_points_saved", ip=self.ip())
                    return self.send(200, {"ok": True})
                if path == "/api/setup/points":
                    if not standalone or not db.is_global(user["id"]):
                        return self.send(403, {"error": "Pi admin required."})
                    kind, _ = provision.point_source(points_path)
                    if kind == "load_based":
                        return self.send(403, {"error": "Load-based shutdown points are read-only."})
                    if not kind:
                        return self.send(404, {"error": "Shutdown groups are unavailable."})
                    try:
                        values = self.body()
                    except (TypeError, ValueError, RecursionError):
                        return self.send(400, {"error": "Invalid shutdown points request."})
                    if not isinstance(values, dict):
                        return self.send(400, {"error": "Enter the shutdown points."})
                    switching = "dynamic_revision" in values
                    try:
                        if switching:
                            if values.get("ack") is not True:
                                raise provision.Invalid("Confirm your review before saving.")
                            provision.save_plan(identities, "*", values.pop("dynamic_revision"), values, fixed=True)
                            saved = provision.points(points_path)
                        else:
                            saved = provision.points(points_path, values)
                    except provision.practice.Changed as e:
                        return self.send(409, {"error": str(e)})
                    except provision.Invalid as e:
                        return self.send(400, {"error": str(e)})
                    except (OSError, ValueError, TypeError, KeyError, RecursionError):
                        if switching:
                            return self.send(503, {"error": "Unable to confirm the save. Reload before retrying."})
                        return self.send(500, {"error": "Unable to save shutdown points."})
                    db.audit(user["username"], "shutdown_points_saved", ip=self.ip())
                    return self.send(200, saved)
                if path in ("/api/setup/install", "/api/setup/devices", "/api/setup/scan", "/api/setup/adapters",
                            "/api/setup/verify"):
                    if not standalone or not db.is_global(user["id"]):
                        return self.send(403, {"error": "Pi admin required."})
                    if not pending_setup or installed.exists():
                        return self.send(409, {"error": "Setup is already complete."})
                    try:
                        body = self.body()
                        if path == "/api/setup/verify":
                            return self.send(200, lookups.verify(DATA, self.sess["th"], body))
                        if path == "/api/setup/adapters":
                            if body != {}:
                                return self.send(400, {"error": "Use Autofind without device details."})
                            return self.send(200, provision.adapters(DATA))
                        if path == "/api/setup/devices":
                            results = lookups.find(DATA, self.sess["th"], body)
                            return self.send(200, results)
                        if path == "/api/setup/scan":
                            if not isinstance(body, dict) or not isinstance(body.get("lookup"), str):
                                return self.send(400, {"error": "Find units before scanning."})
                            return self.send(200, lookups.scan(DATA, self.sess["th"], body.get("lookup")))
                        provision.install(DATA, body, lookups, self.sess["th"])
                    except provision.Invalid as e:
                        return self.send(400, {"error": str(e)})
                    except Exception:
                        return self.send(400, {"error": "Setup failed. Check the settings and available storage."})
                    start_monitoring()
                    db.audit(user["username"], "setup_complete", ip=self.ip())
                    return self.send(200, {"ok": True})
                if path == "/api/logout":
                    if lookups:
                        lookups.discard(self.sess["th"])
                    db.end_session(self.token())
                    db.audit(user["username"], "logout", ip=self.ip())
                    return self.send(200, {"ok": True}, headers={"Set-Cookie": f"{COOKIE}=; Path=/; Max-Age=0; Secure"})
                if path == "/api/me/password":
                    b = self.body()
                    if not check_pw(str(b.get("old", "")), user["pw"]):
                        return self.send(403, {"error": "current password is wrong"})
                    if standalone and b.get("new") == b.get("old"):
                        return self.send(400, {"error": "Choose a different password of at least 12 characters."})
                    if not isinstance(b.get("new"), str) or len(b["new"]) < password_min:
                        return self.send(400, {"error": f"new password must be at least {password_min} characters"})
                    db.set_pw(user["id"], b["new"])  # ends every session of this user, this one too
                    if lookups:
                        lookups.discard(self.sess["th"])
                    if first:
                        initial.unlink(missing_ok=True)
                    db.audit(user["username"], "password_changed", ip=self.ip())
                    return self.send(200, {"ok": True}, headers={"Set-Cookie": f"{COOKIE}=; Path=/; Max-Age=0; Secure"})
                if path.startswith("/api/me/2fa/"):
                    return self.twofa_post(user, path[12:])
                if path == "/api/me/sessions/end-others":
                    n = db.end_sessions(user["id"], keep_id=self.sess["id"])
                    db.audit(user["username"], "sessions_ended", detail={"user": user["username"], "count": n, "kept_current": True}, ip=self.ip())
                    return self.send(200, {"ok": True, "ended": n})
                m = re.fullmatch(r"/api/me/sessions/(\d+)/end", path)
                if m:
                    n = db.end_session_id(user["id"], int(m.group(1)))
                    db.audit(user["username"], "sessions_ended", detail={"user": user["username"], "count": n}, ip=self.ip())
                    return self.send(200, {"ok": True, "ended": n})
                if path == "/api/me/email":
                    e = str(self.body().get("email", "")).strip()
                    if (e or mailer.load(DATA)) and not valid_email(e):
                        return self.send(400, {"error": "that email address doesn't look right"})
                    db.set_email(user["id"], e)
                    db.audit(user["username"], "email_changed", detail={"user": user["username"], "email": e}, ip=self.ip())
                    return self.send(200, {"ok": True})
                m = re.fullmatch(r"/api/alerts/([\w-]+)/(ack|mute|unmute)", path)
                if m:
                    return self.alerts_post(user, m.group(1), m.group(2))
                m = re.fullmatch(r"/api/notify/([\w-]+)(/test)?", path)
                if m:
                    return self.notify_post(user, m.group(1), bool(m.group(2)))
                m = re.fullmatch(r"/api/protection/([\w-]+)", path)
                if m:
                    sid = m.group(1)
                    if sid not in self.admin_sites(user):
                        return self.send(403, {"error": "Site administrator required."})
                    b = self.body()
                    act = b.get("action")
                    unit = pollers[sid].unit(b.get("unit")) if b.get("unit") else None
                    if not unit or act not in ("arm", "disarm", "practice", "points") or b.get("confirmed") is not True:
                        return self.send(400, {"error": "Confirm the unit and action."})
                    req = dict(action=act, confirmed=True, revision=b.get("revision"))
                    if act == "points":
                        req["values"] = b.get("values")
                    return self.manage_unit(user, sid, unit, req)
                m = re.fullmatch(r"/api/sites/([\w-]+)/ac(/code)?", path)
                if m:
                    if standalone and not any((u.status or {}).get("protection") for u in pollers["local"].units):
                        return self.send(403, {"error": "Local management is unavailable."})
                    return self.ac_post(user, m.group(1), bool(m.group(2)))
                m = re.fullmatch(r"/api/sites/([\w-]+)/trust-cert", path)
                if m:
                    sid = m.group(1)
                    if sid not in sites or not db.is_global(user["id"]):
                        return self.send(403, {"error": f"{admin_role} required."})
                    b = self.body()
                    hp = str(b.get("node", ""))
                    if hp not in [nodehttp.hostport(n.url) for n in pollers[sid].nodes]:
                        return self.send(400, {"error": "that node isn't part of this site"})
                    c = nodehttp.PINS.view().get(hp)
                    if not c:
                        return self.send(409, {"error": "that node's certificate isn't being refused (reload the page)"})
                    want = c["seen"][-4:].upper()
                    if str(b.get("last4", "")).replace(":", "").strip().upper() != want:
                        return self.send(400, {"error": "the last 4 characters don't match the new fingerprint"})
                    # bound to the exact certificate the dialog showed (Astra round 3 M-A)
                    if str(b.get("seen", "")).replace(":", "").strip().lower() != c["seen"]:
                        return self.send(409, {"error": "the Pi now shows a different certificate: reload the page and check again"})
                    if not nodehttp.PINS.trust(hp, c["seen"], expect_pinned=c["pinned"]):
                        return self.send(409, {"error": "the pin changed meanwhile: reload the page and check again"})
                    db.audit(user["username"], "node_cert_trusted", sid,
                             {"node": hp, "sha256": nodehttp.fp_colons(c["seen"]),
                              "was": nodehttp.fp_colons(c["pinned"]) if c["pinned"] else None}, self.ip())
                    return self.send(200, {"ok": True})
                m = re.fullmatch(r"/api/sites/([\w-]+)(?:/units/(\w+))?/outages/(\d+)", path)
                if m:
                    sid, uid, nid = m.group(1), m.group(2), int(m.group(3))
                    if sid not in sites or not self.can(user, sid, "operator"):
                        return self.send(403, {"error": "operator or admin role needed"})
                    u = pollers[sid].unit(uid)
                    if not u:
                        return self.send(404, {"error": "unknown unit"})
                    key = pollers[sid].key(u)
                    manual = bool(self.body().get("manual"))
                    db.flag_outage(key, nid, manual, user["username"])
                    db.recount_outages(key, nid)  # that day's outage counts only
                    db.audit(user["username"], "outage_flag", sid, {"unit": u.id, "event": nid, "manual": manual}, self.ip())
                    return self.send(200, {"ok": True})
                m = re.fullmatch(r"/api/users/(\d+)/sessions/(\d+)/end", path)
                if m:
                    if not self.is_admin(user):
                        return self.send(403, {"error": "admin only"})
                    target = db.user(uid=int(m.group(1)))
                    if not target:
                        return self.send(404, {"error": "no such user"})
                    if not self.can_manage(user, target["id"]):
                        return self.no_manage(target)
                    n = db.end_session_id(target["id"], int(m.group(2)))
                    db.audit(user["username"], "sessions_ended", detail={"user": target["username"], "count": n}, ip=self.ip())
                    return self.send(200, {"ok": True, "ended": n})
                if path == "/api/users" or re.fullmatch(r"/api/users/\d+", path):
                    return self.users_post(user, path)
                return self.send(404, {"error": "not found"})
            except Exception as e:
                return self.send(500, {"error": repr(e)})
            finally:
                if lookups and path.startswith(("/api/me/", "/api/users/", "/api/setup/", "/api/logout")):
                    lookups.prune(db)

        def manage_unit(self, user, sid, unit, req):
            req = dict(req, role=self.role(user, sid), by=user["username"])
            if not dispatch.authorized(req["role"], req):
                return self.send(403, {"error": "Insufficient permissions."})
            detail = dict(unit=unit.id, action=req["action"])
            db.audit(user["username"], "management_request", sid, detail, self.ip())
            try:
                if standalone:
                    response = execute_local(dict(req, id=unit.id, expires=time.time()+12))
                elif getattr(unit.node, "paired", False) is True:
                    peer = links.get(unit.node.url.split(":", 1)[1])
                    ident = next((u["id"] for u in peer["units"] if u["central"] == unit.id), None)
                    if not ident or peer["site"] != sid:
                        raise dispatch.Unavailable("Unit mapping changed.")
                    def still_allowed():
                        current = db.session_user(self.token(), cfg["session_idle_min"]*60, cfg["session_max_days"]*86400)
                        return (current and current["id"] == user["id"] and not self.blocked(current)
                                and self.role(current, sid) == req["role"])
                    response = links.dispatch.submit(peer, dict(req, id=ident), still_allowed)
                    if response.get("job") is not None:
                        response = dict(response, job=fleet.central_job(response["job"], ident, unit.id))
                else:
                    raise dispatch.Unavailable("This connection needs Hybrid pairing.")
            except (dispatch.Unavailable, fleet.Invalid) as exc:
                response = {"error": str(exc)}
            accepted = response.get("ok") is True
            db.audit(user["username"], "management_result", sid, dict(detail, accepted=accepted), self.ip())
            return self.send(200 if accepted else 409, response)

        def ac_post(self, user, sid, code_only):
            """AC power cycle / Turn on / Cycle now (user, 2026-12-16): operators and admins of the site, a typed-back
            number for cycle and turn on, sent to the unit's Pi signed with its control key, audited."""
            if sid not in sites or not self.can(user, sid, "operator"):
                return self.send(403, {"error": "operators and admins of this site only"})
            b = self.body()
            act = b.get("action")
            if code_only and act != "force_cycle":
                c = f"{secrets.randbelow(9000) + 1000}"
                if act not in ("cycle", "on", "off", "skip_hosts") or not isinstance(b.get("units"), list) or not b["units"]:
                    return self.send(400, {"error": "Choose an action and unit first."})
                codes[(user["id"], sid)] = (c, time.time() + 120, act, b["units"], self.sess["id"])
                return self.send(200, {"code": c})
            if act in ("skip_hosts", "cancel_skip"):
                return self.skip_post(user, sid, act, b)
            if act not in ("cycle", "off", "on", "cycle_now", "force_cycle"):
                return self.send(400, {"error": "unknown action"})
            p = pollers[sid]
            uids = [str(x) for x in (b.get("units") or [])][:8]
            us = [p.unit(x) for x in uids]
            if not us or None in us:
                return self.send(400, {"error": "unknown unit"})
            managed = standalone or any(getattr(u.node, "paired", False) is True for u in us)
            if managed and len(us) != 1:
                return self.send(400, {"error": "Select one unit."})
            if act == "off" and not managed:
                return self.send(403, {"error": "Update the Pi and pair it for this action."})
            node = us[0].node
            if any(u.node is not node for u in us):
                return self.send(400, {"error": "units on different Pis can't be switched together"})
            if act == "force_cycle":
                try:
                    code = force_codes.confirm(sid in self.admin_sites(user), user["id"], sid, b.get("job"),
                                               [u.id for u in us], code_only, b.get("code"))
                except control.ControlError as e:
                    db.audit(user["username"], "ac_force_cycle_refused", sid, {"error": str(e)}, self.ip())
                    return self.send(e.code, {"error": str(e)})
                if code_only:
                    return self.send(200, {"code": code})
            elif act != "cycle_now":
                want = codes.pop((user["id"], sid), None)
                if (not want or time.time() > want[1] or str(b.get("code", "")).strip() != want[0]
                        or want[2:] != (act, uids, self.sess["id"])):
                    return self.send(400, {"error": "the number doesn't match; close the dialog and try again"})
            req = {"action": act, "units": [u.id for u in us], "by": user["username"]}
            if act in ("cycle_now", "force_cycle"):
                if not b.get("job"):   # Astra Pass 2 H11: the button must name its job
                    return self.send(400, {"error": "reload the page: Cycle now must name the power action"})
                req["job"] = str(b["job"])[:32]   # the job the button was shown for (a stale banner can't skip a newer wait)
            if act == "cycle":
                if b.get("mode") not in ("hard", "graceful"):
                    return self.send(400, {"error": "Choose graceful or hard cycle."})
                if b["mode"] == "hard" and sid not in self.admin_sites(user):
                    return self.send(403, {"error": "Administrator required for hard cycle."})
                req.update(mode=b["mode"])
                try:
                    req["off_s"] = int(b.get("off_s", 15))
                except (TypeError, ValueError):
                    return self.send(400, {"error": "off time must be a whole number of seconds"})
                if not 15 <= req["off_s"] <= 300:
                    return self.send(400, {"error": "off time must be 15 to 300 s"})
            if managed:
                req.pop("units")
                return self.manage_unit(user, sid, us[0], req)
            detail = {k: v for k, v in req.items() if k != "by"}
            try:
                job = control.send(DATA, node.url, req)
            except control.ControlError as e:
                db.audit(user["username"], f"ac_{act}_refused", sid, dict(detail, error=str(e)[:200]), self.ip())
                return self.send(409 if e.code == 409 else 502, {"error": str(e)})
            db.audit(user["username"], f"ac_{act}", sid, dict(detail, job=(job or {}).get("id")), self.ip())
            if isinstance(job, dict):
                for x in us:
                    if isinstance(x.status, dict):
                        x.status = dict(x.status, ac_job=job)   # show it now, not at the next 5 s poll
            return self.send(200, {"ok": True, "job": job})

        def skip_post(self, user, sid, act, b):
            """Hosts bypass (user, 2026-12-16): ADMINS of the site only, on battery only, once per outage, the first
            stage only (the Pi checks all of that). Skip needs the typed-back number; cancel is a plain confirm.
            Logged, and a normal push + email to the site's alert list."""
            if sid not in self.admin_sites(user):
                return self.send(403, {"error": "admins of this site only"})
            p = pollers[sid]
            u = p.unit(str((b.get("units") or [""])[0]))
            if not u:
                return self.send(400, {"error": "unknown unit"})
            if standalone or getattr(u.node, "paired", False) is True or (u.status or {}).get("protection"):
                return self.send(403, {"error": "This connection does not support bypass."})
            if act == "skip_hosts":
                want = codes.pop((user["id"], sid), None)
                if (not want or time.time() > want[1] or str(b.get("code", "")).strip() != want[0]
                        or want[2:] != (act, [u.id], self.sess["id"])):
                    return self.send(400, {"error": "the number doesn't match; close the dialog and try again"})
            try:
                r = control.send(DATA, u.node.url, {"action": act, "units": [u.id], "by": user["username"]})
            except control.ControlError as e:
                db.audit(user["username"], f"{act}_refused", sid, {"unit": u.id, "error": str(e)[:200]}, self.ip())
                return self.send(409 if e.code == 409 else 502, {"error": str(e)})
            sd = (r or {}).get("shutdown") or {}
            st = u.status or {}
            plan = st.get("plan") or {}
            gs = plan.get("groups") or []
            first = gs[0] if gs else {"label": "Hosts", "wh": None}
            nxt = gs[1] if len(gs) > 1 else {"label": "the next stage", "wh": None}
            left = plan.get("left_wh")
            name = sites[sid]["name"] + (f" · {u.id}" if len(p.units) > 1 else "")
            snap = alerts.snapshot(st)
            if act == "skip_hosts":
                db.audit(user["username"], "hosts_skipped", sid, {"unit": u.id, "stage": first.get("label")}, self.ip())
                title = f"{name}: {first.get('label', 'hosts').lower()} shutdown skipped"
                text = (f"By {user['username']}, this outage only. {first.get('label')} now shut down with {nxt.get('label')}"
                        f"{' at ' + format(nxt['wh'], ',') + ' Wh' if nxt.get('wh') else ''}. "
                        f"{alerts.charge_text(snap)}, {alerts.fmt_w(snap.get('load_w'))}.")
            else:
                below = left is not None and first.get("wh") and left <= first["wh"]
                db.audit(user["username"], "hosts_skip_cancelled", sid, {"unit": u.id, "below_point": bool(below)}, self.ip())
                title = f"{name}: {first.get('label', 'hosts').lower()} skip cancelled"
                text = f"By {user['username']}. " + (f"Below the {first.get('label', 'hosts').lower()} point: told to shut down now." if below
                                                     else f"Back to the normal schedule: shutdown at {format(first['wh'], ',') if first.get('wh') else '–'} Wh.")
            if not db.mute(sid):
                with engine.lock:
                    engine.push(sid, title, text, priority=0)
                    engine.webhook(sid, act, title, text)
                    engine.email(sid, f"[{title.split(': ', 1)[1].upper()}] {name}",
                                 f"{text}\n" + engine.link_lines(sid, "Details")
                                 + f"\nYou get this because you're on {sites[sid]['name']}'s alert list.\n")
            if sd and isinstance(u.status, dict):
                u.status = dict(u.status, shutdown=sd)   # show it now, not at the next 5 s poll
            return self.send(200, {"ok": True, "shutdown": sd})

        def alerts_post(self, user, sid, what):
            if sid not in sites or not self.can(user, sid, "operator"):
                return self.send(403, {"error": "operators and admins of this site only"})
            b = self.body()
            if what == "ack":
                iid = b.get("id")
                inc = db.incident(int(iid)) if str(iid).isdigit() else None
                if not inc or inc["site"] != sid:
                    return self.send(404, {"error": "no such alert"})
                if not engine.ack(inc["id"], user["username"], "dashboard"):
                    return self.send(409, {"error": "already acknowledged, or it's over"})
                return self.send(200, {"ok": True})
            if what == "unmute":
                if db.end_mute(sid):
                    db.audit(user["username"], "alert_unmuted", sid, None, self.ip())
                return self.send(200, {"ok": True})
            try:
                minutes = float(b.get("minutes"))
            except (TypeError, ValueError):
                return self.send(400, {"error": "how long?"})
            if not 1 <= minutes <= 7 * 24 * 60:
                return self.send(400, {"error": "a mute lasts from 1 minute to 7 days"})
            note = str(b.get("note") or "").strip()[:200]
            until = time.time() + minutes * 60
            db.set_mute(sid, until, note, user["username"])
            db.audit(user["username"], "alert_muted", sid, {"until": alerts.hm(until), "minutes": round(minutes), "note": note}, self.ip())
            return self.send(200, {"ok": True, "until": until})

        def notify_post(self, user, sid, test):
            if sid not in sites or sid not in self.admin_sites(user):
                return self.send(403, {"error": "admins of this site only"})
            b = self.body()
            if test:
                channel = "pushover" if b.get("what") == "pushover" else "email"
                key = (user["id"], channel)
                name = sites[sid]["name"]
                with engine.lock:
                    if time.time() - tests.get(key, 0) < 20:
                        return self.send(429, {"error": "one test every 20 seconds"})
                    if channel == "pushover":
                        if not pushover.load(DATA):
                            return self.send(400, {"error": "Pushover is disabled in Admin notification settings."})
                        tests[key] = time.time()
                        ok = engine.push(sid, f"{name}: test", f"Test alert for {name}, sent by {user['username']} from the dashboard.") is not False
                    else:
                        if not mailer.load(DATA):
                            return self.send(400, {"error": "Email is disabled in Admin notification settings."})
                        if not user["email"]:
                            return self.send(400, {"error": "your account has no email (Account page)"})
                        tests[key] = time.time()
                        ok = engine.email(sid, f"[TEST] {name} · UPS alerts", f"Test alert email for {name}, sent by {user['username']} from the dashboard.\n"
                                          + engine.link_lines(sid, "Dashboard"), to=[(user["username"], user["email"])])
                    error = None if ok else "Test failed. Check saved settings and delivery status."
                db.audit(user["username"], "alert_test", sid, {"channel": channel, "ok": bool(ok)}, self.ip())
                return self.send(200 if ok else 502, {"ok": bool(ok), "error": error})
            new = {}
            for k, lo, hi in (("after_s", 0, 3600), ("po_min", 1, 180), ("email_min", 5, 1440)):
                if k in b:
                    try:
                        v = int(b[k])
                    except (TypeError, ValueError):
                        return self.send(400, {"error": f"{k}: a whole number"})
                    if not lo <= v <= hi:
                        return self.send(400, {"error": {"after_s": "alert after: 0 to 3600 seconds", "po_min": "Pushover repeats: 1 to 180 minutes",
                                                         "email_min": "email reminder: 5 to 1440 minutes"}[k]})
                    new[k] = v
            if new:
                old = db.alert_settings(sid)
                db.set_alert_settings(sid, **new)
                db.audit(user["username"], "alert_settings_changed", sid, {k: [old[k], v] for k, v in new.items() if old[k] != v}, self.ip())
            return self.send(200, {"ok": True})

        def twofa_post(self, user, what):
            b = self.body()
            uid, name = user["id"], user["username"]
            if what == "start":  # new secret (also to move to a new phone); asks for the password again
                if not check_pw(str(b.get("password", "")), user["pw"]):
                    return self.send(403, {"error": "password is wrong"})
                secret = totp.new_secret()
                db.set_totp_pending(uid, secret)
                return self.send(200, {"secret": secret, "uri": totp.uri(secret, name, ISSUER)})
            if what == "confirm":  # first code from the app proves it was saved
                fresh = db.user(uid=uid)
                step = totp.match(fresh["totp_pending"], b.get("code", ""))
                if not fresh["totp_pending"] or not step:
                    return self.send(400, {"error": "that code doesn't match; check the phone's clock and try the next code"})
                codes = totp.recovery_codes()
                db.enable_totp(uid, fresh["totp_pending"], step, [totp.hash_recovery(c) for c in codes])
                n = db.end_sessions(uid, keep_id=self.sess["id"])
                db.audit(name, "2fa_enabled", detail={"replaced": bool(user["totp_secret"]), "other_sessions_ended": n}, ip=self.ip())
                return self.send(200, {"ok": True, "codes": codes})
            if not user["totp_secret"]:
                return self.send(400, {"error": "two-factor sign-in is not set up"})
            if what == "recovery":  # new set of recovery codes; the old ones stop working
                if not check_pw(str(b.get("password", "")), user["pw"]):
                    return self.send(403, {"error": "password is wrong"})
                codes = totp.recovery_codes()
                db.set_recovery(uid, [totp.hash_recovery(c) for c in codes])
                db.audit(name, "recovery_codes_new", ip=self.ip())
                return self.send(200, {"ok": True, "codes": codes})
            if what == "off":
                if needs_2fa(db, user):
                    return self.send(400, {"error": "two-factor sign-in is required for operators and admins"})
                if not check_pw(str(b.get("password", "")), user["pw"]):
                    return self.send(403, {"error": "password is wrong"})
                if not self.second_factor(user, b.get("code", "")):
                    return self.send(403, {"error": "wrong code"})
                db.disable_totp(uid)
                n = db.end_sessions(uid, keep_id=self.sess["id"])
                db.audit(name, "2fa_removed", detail={"other_sessions_ended": n}, ip=self.ip())
                return self.send(200, {"ok": True})
            return self.send(404, {"error": "not found"})

        def users_post(self, user, path):
            glob = db.is_global(user["id"])
            mine = self.admin_sites(user)
            if not mine and not glob:
                return self.send(403, {"error": "admin only"})
            b = self.body()
            roles = b.get("roles") or {}
            bad = [s for s in roles if s not in mine]
            if bad:
                return self.send(403, {"error": f"you are not admin on: {', '.join(bad)}"})
            if any(r not in ROLES + ("none",) for r in roles.values()):
                return self.send(400, {"error": "unknown role"})
            if "global_admin" in b and not glob:
                return self.send(403, {"error": f"Only a {admin_role} can grant or remove this role."})
            if b.get("password") and (not isinstance(b["password"], str) or len(b["password"]) < password_min):
                return self.send(400, {"error": f"password must be at least {password_min} characters"})
            if "email" in b:
                if not isinstance(b["email"], str):
                    return self.send(400, {"error": "Enter an email address."})
                b["email"] = b["email"].strip()
            if "email" in b and (b["email"] or mailer.load(DATA)) and not valid_email(b["email"]):
                return self.send(400, {"error": "that email address doesn't look right"})
            al = b.get("alerts") or {}
            bad = [s for s in al if s not in mine]
            if bad:
                return self.send(403, {"error": f"you are not admin on: {', '.join(bad)}"})
            if path == "/api/users":
                name = str(b.get("username", "")).strip()
                if not re.fullmatch(r"[A-Za-z0-9_.-]{2,32}", name):
                    return self.send(400, {"error": "username: 2-32 letters, digits, _ . -"})
                if not b.get("password"):
                    return self.send(400, {"error": f"password must be at least {password_min} characters"})
                if not b.setdefault("email", "") and mailer.load(DATA):
                    return self.send(400, {"error": "an email address is needed (alerts go there)"})
                if db.user(username=name):
                    return self.send(400, {"error": "that username exists"})
                uid = db.add_user(name, b["password"])
                db.set_email(uid, str(b["email"]).strip())
                for s, r in roles.items():
                    db.set_role(uid, s, r)
                if b.get("global_admin"):
                    db.set_global(uid, True)
                db.audit(user["username"], "user_added", None,
                         {"user": name, "email": str(b["email"]).strip(), "roles": roles, **({"global_admin": True} if b.get("global_admin") else {})}, self.ip())
                return self.send(200, {"ok": True, "id": uid})
            uid = int(path.rsplit("/", 1)[1])
            target = db.user(uid=uid)
            if not target:
                return self.send(404, {"error": "no such user"})
            if b.get("delete"):   # GLOBAL admins only, disabled users only, confirmed by typing the username
                if not glob:
                    return self.send(403, {"error": f"Only a {admin_role} can delete users."})
                if not target["disabled"]:
                    return self.send(400, {"error": "disable the user first"})
                if uid == user["id"]:
                    return self.send(400, {"error": "you cannot delete yourself"})
                if str(b.get("confirm", "")) != target["username"]:
                    return self.send(400, {"error": "type the username exactly to confirm"})
                old, new, email, troles, was_glob = db.delete_user(uid)
                for k in [k for k in codes if k[0] == uid]:
                    codes.pop(k, None)
                db.audit(user["username"], "user_deleted", None,
                         {"user": old, "renamed": new, "email": email, "roles": troles,
                          **({"global_admin": True} if was_glob else {})}, self.ip())
                return self.send(200, {"ok": True, "renamed": new})
            tglob = bool(target["global_admin"])
            # A restored account awaiting a new password cannot recover the site.
            others_global = db.q("SELECT 1 FROM users WHERE global_admin=1 AND disabled=0 AND pw!='!' AND id!=? LIMIT 1",
                                 (uid,), one=True)
            if roles and tglob:
                return self.send(400, {"error": f"{target['username']} has the {admin_role} role. Remove it before changing site access."})
            if al and tglob and not glob:
                return self.send(403, {"error": f"Only a {admin_role} can change a {admin_role}'s alert emails."})
            troles = db.roles(uid)
            if any(s not in troles and s not in roles for s in al):
                return self.send(400, {"error": "give the user a role on that site first"})
            # a site admin may set anyone's role on their own sites (checked above); account changes need can_manage
            account = any(k in b for k in ("password", "disabled", "reset_2fa", "end_sessions", "email"))
            if account and not self.can_manage(user, uid):
                return self.no_manage(target)
            if "global_admin" in b and not b["global_admin"] and tglob and not others_global:
                return self.send(400, {"error": f"This is the last {admin_role}."})
            if b.get("disabled") and tglob and not others_global:
                return self.send(400, {"error": f"This is the last {admin_role}."})
            if "disabled" in b and uid == user["id"]:
                return self.send(400, {"error": "you cannot disable yourself"})
            for s, r in roles.items():
                if uid == user["id"] and r != "admin":
                    others = [x for x in db.users() if x["id"] != uid and x["roles"].get(s) == "admin" and not x["disabled"]]
                    if not others:
                        return self.send(400, {"error": "you are the last admin on this site"})
            for s, r in roles.items():
                db.set_role(uid, s, r)
            for s, on in al.items():
                db.set_alert(uid, s, bool(on))
            if "email" in b:
                db.set_email(uid, str(b["email"]).strip())
            if "global_admin" in b:
                db.set_global(uid, bool(b["global_admin"]))
            if b.get("password"):
                db.set_pw(uid, b["password"])
            if "disabled" in b:
                db.x("UPDATE users SET disabled = ? WHERE id = ?", (1 if b["disabled"] else 0, uid))
                db.end_sessions(uid)
            if b.get("reset_2fa"):
                db.disable_totp(uid)
                db.end_sessions(uid)
            ended = db.end_sessions(uid) if b.get("end_sessions") else None
            detail = {"user": target["username"]}
            for k, v in (("roles", roles), ("password_reset", bool(b.get("password"))), ("disabled", b.get("disabled")),
                         ("global_admin", b.get("global_admin")), ("2fa_reset", bool(b.get("reset_2fa"))),
                         ("sessions_ended", ended), ("alerts", al),
                         ("email", str(b["email"]).strip() if "email" in b else None)):
                if v not in (None, False, {}) or (k == "global_admin" and v is False):
                    detail[k] = v
            db.audit(user["username"], "user_changed", None, detail, self.ip())
            return self.send(200, {"ok": True})

    dev = os.environ.get("PNUT_DEV_HTTP")  # test only: plain HTTP on 127.0.0.1, never for real use
    if dev:
        H.setup = BaseHTTPRequestHandler.setup
        srv = ThreadingHTTPServer(("127.0.0.1", int(dev)), H)
        srv.daemon_threads = True
        print(f"DEV MODE: plain HTTP on http://127.0.0.1:{dev} (local testing only)", flush=True)
    else:
        cert, key = ensure_cert(cfg)
        srv = ThreadingHTTPServer(("0.0.0.0", cfg["https_port"]), H)
        srv.daemon_threads = True
        srv.handle_error = lambda request, address: None  # failed TLS handshakes, scanners, dropped clients
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(cert, key)
        # handshake in the request thread, so one slow client can't stall accept()
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True, do_handshake_on_connect=False)
    if not db.q("SELECT 1 FROM users LIMIT 1"):
        print("No users yet. Create the first admin:  python manage.py add-user <name> --admin", flush=True)
    print(f"pecron-dashboard on https://0.0.0.0:{cfg['https_port']}  sites: {', '.join(sites)}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    stop.set()


if __name__ == "__main__":
    sys.exit(main())
