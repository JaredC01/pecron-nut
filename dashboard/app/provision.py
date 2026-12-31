"""First-run standalone setup. Only publish a complete, disarmed configuration."""
import base64
from collections import Counter
from contextlib import suppress
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time

from db import check_pw, hash_pw
import ble_verify
import ble_switches
import practice
import unit_identity


class Invalid(Exception):
    """Only fixed messages from this module are safe to display."""


_lock = threading.Lock()
_lan = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


def require(ok, message):
    if not ok:
        raise Invalid(message)


def nut_settings(settings):
    require(type(settings.get("enabled")) is bool, "Choose whether to enable NUT.")
    if not settings["enabled"]:
        return {"enabled": False}, None
    allow = ["127.0.0.0/8"]
    network = settings.get("allow", "")
    if network:
        try:
            net = ipaddress.IPv4Network(network) if "/" in network else None
        except ValueError:
            net = None
        require(net and any(net.subnet_of(n) for n in _lan),
                "Enter one private IPv4 network in CIDR format or leave it blank.")
        allow.append(str(net))
    password = settings.get("password", "")
    require(unit_identity.valid_monitor_password(password),
            "Use a monitor password of 16–128 printable characters without spaces, quotes, # or backslashes.")
    return {"enabled": True, "host": "0.0.0.0" if network else "127.0.0.1", "allow": allow}, {"monitor": password}


def shutdown_groups(nut):
    defaults = [{"name": "hosts", "label": "Server Rack", "enabled": True},
                {"name": "infra", "label": "Network Rack", "enabled": True}]
    raw = nut.get("groups", defaults)
    require(isinstance(raw, list), "Check the shutdown groups.")
    entries, names = [], set()
    for item in raw:
        require(isinstance(item, dict) and type(item.get("enabled")) is bool, "Check each shutdown group.")
        name, label = item.get("name"), item.get("label")
        require(isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_]{1,16}", name)
                and name.lower() not in names, "Give each shutdown group a unique ID of 1–16 letters, digits or underscores.")
        require(name.lower() not in ("reserve", "__proto__", "constructor", "tostring", "valueof",
                                     "hasownproperty", "isprototypeof", "tolocalestring") and
                (name.lower() not in ("hosts", "infra") or name == name.lower()),
                "This group ID is reserved. Choose a different ID.")
        names.add(name.lower())
        require(isinstance(label, str) and label.strip() and re.fullmatch(r"[\w .()+/-]{1,64}", label),
                "Give each group a label of 1–64 letters, digits or simple punctuation.")
        entries.append(dict(name=name, label=label.strip(), enabled=item["enabled"]))
    return entries


def account_units(api, token, region):
    """Keep the app label and product separate using one paginated lookup."""
    # The pinned 0.8.9 get_user_devices collapses both fields into productName
    # when present. Use its underlying list reader, never a second request.
    fetch = getattr(api, "_fetch_user_device_list", None)
    if not callable(fetch):
        return api.get_user_devices(token, region)
    records = fetch(token, region)
    if not isinstance(records, list):
        return None
    return [dict(device_key=row.get("deviceKey"), product_key=row.get("productKey"),
                 device_name=row.get("deviceName"), product_name=row.get("productName"))
            if isinstance(row, dict) else None for row in records]


def cloud_devices(settings):
    email, password = settings.get("email"), settings.get("password")
    require(settings.get("region") in ("na", "eu", "cn") and isinstance(email, str)
            and email.strip() and isinstance(password, str) and password,
            "Enter your Pecron sign-in details and region.")
    try:
        import cloud_api
        from constants import REGIONS
        region = REGIONS[settings["region"]]
        token = cloud_api.login(email.strip(), password, region)["token"]
        devices = account_units(cloud_api, token, region)
    except Exception:
        raise Invalid("Pecron sign-in or device lookup failed. Check your region and try again.") from None
    require(token and isinstance(devices, list), "Pecron did not return a device list. Try again.")
    return token, region, devices


def product_switches(token, region, product, writable=None):
    """Cloud property metadata is optional. Credentials and write maps never leave this call."""
    try:
        import cloud_api
        if isinstance(product, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", product):
            properties = cloud_api.get_product_tsl(token, region, product)
            ids = ble_switches.product_ids(properties)
            if writable is not None and properties[ble_switches.AC].get("access") in ("RW", "WR"):
                writable[product] = ble_switches.revision(ids)
            return ids
    except Exception:
        pass    # setup can still use generic fields, a refresh must preserve the old map
    return None


_refresh_lock = threading.Lock()


def refresh_switches(installed, body):
    require(isinstance(body, dict) and set(body) == {"id", "email", "password", "region"}
            and isinstance(body["id"], str) and re.fullmatch(r"[A-Za-z0-9_]{1,16}", body["id"]),
            "Select a configured unit and enter the Pecron sign-in details.")
    uid = body["id"]
    path = installed.with_name(uid + ".ble.json")

    def device_key():
        cfg = json.loads(installed.read_text(encoding="utf-8"))
        require(unit_identity.eligible(cfg) and any(u["id"] == uid for u in cfg["units"]),
                "Choose a local monitoring-only unit.")
        key = json.loads(path.read_text(encoding="utf-8"))["devices"][0]["device_key"]
        require(isinstance(key, str) and re.fullmatch(r"[A-Fa-f0-9]{12}", key), "Invalid configured unit.")
        return key.upper()

    require(_refresh_lock.acquire(blocking=False), "Another refresh is in progress.")
    try:
        with _lock:
            key = device_key()
        token, region, devices = cloud_devices(body)
        _, private, _ = device_choices(devices)
        matches = [d for d in private if d["device_key"].upper() == key]
        require(len(matches) == 1, "This account must list the selected unit exactly once.")
        writable = {}
        product = matches[0]["product_key"]
        ids = product_switches(token, region, product, writable)
        require(ids, "Pecron did not supply a usable switch map. The current settings are unchanged.")
        with _lock, practice.editing(installed.parent):
            require(not any(installed.parent.glob("*.protected")), "Disarm protection before refreshing the map.")
            require(device_key() == key, "Unit changed. Refresh the page and try again.")
            with tempfile.TemporaryDirectory(dir=installed.parent) as tmp:
                new = Path(tmp) / "switches.json"
                write_private(new, ids)
                proof = path.with_suffix(".ac-map")
                proof.unlink(missing_ok=True)
                os.replace(new, path.with_suffix(".switches.json"))
                if product in writable:
                    write_private(new, writable[product])
                    os.replace(new, proof)
    finally:
        _refresh_lock.release()


def mapping_status(installed, uid, status):
    try:
        ids = ble_switches.read(installed.with_name(uid + ".ble.json"))
    except (ValueError, OSError, RecursionError):
        return "unavailable"
    ble = (status.get("links") or {}).get("ble") or {}
    switches = status.get("switches") or {}
    if ids and ble.get("switch_map") != ble_switches.revision(ids):
        return "pending"
    if switches.get("ac_conflict") or switches.get("dc_conflict"):
        return "conflict"
    if ble.get("switch_error") or (ids and not ble.get("ok")):
        return "unavailable"
    return "active" if ids else "default"


def device_choices(devices):
    """Only publish explicit display fields. An identifier is not a Bluetooth address."""
    def label(value):
        if isinstance(value, str) and re.fullmatch(r"[\w .()+/-]{1,64}", value):
            return value.strip() if value.strip().lower() != "unknown" else ""
        return ""

    unique, endings, collisions = {}, set(), set()
    for d in devices:
        if not isinstance(d, dict) or not isinstance(d.get("device_key"), str):
            continue
        key = d["device_key"].upper()
        if not re.fullmatch("[0-9A-F]{12}", key):
            continue
        # Include skipped duplicate/incomplete records in collision checks.
        if key[-4:] in endings:
            collisions.add(key[-4:])
        endings.add(key[-4:])
        if key in unique or not isinstance(d.get("product_key"), str) or not d["product_key"].strip():
            unique[key] = None  # Never select an ambiguous record, including case variants.
            continue
        unique[key] = d
    public, private = [], []
    for key, d in unique.items():
        if not d:
            continue
        address = str(d.get("ble_address", "")).upper()
        if not re.fullmatch(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}", address):
            address = ""
        name = label(d.get("device_name")) or label(d.get("name"))
        product = label(d.get("product_name")) or label(d.get("name"))
        model = label(d.get("model"))
        if not model:
            models = {base + lfp for base, lfp in re.findall(
                r"(?<![A-Z0-9])([EF][0-9]{3,4})(?:[ -]?(LFP))?(?![A-Z0-9])", product.upper())}
            if len(models) == 1:
                model = models.pop()
        public.append(dict(device_key=key, ble_address=address, name=name, model=model))
        private.append(dict(device_key=d["device_key"], product_key=d["product_key"], ble_address=address))
    return public, private, collisions


def _bluetoothctl(*args, timeout):
    result = subprocess.run(["/usr/bin/bluetoothctl", *args],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            timeout=timeout, check=True, env={"LC_ALL": "C"})
    return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", result.stdout.decode("utf8", "replace"))


def nearby_units():
    """One bounded BlueZ discovery session. Never pair, connect or return raw output."""
    failure = "Bluetooth scan unavailable. Check that Bluetooth is on and try again."
    try:
        output = _bluetoothctl("--timeout", "10", "scan", "le", timeout=15)
    except (OSError, subprocess.SubprocessError):
        raise Invalid(failure) from None
    vendor = re.compile(r"QUEC_BLE_(?:[A-Za-z0-9_-]+_)?([0-9A-Fa-f]{4,12})")
    started = False
    suffixes, seen = {}, set()
    for line in output.splitlines():
        line = line.strip()
        if line == "Discovery started" or re.fullmatch(r"\[CHG\] Controller \S+ Discovering: yes", line):
            started = True
            continue
        event = re.fullmatch(r"\[(NEW|CHG)\] Device ((?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}) (.+)", line)
        if not event:
            continue
        kind, address, detail = event.groups()
        address = address.upper()
        # BlueZ can list cached devices first. Require a live sighting in this scan.
        signal = re.fullmatch(r"RSSI: (?:0x[0-9a-fA-F]+ \(-?\d+\)|-?\d+)", detail)
        if started and (kind == "NEW" or signal or detail.startswith("Name: ")):
            seen.add(address)
        if kind == "CHG" and not detail.startswith("Name: "):
            continue
        name = detail if kind == "NEW" else detail[6:]
        match = vendor.fullmatch(name)
        if match:
            suffixes.setdefault(address, set()).add(match[1].upper())
        elif not started and kind == "CHG":
            suffixes.pop(address, None)
        elif started and (kind == "CHG" or name.upper() != address.replace(":", "-")):
            # Keep conflicts in either order, including a later cached alias.
            # A NEW event can show the address itself until a name arrives.
            suffixes.setdefault(address, set()).add(None)
    require(started, failure)
    # Repeat scans may produce only RSSI changes. Join names by exact live
    # address, never suggest a cached device with no sighting in this scan.
    if seen:
        try:
            known = _bluetoothctl("devices", timeout=3)
        except (OSError, subprocess.SubprocessError):
            known = ""
        for line in known.splitlines():
            fields = line.strip().split(maxsplit=2)
            if len(fields) != 3 or fields[0] != "Device" or fields[1].upper() not in seen:
                continue
            match = vendor.fullmatch(fields[2])
            if match:
                suffixes.setdefault(fields[1].upper(), set()).add(match[1].upper())
    return {addr: endings for addr, endings in suffixes.items() if addr in seen and any(endings)}


def scan_choices(units, sightings, collisions):
    """Require the entire advertised suffix and uniqueness on both sides."""
    reserved = {addr for _, addr in units if addr}
    results = []
    for key, address in units:
        suffix = key[-4:]
        candidates = [addr for addr, endings in sightings.items()
                      if any(end and key.endswith(end) for end in endings)]
        if address:
            match = "provided"
        elif not candidates:
            match = "missing"
        elif (suffix in collisions or len(candidates) != 1 or candidates[0] in reserved
              or len(sightings[candidates[0]]) != 1):
            match = "ambiguous"
        else:
            address, match = candidates[0], "nearby"
        results.append(dict(device_key=key, ble_address=address, match=match))
    return {"devices": results}


class Lookups:
    """One short-lived list per authenticated setup session, held only in this process."""
    ttl = 600

    def __init__(self):
        self.entries = {}
        self.lock = threading.Lock()

    def discard(self, session, ref=None):
        with self.lock:
            item = self.entries.get(session)
            if item and (ref is None or item["ref"] == ref):
                self.entries.pop(session)["timer"].cancel()

    def clear(self):
        with self.lock:
            for item in self.entries.values():
                item["timer"].cancel()
            self.entries.clear()

    def prune(self, db):
        """Drop pending Pecron sessions when their dashboard sessions are revoked."""
        with self.lock:
            sessions = list(self.entries)
        for session in sessions:
            if not db.q("SELECT 1 FROM sessions WHERE th = ?", (session,), one=True):
                self.discard(session)

    def find(self, data, session, settings):
        with _lock:
            require(not (Path(data) / "configured").exists(), "Setup is already complete.")
            token, region, devices = cloud_devices(settings)
            public, private, collisions = device_choices(devices)
            self.discard(session)
            ref = ""
            if private:
                ref = secrets.token_urlsafe(24)
                timer = threading.Timer(self.ttl, self.discard, args=(session, ref))
                timer.daemon = True
                # Preserve the existing NUT password reuse check without keeping the password.
                verifier = hash_pw(settings["password"])
                with self.lock:
                    require(len(self.entries) < 8, "Too many open lookups. Try again later.")
                    self.entries[session] = dict(ref=ref, expires=time.monotonic() + self.ttl, timer=timer,
                                                 verifier=verifier, cloud=(token, region, private), collisions=collisions,
                                                 verified={})
                    timer.start()
            return dict(devices=public, skipped=len(devices) - len(public), lookup=ref, expires_in=self.ttl)

    def _current(self, session, ref):
        item = self.entries.get(session)
        require(item and item["ref"] == ref and time.monotonic() < item["expires"],
                "This list is no longer available. Find units again.")
        return item

    def scan(self, data, session, ref):
        # Serialize with setup so discovery cannot overlap monitoring startup.
        require(_lock.acquire(blocking=False), "Setup is busy. Try again shortly.")
        try:
            require(not (Path(data) / "configured").exists(), "Setup is already complete.")
            with self.lock:
                self._current(session, ref)
            sightings = nearby_units()
            with self.lock:
                item = self._current(session, ref)
                units = [(d["device_key"].upper(), d["ble_address"]) for d in item["cloud"][2]]
                return scan_choices(units, sightings, item["collisions"])
        finally:
            _lock.release()

    def verify(self, data, session, body):
        """Verify one selection without consuming the list or publishing any setup files."""
        require(isinstance(body, dict) and set(body) == {"device_key", "ble_address", "enrollment"},
                "Select one unit to verify.")
        key, address, source = body["device_key"], body["ble_address"], body["enrollment"]
        require(isinstance(key, str) and re.fullmatch("[0-9A-Fa-f]{12}", key)
                and isinstance(address, str) and re.fullmatch("(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", address),
                "Check the device key and Bluetooth address.")
        key, address = key.upper(), address.upper()
        require(isinstance(source, dict), "Choose a device list or import a file.")
        cloud = source.get("method") == "cloud"
        if cloud:
            require(set(source) == {"method", "lookup"} and isinstance(source["lookup"], str),
                    "Find units before verifying.")
        else:
            devices = source.get("devices")
            require(source.get("method") == "import" and set(source) == {"method", "devices"}
                    and isinstance(devices, list) and len(devices) == 1 and isinstance(devices[0], dict)
                    and set(devices[0]) <= {"device_key", "auth_key", "ble_address"},
                    "Choose one unit from the imported file.")
        require(_lock.acquire(blocking=False), "Setup is busy. Try again shortly.")
        try:
            require(not (Path(data) / "configured").exists(), "Setup is already complete.")
            account = None
            if cloud:
                with self.lock:
                    item = self._current(session, source["lookup"])
                    account = item["cloud"]
                    item["verified"].pop(key, None)
            device = enroll(source, {key: address}, account)[key]
            if cloud:
                with self.lock:
                    self._current(session, source["lookup"])  # the key request can outlast the list
            sample = verify_bluetooth(device)
            if cloud:
                with self.lock:
                    item = self._current(session, source["lookup"])
                    # Save the very same key we tested, only for that exact address.
                    item["verified"][key] = device
            return dict(verified=True, **sample)
        finally:
            _lock.release()

    def take(self, session, ref, users):
        with self.lock:
            item = self._current(session, ref)
            self.entries.pop(session)["timer"].cancel()
        require(not users or not check_pw(users["monitor"], item["verifier"]), "Use a separate password for NUT.")
        return item["cloud"], item["verified"]


def verify_bluetooth(device):
    """Isolate the blocking Bluetooth library. The key only travels over a private pipe."""
    failure = ("Could not verify the connection. Check the address, keep the unit nearby and make sure "
               "another device isn't using its Bluetooth connection.")
    try:
        with subprocess.Popen([sys.executable, "-I", "-B", str(Path(ble_verify.__file__).resolve())],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              start_new_session=True) as proc:
            completed = False
            try:
                output, _ = proc.communicate(json.dumps(device).encode("ascii"), timeout=30)
                require(proc.returncode == 0, failure)
                sample = ble_verify.public_status(json.loads(output))
                completed = True
                return sample
            except subprocess.TimeoutExpired:
                # Give the worker a chance to disconnect normally before sweeping its helpers.
                with suppress(ProcessLookupError, subprocess.TimeoutExpired):
                    proc.terminate()
                    proc.wait(timeout=2)
                raise Invalid("Bluetooth verification timed out. Check the address and try again.") from None
            finally:
                # A failed worker can exit before it records the gatttool handle. The process
                # group can outlive its leader even when terminate() returned promptly.
                if not completed:
                    with suppress(ProcessLookupError):
                        os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, ValueError, TypeError, RecursionError, subprocess.SubprocessError):
        raise Invalid(failure) from None


def enroll(settings, requested, cloud=None, verified=None):
    method = settings["method"]
    if method == "import":
        devices = settings.get("devices")
    elif method == "cloud":
        token, region, devices = cloud if cloud is not None else cloud_devices(settings)
    else:
        raise Invalid("Choose local import or Pecron sign-in.")
    require(isinstance(devices, list), "A device list is required.")
    selected = {}
    for key in requested:
        found = [d for d in devices if isinstance(d, dict) and isinstance(d.get("device_key"), str)
                 and d["device_key"].upper() == key]
        require(len(found) == 1, "Each unit must match exactly one enrolled device.")
        d = found[0]
        if method == "cloud":
            require(isinstance(d.get("product_key"), str) and d["product_key"].strip(),
                    "Pecron did not return a product key for this unit.")
        address = (requested[key] or d.get("ble_address") or "").upper()
        require(re.fullmatch(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}", address),
                "Enter a valid Bluetooth address for each unit.")
        selected[key] = (d, address)
    require(len({address for d, address in selected.values()}) == len(selected),
            "Each unit needs its own Bluetooth address.")
    result, maps, writable = {}, {}, {}
    for key, (d, address) in selected.items():
        checked = (verified or {}).get(key)
        if method == "cloud" and checked and checked["ble_address"] == address:
            auth = checked["auth_key"]
        elif method == "cloud":
            try:
                import cloud_api
                auth = cloud_api.get_auth_key(token, region, d["product_key"], d["device_key"])
            except Exception:
                raise Invalid("Pecron could not provide the selected Bluetooth key.") from None
        else:
            auth = d.get("auth_key")
        try:
            valid = isinstance(auth, str) and len(base64.b64decode(auth, validate=True)) in (16, 24, 32)
        except ValueError:
            valid = False
        require(valid, "A selected device has an invalid Bluetooth key.")
        # Do not carry account data, tokens, paths or custom write maps into the reader.
        result[key] = {"device_key": key, "ble_address": address, "auth_key": auth}
        if method == "cloud":
            product = d["product_key"]
            if product not in maps:
                maps[product] = product_switches(token, region, product, writable) or (checked or {}).get("switch_ids")
            if maps[product]:
                result[key]["switch_ids"] = maps[product]
                if product in writable:
                    result[key]["write_map_revision"] = writable[product]
    return result


def write_private(path, obj):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
        json.dump(obj, f)  # valid YAML, with unambiguous string types
        f.flush()
        os.fsync(f.fileno())


class Identities:
    """Project only public fields. Bind review to the session, base revision and exact proposed edits."""

    def __init__(self, installed, site):
        self.installed, self.site = installed, site
        self.path = installed.with_name("identity.json")
        self.reviews = {}
        self.tests = {}

    def _read(self):
        cfg = json.loads(self.installed.read_text(encoding="utf-8"))
        return cfg, unit_identity.read(cfg, self.path)

    def load_location(self):
        with _lock:
            _, obj = self._read()
            self.site.update(obj["location"])

    def view(self, session, body=None, *, connections=False):
        with _lock:
            cfg, current = self._read()
            revision = unit_identity.revision(current)
            obj = current
            if body is not None:
                require(isinstance(body, dict) and body.get("action") in ("preview", "apply"),
                        "Review the changes before applying them.")
                require(body.get("revision") == revision, "Settings changed. Refresh and review the changes again.")
                try:
                    obj = unit_identity.propose(cfg, current, body)
                except ValueError as e:
                    raise Invalid(str(e)) from None
                now = time.monotonic()
                ticket = (revision, unit_identity.revision(obj))
                self.reviews = {key: item for key, item in self.reviews.items() if item[1] > now}
                if body["action"] == "preview":
                    self.reviews[session] = (ticket, now + 600)
                else:
                    require(body.get("acknowledge") is True and self.reviews.get(session, (None,))[0] == ticket,
                            "Review and confirm these changes again.")
                    with practice.editing(self.path.parent), tempfile.TemporaryDirectory(dir=self.path.parent) as tmp:
                        require(not any(self.installed.parent.glob("*.protected")), "Disarm protection before editing IDs.")
                        new = Path(tmp) / "identity.json"
                        write_private(new, obj)
                        os.replace(new, self.path)
                    self.site.update(obj["location"])
                    self.reviews.clear()
                    revision = ticket[1]
            rows = []
            for unit, row in zip(cfg["units"], obj["units"]):
                groups = unit.get("thresholds", cfg["thresholds"])["groups"] if cfg["nut"]["enabled"] else []
                rows.append(dict(id=row["id"], name=row["name"], short_code=row["short_code"],
                                 model=unit["model"], capacity_wh=unit["ble"]["capacity_wh"],
                                 nut_ids=[f"{row['short_code']}-{g['name']}" for g in groups],
                                 legacy_nut_ids=unit_identity.legacy_ids(cfg, unit, row)))
                if unit.get("calibrated"):
                    rows[-1]["calibration"] = practice.calibration(unit, cfg)
                if unit.get("measured"):
                    rows[-1]["measured"] = practice.measured(unit["measured"])
                    rows[-1]["measurement_revision"] = unit_identity.revision([unit["id"], unit["measured"]])
                if connections:
                    rows[-1]["rs485"] = {"port": unit["rs485"]["port"],
                                         "generation": unit["rs485"].get("generation")}
                    if unit.get("calibrated") or unit.get("measured"):
                        continue
                    saved = unit_identity.saved_ratings(unit)
                    if saved:
                        rows[-1]["rs485"]["saved_ratings"] = saved
                    if unit["rs485"]["port"]:
                        rows[-1]["rs485"]["ratings"] = dict(
                            saved=saved, revision=unit_identity.rating_revision(unit["id"], unit["rs485"], saved))
            return dict(revision=revision, location=obj["location"], units=rows)

    def calibration(self, body):
        require(isinstance(body, dict), "Check the calibration request.")
        action = body.get("action")
        extra = {"start": {"acknowledge", "mode"}, "status": set(), "save": {"token", "acknowledge"},
                 "cancel": {"token"}, "clear": {"revision", "acknowledge"}}
        require(isinstance(action, str) and action in extra and set(body) == {"id", "action"} | extra[action],
                "Check the calibration request.")
        with _lock:
            cfg, _ = self._read()
            require(any(u["id"] == body["id"] and u["rs485"]["enabled"] for u in cfg["units"]),
                    "Select a unit with an RS485 adapter.")
        return self._command(dict(body, action="calibration", operation=action))

    def reset_monitor(self, password):
        require(unit_identity.valid_monitor_password(password),
                "Use 16–128 printable characters without spaces, quotes, # or backslashes.")
        require(_lock.acquire(blocking=False), "Another configuration change is in progress.")
        try:
            cfg, _ = self._read()
            require(cfg["nut"]["enabled"], "NUT is disabled.")
            self._command(dict(action="reset_monitor", password=password))
        finally:
            _lock.release()

    def manage(self, session, body, *, retire=False, ratings=False):
        """Only the local admin may use this bridge. Keep setup and recovery serialized."""
        require(isinstance(body, dict), "Invalid unit request.")
        require(_lock.acquire(blocking=False), "A configuration check is running. Try again shortly.")
        try:
            cfg, current = self._read()
            action = body.get("action")
            if not retire and not ratings and body == {"action": "list"}:
                return {"adapters": _adapters()}
            uid = body.get("id")
            unit = next((u for u in cfg["units"] if u["id"] == uid), None)
            require(unit, "Select a configured unit.")
            if (unit.get("calibrated") or unit.get("measured")) and not retire:
                require(not ratings and body.get("port"), "Keep RS485 and the measured pack capacities for this unit.")
            if ratings:
                saved = unit_identity.saved_ratings(unit)
                require(set(body) == {"id", "pack_ah", "revision", "acknowledge"}
                        and body["acknowledge"] is True and unit["rs485"]["port"]
                        and body["revision"] == unit_identity.rating_revision(uid, unit["rs485"], saved),
                        "Refresh and confirm the pack ratings again.")
                try:
                    unit_identity.pack_settings(body["pack_ah"])
                except ValueError as e:
                    raise Invalid(str(e)) from None
                return self._command(dict(body, action="ratings"))
            if retire:
                require(set(body) == {"id", "nut_id", "revision", "acknowledge"}
                        and body["acknowledge"] is True and body["revision"] == unit_identity.revision(current),
                        "Refresh the NUT IDs and confirm the removal again.")
                row = next(r for r in current["units"] if r["id"] == uid)
                require(body["nut_id"] in unit_identity.legacy_ids(cfg, unit, row),
                        "Only a previous NUT ID for this unit can be removed.")
                result = self._command(dict(body, action="retire"))
                self.reviews.clear()
                return result
            port, previous = body.get("port"), body.get("previous")
            require(action in ("test", "apply") and isinstance(port, str)
                    and previous == unit["rs485"]["port"]
                    and not set(body) - {"id", "action", "port", "previous", "acknowledge"},
                    "Check the adapter assignment and refresh before trying again.")
            require(action == "apply" or port, "Choose an adapter to test.")
            key = (session, uid)
            now = time.monotonic()
            self.tests = {k: v for k, v in self.tests.items() if v[1] > now}
            tested = self.tests.pop(key, None)
            if port:
                require(all(u is unit or u["rs485"]["port"] != port for u in cfg["units"]),
                        "Choose a different adapter for each unit.")
                adapter = next((a for a in _adapters() if a["port"] == port), None)
                require(adapter, "The adapter is missing or has changed. Run Autofind again.")
                ticket = (previous, port, adapter["socket"], unit.get("charge"))
            if action == "apply":
                require(body.get("acknowledge") is True and port != previous, "Confirm a new connection.")
                require(not port or (tested and tested[0] == ticket and tested[1] > time.monotonic()),
                        "Test the selected adapter again before applying.")
            result = self._command(body)
            if action == "test":
                self.tests[key] = (ticket, time.monotonic() + 300)
            else:
                self.tests.clear()
            return result
        finally:
            _lock.release()

    def _command(self, request):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(25 if request.get("action") == "apply" else 15)
            client.connect(str(self.installed.with_name("admin.sock")))
            client.sendall(json.dumps(request).encode() + b"\n")
            with client.makefile("rb") as stream:
                response = json.loads(stream.readline(4096))
        if not isinstance(response, dict) or response.get("unconfirmed"):
            raise ValueError
        if response.get("error"):
            # An older monitor reports unexpected exceptions as ordinary errors.
            if request.get("action") in ("reset_monitor", "dynamic_points", "fixed_points"):
                if response.get("refused") is not True:
                    raise ValueError
                if response.get("changed") is True:
                    raise practice.Changed(response["error"])
            raise Invalid(response["error"])
        if response.get("ok") is not True:
            raise ValueError
        return response


def sizing(values, wh):
    """Build a practice plan only. Match the node's load efficiencies and trigger formula."""
    require(values.get("ack") is True, "Acknowledge the limitations of reported charge.")
    for k, limit in (("reserve_wh", wh - 1), ("full_load_w", 3600), ("network_load_w", 3600),
                     ("server_min", 120), ("network_min", 120), ("network_hold_min", 1440), ("margin_pct", 50)):
        require(type(values.get(k)) is int and 1 <= values[k] <= limit, "Check sizing values and capacity.")
    net, full = values["network_load_w"], values["full_load_w"]
    hold, reserve = values["network_hold_min"] / 60, values["reserve_wh"]
    require(net < full and values["network_hold_min"] > values["network_min"] + 1,
            "Check the Network Rack load and hold time.")
    first = reserve + hold * net / 0.85 + values["server_min"] / 60 * full / 0.9
    require(round(first) < round(wh * (100 - values["margin_pct"]) / 100),
            "Capacity after the charge margin must exceed the Server Rack threshold.")
    return {"reserve_wh": reserve, "network_load_w": net, "full_load_w": full,
            "soc_fallback_margin_pct": values["margin_pct"], "network_hold_h": hold,
            "groups": [{"name": "hosts", "label": "Server Rack", "shutdown_min": values["server_min"]},
                       {"name": "infra", "label": "Network Rack", "shutdown_min": values["network_min"],
                        "before_cut_min": values["network_min"] + 1}]}


def _fixed_points(cfg):
    return bool(cfg.get("practice_file")) and not any("thresholds" in u for u in cfg["units"])


def point_source(path):
    """Return (kind, unit IDs and names). An absent fixed file alone never implies a migration."""
    try:
        cfg = json.loads(path.with_name("node.yaml").read_text(encoding="utf-8"))
        if cfg["nut"]["enabled"] and cfg["units"]:
            if _fixed_points(cfg) and path.is_file():
                return "fixed", []
            if not cfg.get("practice_file") and any(u.get("thresholds") for u in cfg["units"]):
                return "load_based", [(u["id"], u["name"]) for u in cfg["units"]]
    except (OSError, KeyError, TypeError, ValueError, AttributeError, RecursionError):
        pass
    return None, []


def dynamic(path, body=None):
    """Read or preview locally. Only the running monitor can commit a mode change."""
    with _lock:
        cfg = json.loads(path.with_name("node.yaml").read_text(encoding="utf8"))
        if body is None:
            return dict(editors=practice.editors(cfg, path))
        require(isinstance(body, dict) and body.get("action") in ("preview", "save"),
                "Choose preview or save.")
        try:
            t, _ = practice.prepare_dynamic(cfg, path, body.get("id"), body.get("revision"), body.get("values"))
        except practice.Changed:
            raise
        except ValueError as e:
            raise Invalid(str(e)) from None
        return dict(plan=practice.plan(t))


def save_plan(identities, uid, revision, values, *, fixed=False):
    require(identities and isinstance(revision, str) and len(revision) == 64, "Refresh the shutdown points.")
    command = dict(action="fixed_points" if fixed else "dynamic_points", ack=True,
                   id=uid, revision=revision, values=values, expires=time.time()+12)
    require(len(json.dumps(command)) < 2048, "Check the shutdown fields.")
    return identities._command(command)


def points(path, values=None):
    """Only a practice plan can change here. Unit identity, NUT and control settings stay fixed."""
    with _lock, practice.editing(path.parent):
        cfg = json.loads(path.with_name("node.yaml").read_text(encoding="utf-8"))
        require(_fixed_points(cfg), "Load-based shutdown points are read-only.")
        current = json.loads(path.read_text(encoding="utf-8"))
        current["capacity_wh"] = min(practice.usable_wh(u) for u in cfg["units"])
        if values is None:
            return current
        require(current.get("mode") != "dynamic", "Review the switch to fixed points on this Pi first.")
        require(not any(path.parent.glob("*.protected")), "Disarm protection before editing shutdown points.")
        require(isinstance(values, dict) and values.get("ack") is True,
                "Acknowledge the limitations of reported charge.")
        try:
            saved = practice.validate(current["groups"], current["capacity_wh"], values)
        except ValueError as e:
            raise Invalid(str(e)) from None
        with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
            new = Path(tmp) / "points.json"
            write_private(new, saved)
            os.replace(new, path)
        return saved


_display_worker = Path(__file__).resolve().parent.parent.parent / "node/epaper/standalone.py"
_display_status = Path("/run/pecron-epaper/status.json")
DISPLAY_LAYOUTS = ("current", "cells", "strips", "voltages")


def _display_choice(enabled, rotate, layout="current"):
    require(type(enabled) is bool and type(rotate) is int and rotate in (0, 180),
            "Choose the display and an orientation of 0 or 180 degrees.")
    require(not enabled or _display_worker.is_file(), "Display support is unavailable on this installation.")
    require(layout in DISPLAY_LAYOUTS, "Choose a supported e-paper layout.")
    # The default retains the original on-disk and backup format.
    return dict(enabled=enabled, rotate=rotate, **({"layout": layout} if layout != "current" else {}))


def _panel_state(request, rotate):
    # PrivateDevices hides SPI from the web service. Trust only a recent
    # supervisor/driver report, never the existence of a rendered PNG.
    now = time.time()
    changed = request.stat().st_mtime
    pending = "starting" if now - changed < 120 else "error"
    try:
        updated = _display_status.stat().st_mtime
        if updated < changed or not 0 <= now - updated < 120:
            return pending
        status = json.loads(_display_status.read_text(encoding="utf-8"))
        if not isinstance(status, dict):
            return "error"
        # A retiring worker can publish after the new request. Supervisor
        # reports have no orientation and apply before the worker starts.
        if "rotate" in status and status["rotate"] != rotate:
            return pending
        if status.get("last_error") or status.get("node_ok") is False:
            return "error"
        if status.get("state") in ("restart", "error", "starting"):
            return status["state"]
        if "rotate" not in status:
            return pending
        if status.get("state") == "not_detected":
            return "not_detected"
        if (status.get("installed") is True and status.get("node_ok") is True
                and status.get("frame_shown") is True and status.get("last_refresh")):
            # Older workers only knew the write returned. Don't infer a hardware reply.
            if status.get("state") == "active" and status.get("response_verified") is True:
                return "active"
            return "not_detected"
        if status.get("installed") is True and status.get("frame_shown") is False:
            return "starting"
    except (OSError, ValueError, RecursionError):
        pass
    return pending


def saved_display(folder):
    # Only display.json starts the systemd service. Keep orientation separately when off.
    for enabled, name in ((True, "display.json"), (False, "display-off.json")):
        path = folder / name
        if path.is_file():
            saved = json.loads(path.read_text(encoding="utf-8"))
            require(isinstance(saved, dict) and saved.get("enabled") is enabled, "Invalid display settings.")
            return _display_choice(enabled, saved.get("rotate"), saved.get("layout", "current"))
    return dict(enabled=False, rotate=0)


def display(installed, values=None):
    """A single local opt-in, confirmed separately on replacement hardware."""
    path = installed.with_name("display.json")
    with _lock:
        cfg = json.loads(installed.read_text(encoding="utf-8"))
        available = (unit_identity.eligible(cfg) and cfg.get("epaper", {}).get("managed") is True
                     and _display_worker.is_file())
        if values is not None:
            require(available, "Display support is unavailable on this installation.")
            require(isinstance(values, dict) and set(values) in ({"enabled", "rotate"}, {"enabled", "rotate", "layout"}),
                    "Invalid display settings.")
            layout = values["layout"] if "layout" in values else saved_display(path.parent).get("layout", "current")
            choice = _display_choice(values["enabled"], values["rotate"], layout)
            target = path if choice["enabled"] else path.with_name("display-off.json")
            with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
                new = Path(tmp) / target.name
                write_private(new, choice)
                os.replace(new, target)
            if not choice["enabled"]:
                path.unlink(missing_ok=True)
        if not available:
            return dict(enabled=False, rotate=0, state="unavailable")
        saved = saved_display(path.parent)
        return dict(saved, state=_panel_state(path, saved["rotate"]) if saved["enabled"] else "off")


_tty_root = Path("/sys/class/tty")
_serial_link = re.compile(r"/dev/serial/by-(?:id|path)/[a-zA-Z0-9_+@:-][a-zA-Z0-9_+.@:-]*")


def _usb_metadata():
    """Read udev's published links through sysfs. The web service has a private /dev."""
    try:
        entries = [p for p in _tty_root.iterdir() if re.fullmatch(r"tty(?:USB|ACM)[0-9]+", p.name)]
        deadline = time.monotonic() + 5
        for entry in entries:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            info = subprocess.run(["/usr/bin/udevadm", "info", "--query=property", "--path=" + str(entry)],
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  timeout=min(2, remaining), check=True, env={"LC_ALL": "C"})
            props = dict(line.split("=", 1) for line in info.stdout.decode("utf-8", "replace").split("\n")
                         if "=" in line)
            if props.get("DEVNAME") == "/dev/" + entry.name and props.get("ID_BUS") == "usb":
                yield props
    except (OSError, subprocess.SubprocessError):
        raise Invalid("Could not list USB adapters. Try Autofind again or use Bluetooth only.") from None


def _socket_label(path):
    name = Path(path).name.removeprefix("platform-")
    match = re.fullmatch(r"(.+)-usb(?:v[0-9]+)?-[0-9]+:([0-9.]+):[0-9.]+(?:-port[0-9]+)?", name)
    return f"USB {match[2]} ({match[1]})" if match else name


def _adapters():
    rows = [(p, {link for link in p.get("DEVLINKS", "").split() if _serial_link.fullmatch(link)})
            for p in _usb_metadata()]
    owners = Counter(link for _, links in rows for link in links)
    serials = Counter(p.get("ID_SERIAL_SHORT") for p, _ in rows)
    choices = []
    for props, links in rows:
        serial = props.get("ID_SERIAL_SHORT")
        unique = sorted(link for link in links if owners[link] == 1)
        ids = [link for link in unique if link.startswith("/dev/serial/by-id/usb-")]
        paths = [link for link in unique if link.startswith("/dev/serial/by-path/")]
        path = min(paths, key=lambda x: ("-usb-" not in x, x), default="")
        model = re.sub(r"[^a-zA-Z0-9.+()-]+", " ", props.get("ID_MODEL", "")).strip()[:64] or "USB serial"
        if ids and serial and serials[serial] == 1 and re.fullmatch(r"[a-zA-Z0-9_+.@:-]+", serial):
            suffix = f" · {_socket_label(path)}" if path else ""
            choices.append(dict(port=ids[0], label=f"{model} · {serial}{suffix}", by_port=False, socket=path))
        elif path:
            # Devices with no serial or cloned serials need a physical socket binding.
            choices.append(dict(port=path, label=f"{model} · {_socket_label(path)}", by_port=True, socket=path))
    return sorted(choices, key=lambda a: a["port"])


def adapters(data):
    require(_lock.acquire(blocking=False), "Setup is busy. Try Autofind again.")
    try:
        require(not (Path(data) / "configured").exists(), "Setup is already complete.")
        return {"adapters": _adapters()}
    finally:
        _lock.release()


def _check_ports(ports):
    if ports:
        require(ports <= {a["port"] for a in _adapters()},
                "An RS485 adapter is missing or has changed. Run Autofind and check each selection.")


def install(data, body, lookups=None, session=None, *, recovery=None, preview=False, recipient=None,
            preferences=None):
    dest = Path(data) / "configured"
    with _lock:
        require(not dest.exists(), "Setup is already complete.")
        panel = _display_choice(body.get("epaper"), body.get("epaper_rotate", 0), body.get("epaper_layout", "current"))
        try:
            location = unit_identity.location(body.get("location", {"name": "Local UPS", "code": "local"}))
        except ValueError as e:
            raise Invalid(str(e)) from None
        nut, users = nut_settings(body["nut"])
        if users and users["monitor"] == body["enrollment"].get("password"):
            raise Invalid("Use a separate password for NUT.")
        units, requested, ids, ports = [], {}, set(), set()
        entries = shutdown_groups(body["nut"]) if nut["enabled"] else []
        groups = [{"name": e["name"], "label": e["label"]} for e in entries if e["enabled"]]
        require(not nut["enabled"] or groups, "Enable at least one shutdown group or turn off NUT.")
        require(isinstance(body.get("units"), list), "Add at least one unit.")
        for unit in body["units"]:
            uid, key = unit["id"], unit["device_key"].upper()
            require(uid.lower() != "all", "The code ALL is reserved for the combined view.")
            require(re.fullmatch(r"[A-Za-z0-9_]{1,16}", uid) and uid.upper() not in ids,
                    "Enter a unique unit code using 1–16 letters, digits or underscores.")
            ids.add(uid.upper())
            require(re.fullmatch(r"[0-9A-F]{12}", key) and key not in requested,
                    "Each unit needs a unique 12-digit hexadecimal device key.")
            requested[key] = unit.get("ble_address")
            port = unit.get("rs485_port", "")
            require(isinstance(port, str), "Choose an RS485 adapter or Bluetooth only.")
            if port:
                require(_serial_link.fullmatch(port) and port not in ports,
                        "Choose a different RS485 adapter for each unit or use Bluetooth only.")
                ports.add(port)
            wh = unit["capacity_wh"]
            require(type(wh) is int and 0 < wh <= 1_000_000, "Enter total usable capacity in whole Wh.")
            require(all(re.fullmatch(r"[\w .()+/-]{1,64}", unit[f]) and unit[f].strip() for f in ("name", "model")),
                    "Use a short unit name and model with letters, digits and simple punctuation.")
            units.append({"id": uid, "name": unit["name"].strip(), "model": unit["model"].strip(),
                          "ble": {"enabled": True, "config": str(dest / (uid + ".ble.json")), "capacity_wh": wh},
                          "rs485": {"enabled": bool(port), "port": port}})
            if recovery is not None and "calibration" in unit:
                profile = unit["calibration"]
                require(users and port and "pack_ah" not in unit and "sizing" not in unit,
                        "A calibrated unit needs its RS485 adapter and both NUT groups.")
                charge = practice.calibrated(profile, groups, wh)
                if "pack_names" in profile:
                    units[-1]["rs485"]["names"] = profile["pack_names"]
                units[-1].update(calibrated=True, charge=charge, thresholds=profile["thresholds"])
            elif recovery is not None and "pack_ah" in unit:
                units[-1]["charge"] = unit_identity.pack_settings(unit["pack_ah"])
            if recovery is not None and "measured" in unit:
                measured = practice.measured(unit["measured"])
                require(port and set(measured["packs"]) == set(units[-1].get("charge", {}).get("packs", measured["packs"])),
                        "Check the measured pack list and assign its RS485 adapter.")
                units[-1]["measured"] = measured
                practice.check_load_plan(units[-1])
            if unit.get("sizing") is not None:
                require("groups" not in body["nut"], "Set shutdown points in Admin after setup.")
                units[-1]["thresholds"] = sizing(unit["sizing"], wh)  # legacy setup payload
        require(units, "Add at least one unit.")
        if not preview:
            _check_ports(ports)
        enrollment = body["enrollment"]
        cloud = verified = None
        if "lookup" in enrollment:
            require(lookups and session and enrollment.get("method") == "cloud",
                    "Find units again before continuing.")
            cloud, verified = lookups.take(session, enrollment["lookup"], users)
        devices = enroll(enrollment, requested, cloud, verified)
        cfg = {"site": dict(location, id="local"), "data_dir": str(data / "node"),
               "units": units, "nut": nut, "epaper": {"enabled": False, "managed": True}, "monitor_only": True,
               "thresholds": {"groups": groups},
               "http": {"host": "127.0.0.1", "port": 8080, "https_port": 0},
               "shutdown": {"armed": False}, "ac_control": {"armed": False}}
        identity = plan = None
        if recovery is not None:
            if any(u.get("calibrated") for u in units):
                require(all(u.get("calibrated") for u in units) and recovery.get("practice") is None,
                        "Do not mix measured load-based plans and fixed shutdown points.")
                delays = {u["calibration"]["min_off_s"] for u in body["units"]}
                require(len(delays) == 1, "The minimum AC off time must match across units.")
                cfg["ac_control"]["min_off_s"] = delays.pop()
            identity = unit_identity.validate(cfg, recovery["identity"])
            maps = recovery.get("switch_maps", {})
            require(isinstance(maps, dict), "Invalid Bluetooth switch maps.")
            for key, ids in maps.items():
                require(isinstance(key, str) and re.fullmatch("[0-9a-fA-F]{12}", key)
                        and key.upper() in devices and "switch_ids" not in devices[key.upper()],
                        "Each Bluetooth switch map must match one restored unit.")
                devices[key.upper()]["switch_ids"] = ble_switches.validate(ids)
            if recovery.get("practice") is not None:
                plan = practice.saved_points(groups, min(practice.usable_wh(u) for u in units), recovery["practice"],
                                             cells=all(u["rs485"]["enabled"] for u in units))
        if preview:
            return
        with tempfile.TemporaryDirectory(dir=data) as tmp:
            stage = Path(tmp)
            if panel["enabled"]:
                write_private(stage / "display.json", panel)
            elif panel["rotate"] or panel.get("layout"):
                write_private(stage / "display-off.json", panel)
            if recipient:
                write_private(stage / "recipient.json", recipient)
            if preferences is not None:
                write_private(stage / "restore-pending.json", preferences)
            if recovery is not None:
                for unit in units:
                    write_private(stage / (unit["id"] + ".recommission"), True)
            if identity:
                write_private(stage / "identity.json", identity)
            for unit, key in zip(units, requested):
                config = stage / (unit["id"] + ".ble.json")
                device = dict(devices[key])
                ids = device.pop("switch_ids", None)
                proof = device.pop("write_map_revision", None)
                if ids:
                    write_private(config.with_suffix(".switches.json"), ids)
                    if proof and recovery is None:
                        write_private(config.with_suffix(".ac-map"), proof)
                write_private(config, {"devices": [device]})
            if users:
                nut["groups"] = entries
                if not any("thresholds" in unit for unit in units):
                    cfg["practice_file"] = str(dest / "practice.json")
                    write_private(stage / "practice.json", plan or {
                        "capacity_wh": min(practice.usable_wh(u) for u in units),
                        "groups": [dict(g, wh=None, shutdown_min=None) for g in groups],
                        "reserve_wh": None, "full_load_w": None, "margin_pct": 10, "configured": False})
                nut["users_file"] = str(dest / "nut-users.json")
                write_private(stage / "nut-users.json", users)
            write_private(stage / "node.yaml", cfg)
            _check_ports(ports)
            stage.rename(dest)
        if lookups:
            lookups.clear()
