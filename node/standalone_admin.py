"""Small local-only bridge for the sandboxed web service. Never exposed on HTTP/NUT."""
from contextlib import ExitStack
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
import acjob
import protection
import unit_identity
from charge import ChargeCounter, Rundown, pack_keys
import practice
import ble_switches
from readers import RS485Reader
from state import BLE_STALE_S, TICK_STALE_S, validate_hardware


class Refused(Exception):
    """Only fixed, public messages are returned to the dashboard."""


class PlanChanged(Refused):
    """The reviewed settings are stale. Temporary refusals can keep the draft."""


def require(ok, message):
    if not ok:
        raise Refused(message)


def save(path, obj):
    # mkstemp creates a private file next to the target. No cleanup step may
    # fail between committing the file and updating the live listener.
    fd, staged = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf8") as f:
            json.dump(obj, f, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(staged, path)
    except Exception:
        Path(staged).unlink(missing_ok=True)
        raise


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

    def ratings(self, u, request):
        require(not (u.cfg.get("calibrated") or u.cfg.get("measured")), "Keep the measured pack capacities for this unit.")
        st = u.state
        try:
            settings = unit_identity.pack_settings(request["pack_ah"])
        except ValueError as exc:
            raise Refused(str(exc)) from None
        saved = unit_identity.saved_ratings(u.cfg)
        revision = unit_identity.rating_revision(u.id, u.cfg["rs485"], saved)
        require(request.get("acknowledge") is True and request.get("revision") == revision
                and u.cfg.get("monitor_only") is True, "Refresh and confirm the pack ratings again.")
        with nutd.admission, st.reader_lock, st.lock:
            ready(st)
            require(not self.stop.is_set() and st.rs_enabled and st.charge
                    and set(st.packs) == set(settings["packs"]) == set(st.charge.packs)
                    and all(p["name"] == addr and st.pack_fresh(p) for addr, p in st.packs.items()),
                    "Wait for fresh readings from every pack, then refresh and confirm the ratings.")
            require(not st.unit_clients(), "A NUT client is using this unit. Wait for it to disconnect.")
            for addr, wh in settings.get("reported_wh", {}).items():
                sample = st.bms.get(addr, {})
                require(sample.get("at") == st.packs[addr]["m"]
                        and sample.get("report", {}).get("reported_wh") == wh,
                        "The reported capacity changed or is not stable. Refresh and review the packs.")
            # Keep the physical Ah integrals, their timestamps and full-charge anchors.
            # A different adapter generation still resets those through commit().
            self.commit_capacity(u, None, ratings=settings)
        return {"ok": True}

    def reset_monitor(self, password):
        # All units and all stage IDs share the same NUT listener and credential.
        path = self.path.with_name("nut-users.json")
        cfg = self.cfg["nut"]
        require(cfg.get("enabled") is True and cfg.get("users_file") == str(path)
                and unit_identity.valid_monitor_password(password), "Check the NUT configuration and password.")
        with nutd.admission:
            server = self.names.units[0].state.nut
            for unit in self.names.units:
                self.check(unit)
                require(server and unit.state.nut is server and server.serving(), "Wait for NUT to be ready.")
            require(not server.client_list(), "Disconnect NUT clients from all units before resetting the password.")
            users = json.loads(path.read_text(encoding="utf8"))
            require(set(users) == {"monitor"} and users == server.users, "Check the saved NUT account first.")
            require(users["monitor"] != password, "Choose a different monitor password.")
            updated = {"monitor": password}
            save(path, updated)
            server.users = updated
        return {"ok": True}

    def check_capacity(self, u, updated):
        """Caller holds the settings lock. Check both running and pending practice points."""
        if not self.cfg.get("practice_file"):
            return
        try:
            ceiling = min(practice.usable_wh(item) for item in updated)
            active = u.cfg["thresholds"]
            cells = all(item["rs485"]["enabled"] for item in updated)
            if active.get("network_hold_h") is not None:
                values = practice.dynamic_values(active)
                practice.dynamic_thresholds(active["groups"], ceiling, values,
                                            cells=cells and values["reserve_cell_v"] is not None)
            elif active.get("reserve_wh"):
                practice.validate(active["groups"], ceiling,
                                  dict(active, margin_pct=active["soc_fallback_margin_pct"]))
            pending = json.loads(Path(self.cfg["practice_file"]).read_text(encoding="utf8"))
            if pending.get("configured") is not False:
                practice.saved_points(self.cfg["thresholds"]["groups"], ceiling, pending, cells=cells)
        except (AttributeError, KeyError, TypeError, ValueError):
            raise Refused("Check the capacity against the active and saved shutdown points.") from None

    def commit_capacity(self, u, result, *, ratings=None):
        """Keep both the active and pending shutdown plans feasible across a capacity edit."""
        st = u.state
        updated = [dict(row) for row in self.cfg["units"]]
        row = next(row for row in updated if row["id"] == u.id)
        if ratings is not None:
            row["charge"] = ratings
        elif result is None:
            row.pop("measured")
        else:
            row["measured"] = result
        counter = ChargeCounter(row, u.cfg["data_dir"])
        with practice.editing(self.path.parent):
            try:
                practice.check_load_plan(row)
            except (KeyError, TypeError, ValueError):
                raise Refused("Check the capacity against the active and saved shutdown points.") from None
            if ratings is None or ratings.get("reported_wh"):
                self.check_capacity(u, updated)
            save(self.path, dict(self.cfg, units=updated))
            self.cfg["units"] = updated
            if ratings is not None:
                u.cfg["charge"] = ratings
            elif result is None:
                u.cfg.pop("measured")
            else:
                u.cfg["measured"] = result
            st.charge.cap, st.charge.expected = counter.cap, counter.expected
            for sample in st.samples:
                for key in list(sample):
                    if key == "est_pct" or key.endswith(".est"):
                        del sample[key]

    def calibration(self, u, request):
        action = request["operation"]
        st = u.state
        with nutd.admission, st.reader_lock, st.lock:
            test = st.rundown
            if test:
                test.check(time.monotonic())
            if action == "status":
                return {"ok": True, "test": test.view() if test else {"state": "idle"}}
            if action in ("cancel", "save"):
                require(test and test.token == request.get("token"), "Refresh this unit's test first.")
            if action == "cancel":
                st.rundown = None
                return {"ok": True, "test": {"state": "idle"}}
            ready(st)
            require(request.get("acknowledge") is True and not self.stop.is_set()
                    and not st.unit_clients() and st.rs_enabled and st.charge
                    and ble_switches.confirmed(st.ble) is True,
                    "Check AC, monitoring and the bench confirmation. Disconnect NUT clients first.")
            if action == "clear":
                require(u.cfg.get("measured") and request.get("revision") ==
                        unit_identity.revision([u.id, u.cfg["measured"]])
                        and (not test or test.state in ("reserve", "failed", "saved")),
                        "Refresh the measurements and finish or discard any test first.")
                self.commit_capacity(u, None)
                st.rundown = None
                return {"ok": True, "test": {"state": "idle"}}
            require(st.safety()["ok"], "Wait for healthy monitoring.")
            addresses = set(st.packs)
            named = pack_keys(u.cfg, st.packs)
            require("FF" in addresses and len(named) == len(addresses) and set(named) == set(st.charge.known())
                    and addresses <= {"FF", "00", "01", "02", "03", "04", "05"}
                    and (not st.charge.expected or set(named) == set(st.charge.expected))
                    and all(p["name"] == key and st.pack_fresh(p) for key, p in named.items()),
                    "Wait for fresh readings from every pack.")
            if action == "start":
                require((not test or test.state in ("reserve", "failed", "saved")) and request.get("mode") in ("full", "reserve"),
                        "Finish or discard the current test before starting another.")
                st.rundown = Rundown(request["mode"], sorted(addresses), time.monotonic())
                return {"ok": True, "test": st.rundown.view()}
            require(action == "save" and test.state == "complete" and test.mode == "full"
                    and addresses == set(test.totals), "Only a completed full rundown can be saved.")
            try:
                result = practice.measured({"packs": test.view()["packs"]})
            except ValueError:
                raise Refused("The measured pack energies are invalid.") from None
            self.commit_capacity(u, result)
            test.state = "saved"
            return {"ok": True, "test": test.view()}

    def change_points(self, request):
        """Serialize edits with the safety tick, commissioning and capacity changes."""
        uid, values = request["id"], request["values"]
        targets = [u for u in self.names.units if uid in ("*", u.id)]
        path = self.path.with_name("practice.json")
        require(targets and request.get("ack") is True, "Review the shutdown points before saving.")
        with ExitStack() as locks:
            for u in targets:
                locks.enter_context(u.state.reader_lock)
            locks.enter_context(targets[0].state.protection.jobs.lock)
            for u in targets:
                locks.enter_context(u.state.lock)
            locks.enter_context(practice.editing(path.parent))
            if self.stop.is_set() or json.loads(self.path.read_text(encoding="utf8")) != self.cfg:
                raise PlanChanged("Monitoring settings changed. Refresh and try again.")
            require(0 < request["expires"] - time.time() <= 16, "The request expired. Review the points again.")
            for u in targets:
                st = u.state
                ready(st)
                sd, prot = st.shutdown, st.protection
                require(not prot.path.exists() and not sd.hold and not prot.jobs.running()
                        and not any(sd.s.get(k) for k in ("cut", "cut_due", "restore", "told"))
                        and ble_switches.confirmed(st.ble) is True and not ble_switches.conflict(st.ble),
                        "Wait for AC on, disarmed protection and no pending actions.")
                test = getattr(st, "rundown", None)
                require(not test or test.state in ("reserve", "failed", "saved"), "Finish calibration first.")
            groups = self.cfg["thresholds"]["groups"]
            try:
                if request["action"] == "fixed_points":
                    rows = practice.editors(self.cfg, path)
                    if (uid != "*" or not rows or rows[0]["id"] != "*" or rows[0]["mode"] != "dynamic"
                            or rows[0]["revision"] != request["revision"]):
                        raise PlanChanged("The plan changed. Refresh first.")
                    saved = practice.validate(groups, rows[0]["capacity_wh"], values)
                else:
                    t, editor = practice.prepare_dynamic(self.cfg, path, uid, request["revision"], values)
                    if editor["has_cells"]:
                        for u in targets:
                            st = u.state
                            expected = (u.cfg.get("measured") or u.cfg.get("charge") or {}).get("packs")
                            require(st.rs_enabled and st.cell_min() is not None
                                    and (not expected or set(expected) == set(st.packs))
                                    and all(p.get("cells") and st.pack_fresh(p) for p in st.packs.values()),
                                    "Wait for fresh RS485 cell readings.")
                    if uid == "*":
                        saved = practice.shared_dynamic(groups, editor["capacity_wh"], values, cells=editor["has_cells"])
                    else:
                        updated = [dict(row, thresholds=t) if row["id"] == uid else row for row in self.cfg["units"]]
            except practice.Changed as exc:
                raise PlanChanged(str(exc)) from None
            except ValueError as exc:
                raise Refused(str(exc)) from None
            # Forget the previous sign-off even when reverting to an older plan.
            for u in targets:
                u.state.protection.test.unlink(missing_ok=True)
            if uid == "*":
                save(path, saved)  # Each monitor adopts the shared file on its next safe tick.
            else:
                save(self.path, dict(self.cfg, units=updated))
                self.cfg["units"] = updated
                targets[0].cfg["thresholds"] = t
            return {"ok": True}

    def update(self, request):
        if request.get("action") in ("dynamic_points", "fixed_points"):
            return self.change_points(request)
        if request == {"action": "ping"}:
            return {"ok": True}
        if request.get("action") == "reset_monitor":
            return self.reset_monitor(request["password"])
        u = next((unit for unit in self.names.units if unit.id == request["id"]), None)
        require(u is not None, "Select a configured unit.")
        action = request["action"]
        if action in ("arm", "disarm", "practice", "off", "on", "cycle", "force_cycle", "cycle_now"):
            require(not self.stop.is_set() and getattr(u.state, "protection", None), "Control unavailable.")
            try:
                return u.state.protection.command(request)
            except (protection.Invalid, acjob.Refused) as exc:
                raise Refused(str(exc)) from None
        if action == "calibration":
            if request["operation"] not in ("cancel", "status"):
                self.check(u)
            return self.calibration(u, request)
        if action == "retire":
            return self.retire(u, request)
        self.check(u)
        test = getattr(u.state, "rundown", None)
        if test:
            with u.state.lock:
                test.check(time.monotonic())
        require(not test or test.state in ("reserve", "failed", "saved"), "Finish or discard the calibration first.")
        if action == "ratings":
            return self.ratings(u, request)
        previous, port = request["previous"], request["port"]
        require(port or not (u.cfg.get("calibrated") or u.cfg.get("measured")), "A calibrated unit needs its RS485 adapter.")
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
            with practice.editing(self.path.parent):
                if not candidate or (u.cfg.get("charge") or {}).get("reported_wh"):
                    self.check_capacity(u, updated)
                save(self.path, dict(self.cfg, units=updated))
            self.cfg["units"] = updated
            u.cfg["rs485"] = config
            if old:
                old.stop.set()
                u.readers.remove(old)
                del st.readers["rs485"]
            st.rs_enabled = bool(candidate)
            st.packs = {}
            st.bms.clear()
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
                        result = {"error": str(e), "refused": True}
                        if isinstance(e, PlanChanged):
                            result["changed"] = True
                    except Exception:
                        result = {"unconfirmed": True}
                    try:
                        client.sendall(json.dumps(result).encode() + b"\n")
                    except OSError:
                        pass

    threading.Thread(target=run, name="local-admin", daemon=True).start()
