"""A small NUT server (the upsd network protocol, TCP 3493), standard library only.

One UPS entry per shutdown stage (thresholds.groups: e.g. 'hosts', 'infra'), so each group of machines
watches its own entry and is told to shut down at its own point. Status:
  OL            grid present
  OB            on battery
  OB LB / FSD   this stage was told to shut down (only when shutdown.armed is true; unarmed never sends it)
FSD stays set until the AC has been cycled and restored (Shutdown), so a machine that booted early is told
again instead of being missed.

Clients log in with the user in nut.users_file (created on first start with a random password, root-only;
never printed by the node). Read-only for clients: no instant commands, no writable variables, and FSD from
a client is refused (the node alone decides).
Protocol reference: docs/net-protocol.txt in Network UPS Tools (VER, NETVER, USERNAME, PASSWORD, LOGIN,
PRIMARY/MASTER, GET VAR/UPSDESC/NUMLOGINS/TYPE/DESC, LIST UPS/VAR/CLIENT/CMD/RW/ENUM/RANGE, LOGOUT).
"""

import ipaddress
import json
import os
import secrets
import socketserver
import threading
import time

VERSION = "Network UPS Tools upsd 2.8.1 - pecron-node"
NETVER = "1.3"
# Serialize login admission with retirement. Never hold this while sending to a client.
admission = threading.RLock()


def quote(v):
    return '"' + str(v).replace("\\", "\\\\").replace('"', '\\"') + '"'


def split_args(line):
    """NUT command line: space-separated words, double quotes group, backslash escapes."""
    out, cur, q, esc, had = [], [], False, False, False
    for ch in line:
        if esc:
            cur.append(ch); esc = False; had = True
        elif ch == "\\":
            esc = True
        elif ch == '"':
            q = not q; had = True
        elif ch in " \t" and not q:
            if cur or had:
                out.append("".join(cur)); cur, had = [], False
        else:
            cur.append(ch); had = True
    if cur or had:
        out.append("".join(cur))
    return out


def load_users(path):
    """{username: password}. Created with one 'monitor' user and a random password if missing."""
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        users = {"monitor": secrets.token_urlsafe(18)}
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(users, f)
        return users


class Availability:
    """The listener can fail and recover between two power checks."""
    def __init__(self, stop):
        self.stop = stop
        self.server = None

    def __call__(self):
        srv = self.server
        return bool(srv and not self.stop.is_set() and srv.serving())

    @property
    def epoch(self):
        return getattr(self.server, "epoch", None)


class NutServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, provider, users, allow, on_event=None):
        """provider() -> {ups name: {"desc": str, "vars": {name: value}}}, built fresh per request."""
        self.provider, self.users, self.on_event = provider, users, on_event
        self.allow = [ipaddress.ip_network(a, strict=False) for a in allow]
        self.epoch = object()
        self.beat = None
        self.provider_ok = False
        self.clients = {}            # ups -> set of (ip, port) logged in
        self.clients_lock = threading.Lock()
        self.stats = {"connections": 0, "refused": 0}
        super().__init__(addr, Handler)

    def service_actions(self):
        now = time.monotonic()
        if self.beat is None or now - self.beat >= 2:
            self.epoch = object()
        self.beat = now
        # Probe independently of traffic, including after every FSD client has exited.
        if now - getattr(self, "last_probe", -1e9) >= 1:
            self.last_probe = now
            try:
                self.snapshot()
            except Exception:
                pass  # snapshot invalidates service and the next probe retries

    def snapshot(self):
        try:
            entries = self.provider()
        except Exception:
            self.epoch = object()
            self.provider_ok = False
            raise
        self.provider_ok = True
        return entries

    def serving(self):
        return (self.beat is not None and time.monotonic() - self.beat < 2
                and self.worker.is_alive() and self.provider_ok)

    def allowed(self, ip):
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            return False
        return any(a in n for n in self.allow)

    def logins(self, ups):
        with self.clients_lock:
            return len(self.clients.get(ups, ()))

    def client_list(self):
        with self.clients_lock:
            return {u: sorted(f"{ip}" for ip, _ in c) for u, c in self.clients.items() if c}


class Handler(socketserver.StreamRequestHandler):
    timeout = 300

    def setup(self):
        super().setup()
        self.user = self.pw = None
        self.login = None
        self.primary = False

    def send(self, text):
        self.wfile.write((text + "\n").encode())

    def handle(self):
        srv = self.server
        ip = self.client_address[0]
        if not srv.allowed(ip):
            srv.stats["refused"] += 1
            return
        srv.stats["connections"] += 1
        try:
            while True:
                raw = self.rfile.readline(1024)   # bounded (Audit 2026-12-21); NUT commands are short
                if not raw:
                    break
                if len(raw) >= 1024 and not raw.endswith(b"\n"):
                    self.send("ERR INVALID-ARGUMENT")
                    break
                line = raw.decode(errors="replace").strip()
                if not line:
                    continue
                if self.command(split_args(line)) == "bye":
                    break
        except (ConnectionError, OSError):
            pass
        finally:
            if self.login:
                with srv.clients_lock:
                    srv.clients.get(self.login, set()).discard(self.client_address)

    def command(self, a):
        srv = self.server
        cmd = a[0].upper()
        upss = srv.snapshot()
        if cmd == "VER":
            return self.send(VERSION)
        if cmd == "NETVER":
            return self.send(NETVER)
        if cmd == "HELP":
            return self.send("Commands: HELP VER GET LIST SET INSTCMD LOGIN LOGOUT USERNAME PASSWORD STARTTLS")
        if cmd == "STARTTLS":
            return self.send("ERR FEATURE-NOT-CONFIGURED")
        if cmd == "LOGOUT":
            self.send("OK Goodbye")
            return "bye"
        if cmd == "USERNAME":
            if len(a) != 2:
                return self.send("ERR INVALID-ARGUMENT")
            if self.user is not None:
                return self.send("ERR ALREADY-SET-USERNAME")
            self.user = a[1]
            return self.send("OK")
        if cmd == "PASSWORD":
            if len(a) != 2:
                return self.send("ERR INVALID-ARGUMENT")
            if self.pw is not None:
                return self.send("ERR ALREADY-SET-PASSWORD")
            self.pw = a[1]
            return self.send("OK")
        if cmd == "LOGIN":
            if len(a) != 2:
                return self.send("ERR INVALID-ARGUMENT")
            if self.login:
                return self.send("ERR ALREADY-LOGGED-IN")
            if self.user is None:
                return self.send("ERR USERNAME-REQUIRED")
            if self.pw is None:
                return self.send("ERR PASSWORD-REQUIRED")
            want = srv.users.get(self.user)   # Neon QA 2026-12-21: an unknown user is refused outright (no stand-in)
            if want is None or not secrets.compare_digest(str(want).encode(), self.pw.encode()):
                return self.send("ERR ACCESS-DENIED")
            with admission:
                # The initial snapshot may predate a concurrent retirement.
                accepted = a[1] in srv.snapshot()
                if accepted:
                    self.login = a[1]
                    with srv.clients_lock:
                        srv.clients.setdefault(a[1], set()).add(self.client_address)
            if not accepted:
                return self.send("ERR UNKNOWN-UPS")
            return self.send("OK")
        if cmd in ("PRIMARY", "MASTER"):
            if len(a) != 2:
                return self.send("ERR INVALID-ARGUMENT")
            if not self.login or a[1] != self.login:
                return self.send("ERR ACCESS-DENIED")
            self.primary = True
            return self.send("OK PRIMARY-GRANTED" if cmd == "PRIMARY" else "OK MASTER-GRANTED")
        if cmd == "FSD":
            return self.send("ERR ACCESS-DENIED")   # only the node decides when to shut down
        if cmd in ("SET", "INSTCMD"):
            return self.send("ERR ACCESS-DENIED")
        if cmd == "GET" and len(a) >= 3:
            sub, ups = a[1].upper(), a[2]
            if ups not in upss:
                return self.send("ERR UNKNOWN-UPS")
            u = upss[ups]
            if sub == "UPSDESC":
                return self.send(f"UPSDESC {ups} {quote(u['desc'])}")
            if sub == "NUMLOGINS":
                return self.send(f"NUMLOGINS {ups} {srv.logins(ups)}")
            if len(a) != 4:
                return self.send("ERR INVALID-ARGUMENT")
            var = a[3]
            if u.get("stale"):
                return self.send("ERR DATA-STALE")
            if var not in u["vars"]:
                return self.send("ERR VAR-NOT-SUPPORTED")
            if sub == "VAR":
                return self.send(f"VAR {ups} {var} {quote(u['vars'][var])}")
            if sub == "TYPE":
                return self.send(f"TYPE {ups} {var} RO")
            if sub == "DESC":
                return self.send(f"DESC {ups} {var} {quote('Unavailable')}")
            return self.send("ERR INVALID-ARGUMENT")
        if cmd == "LIST" and len(a) >= 2:
            sub = a[1].upper()
            if sub == "UPS":
                self.send("BEGIN LIST UPS")
                for n, u in upss.items():
                    if u.get("alias"):  # Accept former IDs directly without advertising duplicate stages.
                        continue
                    self.send(f"UPS {n} {quote(u['desc'])}")
                return self.send("END LIST UPS")
            if len(a) < 3:
                return self.send("ERR INVALID-ARGUMENT")
            ups = a[2]
            if ups not in upss:
                return self.send("ERR UNKNOWN-UPS")
            if sub == "VAR":
                if upss[ups].get("stale"):
                    return self.send("ERR DATA-STALE")
                self.send(f"BEGIN LIST VAR {ups}")
                for k, v in upss[ups]["vars"].items():
                    self.send(f"VAR {ups} {k} {quote(v)}")
                return self.send(f"END LIST VAR {ups}")
            if sub == "CLIENT":
                self.send(f"BEGIN LIST CLIENT {ups}")
                for ip in srv.client_list().get(ups, []):
                    self.send(f"CLIENT {ups} {ip}")
                return self.send(f"END LIST CLIENT {ups}")
            if sub in ("CMD", "RW"):
                self.send(f"BEGIN LIST {sub} {ups}")
                return self.send(f"END LIST {sub} {ups}")
            if sub in ("ENUM", "RANGE") and len(a) == 4:
                self.send(f"BEGIN LIST {sub} {ups} {a[3]}")
                return self.send(f"END LIST {sub} {ups} {a[3]}")
            return self.send("ERR INVALID-ARGUMENT")
        return self.send("ERR UNKNOWN-COMMAND")


def serve(provider, cfg, data_dir, on_event=None):
    """Start the NUT server in a thread; returns it (or None when nut.enabled is false)."""
    n = cfg.get("nut", {})
    if not n.get("enabled", False):
        return None
    users = load_users(n.get("users_file") or os.path.join(data_dir, "nut-users.json"))
    allow = n.get("allow") or ["127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10"]
    srv = NutServer((n.get("host", "0.0.0.0"), n.get("port", 3493)), provider, users, allow, on_event)
    srv.worker = threading.Thread(target=srv.serve_forever, daemon=True, name="nut")
    srv.worker.start()
    return srv
