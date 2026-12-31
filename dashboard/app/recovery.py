"""Owner-held recovery keys. No login secrets, sessions, live power state or executable settings."""
import base64
from contextlib import contextmanager
from threading import Thread
import hashlib
import hmac
import json
import os
import re
from pathlib import Path
import secrets
import subprocess
import tempfile
import threading
import time

import ble_switches
import channels
import history_backup
from db import ROLES, now_iso
import provision
import unit_identity

OPENSSL = "/usr/bin/openssl"
VERSION = "pnut-settings-1"
# Keep existing owner keys and envelope. Older software must reject a newer
# payload rather than quietly installing it without the added settings.
SETTINGS = "pnut-settings-2"
HISTORY = "pnut-settings-3"
RATINGS = "pnut-settings-4"  # Older restores must not silently lose per-pack calibration.
CALIBRATED = "pnut-settings-5"
WITH_HISTORY = (HISTORY, RATINGS, CALIBRATED)
LIMIT = history_backup.LIMIT


class RestorePending(OSError):
    """Unit files are committed. Only the local preference transaction may be retried."""


def encode(raw):
    return base64.b64encode(raw).decode("ascii")


def decode(value):
    return base64.b64decode(value, validate=True)


def compact(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def openssl(*args, data=b"", pass_fds=()):
    return subprocess.run([OPENSSL, *args], input=data, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, check=True, timeout=20, pass_fds=pass_fds).stdout


def generate():
    both = openssl("req", "-new", "-x509", "-newkey", "rsa:3072", "-nodes", "-days", "3650",
                   "-keyout", "-", "-out", "-", "-subj", "/CN=Recovery")
    cut = both.index(b"-----BEGIN CERTIFICATE")
    # The signing secret authenticates the envelope before invoking the CMS parser.
    recipient = dict(cert=both[cut:].decode("ascii"), mac=secrets.token_hex(32))
    return recipient, dict(recipient, private=both[:cut].decode("ascii"), format=VERSION)


def temporary():
    # On the Pi the private key exists only in memory during the request.
    return tempfile.TemporaryDirectory(dir="/dev/shm" if os.name == "posix" else None)


@contextmanager
def recovery_key(raw):
    if os.name == "posix":
        # No named key file can survive a process crash. Only the child opens this descriptor.
        with tempfile.TemporaryFile(dir="/dev/shm") as tmp:
            tmp.write(raw)
            tmp.seek(0)
            yield f"/proc/self/fd/{tmp.fileno()}", (tmp.fileno(),)
    else:  # synthetic Windows fixtures
        with temporary() as folder:
            path = Path(folder) / "recovery.pem"
            path.write_bytes(raw)
            yield str(path), ()


def seal(recipient, obj):
    # Keep the compressed stream binary inside CMS. Only the outer envelope
    # needs base64. Existing recovery key files continue to work.
    if obj["format"] in WITH_HISTORY:
        obj = obj.copy()
        history = obj.pop("history")
        plain = compact(obj) + b"\n" + history
    else:
        plain = compact(obj)
    if len(plain) > LIMIT * 3 // 4:
        raise history_backup.TooLarge
    with temporary() as folder:
        cert = Path(folder) / "recipient.pem"
        cert.write_bytes(recipient["cert"].encode("ascii"))
        data = openssl("cms", "-encrypt", "-binary", "-aes-256-gcm", "-outform", "DER",
                       "-recip", str(cert), "-keyopt", "rsa_padding_mode:oaep",
                       "-keyopt", "rsa_oaep_md:sha256", data=plain)
    del plain
    tag = hmac.digest(bytes.fromhex(recipient["mac"]), data, "sha256").hex()
    # Base64 is JSON-safe. Avoid serializing several more full-size copies.
    if 4 * ((len(data) + 2) // 3) + len(compact(dict(format=VERSION, data="", tag=tag))) > LIMIT:
        raise history_backup.TooLarge
    return ''.join(('{"data":"', encode(data), '","format":"', VERSION, '","tag":"', tag, '"}'))


def unseal(key, backup):
    if len(backup) > LIMIT or len(key) > 16000:
        raise ValueError
    obj, private = json.loads(backup), json.loads(key)
    if obj["format"] != VERSION or private["format"] != VERSION:
        raise ValueError
    raw = decode(obj["data"])
    mac = bytes.fromhex(private["mac"])
    if len(mac) != 32 or not hmac.compare_digest(hmac.digest(mac, raw, "sha256").hex(), obj["tag"]):
        raise ValueError
    del obj
    with recovery_key(private["private"].encode("ascii")) as (path, fds):
        plain = openssl("cms", "-decrypt", "-binary", "-inform", "DER",
                        "-passin", "pass:", "-inkey", path, data=raw, pass_fds=fds)
        # Verify the public certificate will still produce recoverable backups after replacement.
        cert = openssl("x509", "-noout", "-pubkey", data=private["cert"].encode("ascii"))
        if cert != openssl("pkey", "-in", path, "-passin", "pass:", "-pubout", pass_fds=fds):
            raise ValueError
    del raw
    header, sep, stream = plain.partition(b"\n")
    del plain
    settings = json.loads(header)
    if settings["format"] in WITH_HISTORY and sep and stream:
        settings["history"] = stream
    elif settings["format"] not in (VERSION, SETTINGS) or sep:
        raise ValueError
    return settings, dict(cert=private["cert"], mac=private["mac"])


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def display_settings(obj):
    # Older backups predate the panel toggle and must never trigger SPI setup.
    value = obj.get("display", {"enabled": False, "rotate": 0})
    if (not isinstance(value, dict) or set(value) not in ({"enabled", "rotate"}, {"enabled", "rotate", "layout"}) or
            value.get("layout", "current") not in provision.DISPLAY_LAYOUTS or
            type(value["enabled"]) is not bool or type(value["rotate"]) is not int or
            value["rotate"] not in (0, 180)):
        raise ValueError("Invalid display settings")
    return value


def snapshot(folder):
    with provision._lock:
        cfg = read(folder / "node.yaml")
        identity = unit_identity.read(cfg, folder / "identity.json")
        units, devices, switch_maps = [], [], {}
        for u in cfg["units"]:
            uid = unit_identity.code(u["id"])
            if "thresholds" in u and not u.get("calibrated"):
                raise ValueError("Legacy sizing requires manual migration")
            config = folder / (uid + ".ble.json")
            item = read(config)["devices"][0]
            ids = ble_switches.read(config)
            if ids:
                switch_maps[item["device_key"].upper()] = ids
            devices.append({k: item[k] for k in ("device_key", "auth_key", "ble_address")})
            units.append(dict(id=uid, name=u["name"], model=u["model"], device_key=item["device_key"],
                              rs485_port=u["rs485"]["port"], capacity_wh=u["ble"]["capacity_wh"]))
            if u.get("calibrated"):
                units[-1]["calibration"] = provision.practice.calibration(u, cfg)
            elif "capacity_ah" in u.get("charge", {}):
                ratings = unit_identity.saved_ratings(u)
                unit_identity.pack_settings(ratings)
                units[-1]["pack_ah"] = ratings
            if "measured" in u:
                units[-1]["measured"] = provision.practice.measured(u["measured"])
                provision.practice.check_load_plan(u)
        nut = dict(enabled=cfg["nut"]["enabled"])
        plan = None
        if nut["enabled"]:
            allow = cfg["nut"]["allow"]
            nut.update(password=read(folder / "nut-users.json")["monitor"],
                       groups=provision.shutdown_groups(cfg["nut"]), allow=allow[1] if len(allow) > 1 else "")
            if any("calibration" in u for u in units):
                if not all("calibration" in u for u in units):
                    raise ValueError("Mixed shutdown modes")
            else:
                points = read(folder / "practice.json")
                if points.get("configured"):
                    ceiling = min(provision.practice.usable_wh(u) for u in cfg["units"])
                    plan = provision.practice.saved_points(cfg["thresholds"]["groups"], ceiling, points,
                                                           cells=all(u["rs485"]["enabled"] for u in cfg["units"]))
        panel = provision.saved_display(folder)
        return dict(format=SETTINGS, units=units, devices=devices, identity=identity, nut=nut, practice=plan,
                    switch_maps=switch_maps, display=panel)


def install_body(obj):
    # Project onto the same fixed schema as a fresh local import. Never import paths, hooks or modes.
    panel = display_settings(obj)
    migrated = any("calibration" in row or "measured" in row for row in obj["units"])
    if migrated != (obj["format"] == CALIBRATED):
        raise ValueError("Wrong calibration format")
    return dict(epaper=panel["enabled"], epaper_rotate=panel["rotate"], epaper_layout=panel.get("layout", "current"),
                location=obj["identity"]["location"], nut=obj["nut"],
                enrollment=dict(method="import", devices=obj["devices"]),
                units=[{k: row[k] for k in ("id", "name", "model", "device_key", "rs485_port", "capacity_wh")
                        + tuple(k for k in ("pack_ah", "calibration", "measured") if k in row)}
                       for row in obj["units"]])


FILES = {"email": "mail.json", "webhook": "webhook.json", "pushover": "pushover.json"}


def preferences(db, data, mode):
    delivery = {name: read(data / path) for name, path in FILES.items() if (data / path).exists()}
    with db.lock:
        row = db.q("SELECT v FROM meta WHERE k='alert_links'", one=True)
        users = [dict(username=u["username"], email=u["email"], disabled=bool(u["disabled"]),
                      global_admin=bool(u["global_admin"]), role=u["role"], alerts=db.alerts_on(u["id"], "local"),
                      twofa=bool(u["twofa"])) for u in db.q(
            """SELECT u.id, username, email, disabled, global_admin, r.role,
                      (totp_secret IS NOT NULL OR reenroll) AS twofa
               FROM users u LEFT JOIN roles r ON r.user_id=u.id AND r.site='local' ORDER BY u.id""")]
        return dict(timing=db.alert_settings("local"), links=row[0] if row else "auto",
                    users=users, delivery=delivery, paired=mode != "standalone")


def check_delivery(name, cfg):
    if name not in FILES or not isinstance(cfg, dict) or type(cfg.get("enabled", True)) is not bool:
        raise ValueError
    if cfg == {"enabled": False}:
        return cfg
    # Revalidate even dormant credentials through the normal GUI validators.
    values = dict(cfg, enabled=True)
    if name == "email":
        values.setdefault("provider", "graph")
        if values["provider"] == "off":
            raise ValueError
    clean = channels.updated(name, values, {})
    if not cfg.get("enabled", True):
        clean["enabled"] = False
    return clean


def check_preferences(prefs):
    if not isinstance(prefs, dict):
        raise ValueError
    timing = prefs["timing"]
    for field, low, high in (("after_s", 0, 3600), ("po_min", 1, 180), ("email_min", 5, 1440)):
        if type(timing[field]) is not int or not low <= timing[field] <= high:
            raise ValueError
    link = prefs["links"]
    if link not in ("auto", "off"):
        link = channels.dashboard_origin(link)
    if (not isinstance(prefs["users"], list) or not isinstance(prefs["delivery"], dict)
            or type(prefs["paired"]) is not bool):
        raise ValueError
    users, names = [], set()
    for user in prefs["users"]:
        name, email = user["username"], user["email"]
        if (not re.fullmatch(r"[A-Za-z0-9_.-]{2,32}", name) or name in names
                or user["role"] not in (*ROLES, None)
                or any(type(user[k]) is not bool for k in ("disabled", "global_admin", "alerts", "twofa"))
                or (email is not None and (not isinstance(email, str) or len(email) > 254
                                          or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email)))):
            raise ValueError
        names.add(name)
        users.append({k: user[k] for k in ("username", "email", "role", "disabled", "global_admin", "alerts", "twofa")})
    delivery = {k: check_delivery(k, v) for k, v in prefs["delivery"].items()}
    return dict(timing={k: timing[k] for k in ("after_s", "po_min", "email_min")}, links=link,
                users=users, delivery=delivery, paired=prefs["paired"])


def summary(prefs):
    if prefs is None:
        return None
    active = {k: v for k, v in prefs["delivery"].items() if v.get("enabled", True)}
    return dict(users=len(prefs["users"]), paired=prefs["paired"], pushover="pushover" in active,
                webhook="webhook" in active, email=active.get("email", {}).get("provider", "off"))


def restore_users(conn, users):
    for user in users:
        name = user["username"]
        if name == "admin":
            # Never replace the installer's authenticated owner or its login factors.
            owner = conn.execute("SELECT id FROM users WHERE username='admin' AND global_admin=1 AND disabled=0").fetchone()
            if not owner:
                raise ValueError
            uid = owner[0]
            if user["disabled"] or not user["global_admin"]:
                continue
            conn.execute("UPDATE users SET email=? WHERE id=?", (user["email"], uid))
        else:
            # No valid password verifier until the owner resets it in Admin.
            uid = conn.execute("""INSERT INTO users(username,pw,created,disabled,global_admin,email,reenroll)
                                  VALUES(?,'!',?,?,?,?,?)""",
                               (name, now_iso(), user["disabled"], user["global_admin"],
                                user["email"], user["twofa"])).lastrowid
        if user["role"]:
            conn.execute("INSERT OR REPLACE INTO roles VALUES(?,'local',?)", (uid, user["role"]))
        conn.execute("INSERT OR REPLACE INTO site_alerts VALUES(?,'local',?)", (uid, user["alerts"]))


class Recovery:
    def __init__(self, data, db, mode):
        self.data = Path(data)
        self.db = db
        self.mode = mode
        self.folder = self.data / "configured"
        self.resume_setup = (self.folder / "restore-pending.json").is_file()
        self.retrying = False
        self.target = self.folder / "recipient.json"
        self.lock = threading.RLock()
        self.pending = {}
        self.reviews = {}
        self.cached = None
        self.generating = False
        self.failed_until = 0
        self.oversize = False

    def finish_restore(self, saved=None, history=None):
        # The marker is published atomically with the disarmed unit files.
        # Replay after an interrupted installation before starting any alerts.
        pending = self.folder / "restore-pending.json"
        if not pending.is_file():
            return
        if saved is None:
            saved = read(pending)
            if "history" in saved:
                history = decode(saved.pop("history"))
        prefs = check_preferences(saved)
        timing = prefs["timing"]
        with self.db.lock, self.db.c as conn:
            if not conn.execute("SELECT 1 FROM meta WHERE k='replacement_applied'").fetchone():
                if history is not None:
                    units = read(self.folder / "node.yaml")["units"]
                    restored = history_backup.unpack(history, units, conn)
                    if restored["minutes"] or restored["daily"] or restored["events"]:
                        conn.execute("INSERT INTO meta VALUES('restored_history','1')")
                restore_users(conn, prefs["users"])
                conn.execute("INSERT OR REPLACE INTO alert_settings(site,after_s,po_min,email_min) VALUES('local',?,?,?)",
                             (timing["after_s"], timing["po_min"], timing["email_min"]))
                conn.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('alert_links',?)", (prefs["links"],))
                for name, path in FILES.items():
                    if name in prefs["delivery"]:
                        channels.write(self.data / path, prefs["delivery"][name])
                    else:
                        (self.data / path).unlink(missing_ok=True)
                    # Discard delivery evidence from setup even across later restarts.
                    conn.execute("INSERT INTO audit(ts,username,action,detail) VALUES(?, 'system', 'notification_changed', ?)",
                                 (now_iso(), json.dumps({"channel": name, "restored": True})))
                conn.execute("INSERT INTO meta VALUES('replacement_applied','1')")
        pending.unlink()

    def automatic(self):
        """Never wait on a download or a full history export in the alert handoff loop."""
        if not self.lock.acquire(blocking=False):
            return None, None
        try:
            if self.generating:
                return None, None
            if time.monotonic() < self.failed_until:
                if self.oversize:
                    raise history_backup.TooLarge
                raise ValueError
            value = self.backup(background=True)
            return (value, self.cached[3]) if value else (None, None)
        finally:
            self.lock.release()

    def _generate(self):
        with self.lock:
            try:
                self.oversize = False
                self.backup()
            except history_backup.TooLarge:
                self.oversize = True
                self.failed_until = time.monotonic() + 86400
            except Exception:
                self.failed_until = time.monotonic() + 60
            finally:
                self.generating = False

    def backup(self, *, fresh=False, background=False):
        with self.lock:
            if not self.target.exists():
                return None
            obj = snapshot(self.folder)
            obj["preferences"] = check_preferences(preferences(self.db, self.data, self.mode()))
            recipient = read(self.target)
            revision = hashlib.sha256(compact([recipient, obj])).digest()
            if fresh or not self.cached or self.cached[0] != revision or time.monotonic() - self.cached[2] >= 86400:
                if background:
                    self.generating = True
                    try:
                        Thread(target=self._generate, daemon=True, name="history-backup").start()
                    except Exception:
                        self.generating = False
                        raise
                    return None
                version = RATINGS if any("pack_ah" in u for u in obj["units"]) else HISTORY
                if any("calibration" in u or "measured" in u for u in obj["units"]):
                    version = CALIBRATED
                obj.update(format=version, created=int(time.time()))
                obj["history"] = history_backup.capture(self.db, obj["units"])
                value = seal(recipient, obj)
                if fresh:
                    return value
                self.cached = revision, value, time.monotonic(), hashlib.sha256(value.encode()).hexdigest()
            return self.cached[1]

    def request(self, session, b, lookups=None):
        with self.lock:
            now = time.monotonic()
            for cache in (self.pending, self.reviews):
                for k in list(cache):
                    if cache[k][0] <= now:
                        del cache[k]
            action = b["action"]
            if action in ("key", "enable", "backup"):
                if not self.folder.is_dir():
                    raise ValueError
                if action == "backup":
                    value = self.backup(fresh=True)
                    if not value:
                        raise ValueError
                    return dict(backup=value)
                if self.target.exists():
                    raise ValueError
                if action == "key":
                    public, private = generate()
                    self.pending[session] = (now + 600, public, hashlib.sha256(compact(private)).digest())
                    return dict(key=compact(private).decode())
                _, public, fingerprint = self.pending.pop(session)
                if not hmac.compare_digest(fingerprint, hashlib.sha256(b["key"].encode()).digest()):
                    raise ValueError
                # Require the saved file to actually decrypt before enabling automatic copies.
                unseal(b["key"], seal(public, dict(format=VERSION)))
                with tempfile.TemporaryDirectory(dir=self.folder) as staging:
                    temp = Path(staging) / self.target.name
                    provision.write_private(temp, public)
                    temp.replace(self.target)
                return dict(ok=True)
            if self.folder.exists() or action not in ("review", "restore"):
                raise ValueError
            obj, recipient = unseal(b["key"], b["backup"])
            prefs = check_preferences(obj["preferences"]) if obj["format"] in (SETTINGS, *WITH_HISTORY) else None
            if prefs and self.db.q("SELECT 1 FROM users WHERE username!='admin' OR disabled OR NOT global_admin"):
                raise ValueError
            body = install_body(obj)
            points = obj["practice"]
            needs_cells = bool(points and points.get("mode") == "dynamic" and
                               points["values"].get("reserve_cell_v") is not None)
            digest = hashlib.sha256(b["backup"].encode()).digest()
            if action == "review":
                # Hardware availability matters only when the owner confirms activation.
                provision.install(self.data, dict(body, epaper=False), recovery=obj, preview=True)
                history = None
                if obj["format"] in WITH_HISTORY:
                    history = history_backup.unpack(obj["history"], body["units"], destination=self.data)
                nonce = secrets.token_urlsafe(24)
                self.reviews[session] = (time.monotonic() + 600, digest, nonce)
                if points and points.get("mode") == "dynamic":
                    t = provision.practice.stored_thresholds(points["groups"], points["capacity_wh"], points,
                                                            cells=all(u["rs485_port"] for u in body["units"]))
                    points = dict(points, groups=provision.practice.plan(t)["groups"])
                return dict(review=nonce, created=obj["created"], location=body["location"], history=history,
                            units=[dict(alias, model=u["model"], capacity_wh=u["capacity_wh"],
                                        rs485=bool(u["rs485_port"]),
                                        requires_rs485=needs_cells or "calibration" in u or "measured" in u,
                                        **{k: u[k] for k in ("pack_ah", "calibration", "measured") if k in u})
                                   for alias, u in zip(obj["identity"]["units"], body["units"])],
                            groups=body["nut"].get("groups", []), network=body["nut"].get("allow", ""),
                            practice=points, display=display_settings(obj), preferences=summary(prefs))
            _, expected, nonce = self.reviews.pop(session)
            if digest != expected or nonce != b.get("review") or b.get("offline") is not True:
                raise ValueError
            if body["epaper"]:
                if type(b.get("epaper")) is not bool:
                    raise ValueError
                body["epaper"] = b["epaper"]
            elif b.get("epaper", False) is not False:
                raise ValueError
            for unit in body["units"]:
                if unit["rs485_port"]:
                    port = b.get("ports", {}).get(unit["id"])
                    if needs_cells and not port:
                        from fleet import Invalid
                        raise Invalid("The saved lowest-cell triggers require an RS485 adapter for each unit.")
                    if port is None:
                        raise ValueError
                    unit["rs485_port"] = port
            if obj["format"] in WITH_HISTORY:
                # Published in the same private, retryable marker as preferences.
                prefs["history"] = encode(obj["history"])
            with self.db.lock:
                if prefs and self.db.q("SELECT 1 FROM users WHERE username!='admin' OR disabled OR NOT global_admin"):
                    raise ValueError
                provision.install(self.data, body, lookups, session, recovery=obj, recipient=recipient, preferences=prefs)
                try:
                    # On the normal path reuse the decrypted stream. The durable
                    # copy is only needed after a restart or failed transaction.
                    if prefs:
                        prefs.pop("history", None)
                    self.finish_restore(prefs, obj.get("history") if obj["format"] in WITH_HISTORY else None)
                except Exception as exc:
                    raise RestorePending from exc
            return dict(ok=True)
