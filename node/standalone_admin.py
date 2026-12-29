"""Small local-only bridge for the sandboxed web service. Never exposed on HTTP/NUT."""
import json
import os
import re
import secrets
import socket
import stat
import tempfile
import threading
import time
from pathlib import Path

import nutd
import unit_identity
from charge import ChargeCounter
from readers import RS485Reader
from state import BLE_STALE_S, TICK_STALE_S, validate_hardware


class Refused(Exception):
    """Only fixed, public messages are returned to the dashboard."""


def require(ok, message):
    if not ok:
        raise Refused(message)


def save(path, obj):
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / path.name
        with staged.open("x", encoding="utf8") as f:
            os.chmod(staged, 0o600)
            json.dump(obj, f, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(staged, path)


def reader(state, config):
    """Candidate frames never enter history or charge counting until the reader is committed."""
    def record(src, rec):
        with state.reader_lock:
            if state.readers.get(src) is worker:
                state.on_record(src, rec)
            elif not worker.stop.is_set():
                worker.samples[rec["addr"]] = (time.monotonic(), rec)

    def event(kind, detail):
        with state.reader_lock:
            if state.readers.get("rs485") is worker:
                state.on_event(kind, detail)
            elif kind == "rs485_open":
                worker.samples.clear()

    worker = RS485Reader(config, record, event, threading.Event())
    worker.managed = True
    worker.samples = {}
    return worker


def device(port):
    """Accept only udev links resolving to USB serial character devices."""
    require(re.fullmatch(r"/dev/serial/by-(?:id/usb-|path/)[a-zA-Z0-9_+@:.\-]+", port),
            "Select an adapter from Autofind.")
    target = Path(port).resolve(strict=True)
    info = target.stat()
    require(re.fullmatch(r"/dev/tty(?:USB|ACM)[0-9]+", str(target)) and stat.S_ISCHR(info.st_mode),
            "Select a USB serial adapter.")
    return info.st_dev, info.st_rdev


def ready(state):
    # Caller holds state.lock. Removal must still work if the current RS485 reader is broken.
    require(not state.shutdown.armed_nut and not state.shutdown.armed_ac
            and state.grid_present is True and state.grid() is True
            and state.fresh(state.tick_m, TICK_STALE_S) and state.fresh(state.ble_m, BLE_STALE_S)
            and state.shutdown.phase()["phase"] == "normal",
            "Wait for fresh Bluetooth readings and normal grid power with both controls disarmed.")


class Manager:
    def __init__(self, path, names, stop):
        self.path, self.names, self.stop = Path(path), names, stop
        self.cfg = names.cfg

    def check(self, u):
        require(not self.stop.is_set() and unit_identity.eligible(self.cfg)
                and json.loads(self.path.read_text(encoding="utf8")) == self.cfg,
                "Monitoring settings changed. Refresh and try again.")
        with u.state.lock:
            ready(u.state)

    def retire(self, u, request):
        with nutd.admission:
            self.check(u)
            current = unit_identity.read(self.cfg, self.names.path)
            key = request["nut_id"]
            require(request.get("acknowledge") is True and not self.names.failed
                    and request["revision"] == self.names.revision == unit_identity.revision(current),
                    "Refresh the NUT IDs and confirm the removal again.")
            try:
                edited = unit_identity.retire(self.cfg, current, u.id, key)
            except ValueError:
                raise Refused("Only a previous NUT ID for this unit can be removed.") from None
            srv = u.state.nut
            require(srv and srv.serving(), "Wait for the NUT server to be ready.")
            require(not srv.logins(key), "A client is using this ID. Move it to the current ID first.")
            save(self.names.path, edited)
            self.names.refresh()
            require(not self.names.failed and self.names.revision == unit_identity.revision(edited),
                    "The monitor could not confirm the change. Refresh before trying again.")
            return {"ok": True}

    def available(self, port):
        target = device(port)
        for unit in self.names.units:
            existing = unit.cfg["rs485"]["port"]
            if not existing:
                continue
            # With cloned serial numbers udev may have redirected the symlink
            # while the first reader still holds the original descriptor.
            worker = unit.state.readers.get("rs485")
            try:
                linked = device(existing)
            except FileNotFoundError:
                linked = None
            require(existing != port and linked != target and (not worker or worker.opened_device != target),
                    "Adapter already assigned. Apply Bluetooth only on that unit first.")
        return target

    def update(self, request):
        if request == {"action": "ping"}:
            return {"ok": True}
        u = next((unit for unit in self.names.units if unit.id == request["id"]), None)
        require(u is not None, "Select a configured unit.")
        action = request["action"]
        if action == "retire":
            return self.retire(u, request)
        self.check(u)
        previous, port = request["previous"], request["port"]
        require(previous == u.cfg["rs485"]["port"] and isinstance(port, str),
                "The adapter assignment changed. Refresh and try again.")
        require((action == "test" and port) or
                (action == "apply" and request.get("acknowledge") is True and port != previous),
                "Choose and confirm a new connection.")
        st = u.state
        if port == previous:  # Never open an active port twice.
            with st.reader_lock:
                count = sum(st.pack_fresh(p) for p in st.packs.values())
                require(count, "No fresh pack readings. Check the adapter and wiring.")
                return dict(ok=True, packs=count)
        config = dict(u.cfg["rs485"], enabled=bool(port), port=port)
        validate_hardware(dict(u.cfg, rs485=config))
        candidate = None
        if port:
            target = self.available(port)
            candidate = reader(st, config)
            candidate.start()
        try:
            if candidate:
                self.stop.wait(6)
                require(self.available(port) == target, "The USB adapter changed. Run Autofind again.")
            self.check(u)
            with st.reader_lock:
                frames = []
                if candidate:
                    frames = [r for t, r in candidate.samples.values() if time.monotonic() - t <= 5]
                    require(candidate.is_alive() and candidate.stats["opened"] and frames
                            and candidate.opened_device == target,
                            "No valid Pecron pack readings. Check the adapter, unit and wiring.")
                old = self.commit(u, config, candidate, frames) if action == "apply" else None
            if old:
                old.join(timeout=2)
            return dict(ok=True, packs=len(frames))
        finally:
            if candidate and st.readers.get("rs485") is not candidate:
                candidate.stop.set()
                candidate.join(timeout=1)

    def commit(self, u, config, candidate, frames):
        st = u.state
        old = st.readers.get("rs485")
        counter = None
        config.pop("generation", None)
        if candidate:
            # Commit the generation with the port. A crash before the next charge
            # save must never revive another adapter's previous full-charge anchor.
            config["generation"] = secrets.token_hex(12)
            counter = ChargeCounter(dict(u.cfg, rs485=config), u.cfg["data_dir"])
        updated = [dict(row, rs485=config) if row["id"] == u.id else row for row in self.cfg["units"]]
        with st.lock:
            ready(st)
            require(not self.stop.is_set(), "Monitoring is stopping.")
            save(self.path, dict(self.cfg, units=updated))
            self.cfg["units"] = updated
            u.cfg["rs485"] = config
            if old:
                old.stop.set()
                u.readers.remove(old)
                del st.readers["rs485"]
            st.rs_enabled = bool(candidate)
            st.packs = {}
            st.cell_sums.clear()
            if old:
                for sample in st.samples:
                    for key in list(sample):
                        if "." in key or key in ("cell_min", "cell_max", "spread_mv", "est_pct", "batt_v"):
                            del sample[key]
            st.rs485_t = st.rs485_m = None
            st.flags["rs485_silent"] = False
            st.charge = counter if candidate else None
            if candidate:
                u.readers.append(candidate)
                st.readers["rs485"] = candidate
                candidate.samples.clear()
        for frame in frames:
            st.on_record("rs485", frame)
        if counter:
            try:
                counter.save()
            except OSError as exc:
                st._log_fail("charge save", exc)
        st.on_event("rs485_changed", {"enabled": bool(candidate)})
        return old


def start(path, names, stop):
    """A single worker serializes changes. The web process has no serial device access."""
    manager = Manager(path, names, stop)
    address = Path(path).with_name("admin.sock")

    def run():
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
            if address.is_socket():
                address.unlink()
            server.bind(str(address))
            address.chmod(0o600)
            server.listen(1)
            server.settimeout(1)
            while not stop.is_set():
                try:
                    client, _ = server.accept()
                except socket.timeout:
                    continue
                with client:
                    client.settimeout(2)
                    try:
                        with client.makefile("rb") as f:
                            line = f.readline(2049)
                        require(len(line) <= 2048 and line.endswith(b"\n"), "Invalid request.")
                        result = manager.update(json.loads(line))
                    except Refused as e:
                        result = {"error": str(e)}
                    except Exception:
                        result = {"error": "Unable to verify the change. Refresh and check the connection."}
                    try:
                        client.sendall(json.dumps(result).encode() + b"\n")
                    except OSError:
                        pass

    threading.Thread(target=run, name="local-admin", daemon=True).start()
