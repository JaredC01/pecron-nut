"""Commission per physical unit. The installer and backup format never carry authority."""
import json
from pathlib import Path
import time

import acjob
import ble_switches
import powerstate
import practice
import unit_identity


class Invalid(Exception):
    pass


def require(ok, reason):
    if not ok:
        raise Invalid(reason)


sized = practice.sized


def idle_for(state, action):
    cut, restore = state.get("cut"), state.get("restore")
    if action == "on":
        # A completed cut or an exhausted recovery must still allow a manual retry.
        return (not cut or cut.get("done")) and (not restore or restore.get("failed")) and (
            not state.get("cut_due") or bool(cut and cut.get("done")))
    return not any((cut, restore, state.get("cut_due"), state.get("told")))


class Protection:
    def __init__(self, unit, folder, jobs):
        self.u, self.st, self.jobs = unit, unit.state, jobs
        self.folder = Path(folder)
        self.path = self.folder / (unit.id + ".protected")
        self.replacement = self.folder / (unit.id + ".recommission")
        self.test = self.folder / (unit.id + ".checked")
        self.sd = self.st.shutdown
        self.cfg = unit.cfg
        self.map_path = Path(self.cfg["ble"]["config"])
        self.invalid = False
        self.accepted = None
        try:
            record = json.loads(self.path.read_text(encoding="utf8"))
            if record == {"armed": True, "revision": self.revision()} and self.map_id():
                self.sd.commissioned = True
                self.accepted = record["revision"]
            else:
                self.invalid = True
        except FileNotFoundError:
            pass
        except (ValueError, OSError, TypeError):
            self.invalid = True
        self.st.protection = self
        self.st.acjobs = jobs
        if self.st.readers.get("ble"):
            self.st.readers["ble"].ac_authority = self.authority

    def map_id(self):
        try:
            ids = ble_switches.read(self.map_path)
            proof = json.loads(self.map_path.with_suffix(".ac-map").read_text(encoding="utf8"))
            if ids and proof == ble_switches.revision(ids):
                return ids
        except (OSError, ValueError, TypeError):
            pass

    def revision(self):
        return unit_identity.revision([self.u.id, self.map_id(),
            {k:self.cfg.get(k) for k in ("thresholds", "rs485", "charge", "measured", "ble", "ac_control")},
            self.cfg["unit"].get("short_code")])

    def authority(self, stats):
        ids = self.map_id()
        if not ids or stats.get("switch_error") or stats.get("switch_map") != ble_switches.revision(ids):
            return None
        if self.accepted and self.accepted != self.revision():
            return None
        return {ble_switches.AC: dict(type="BOOL", access="W", id=ids[ble_switches.AC])}

    def view(self, status):
        rev = self.revision()
        sd, st = self.sd, self.st
        armed = sd.armed_ac and sd.armed_nut
        plan = status.get("plan") or {}
        ble = status["links"]["ble"]
        writable = bool(self.authority(ble))
        clients = status["links"]["nut"].get("clients", {})
        prefix = self.cfg["unit"].get("short_code") or self.u.id
        stages = sd.groups()
        charge = status["battery"].get("charge") or {}
        ready = (not st.rs_enabled or bool(status["links"]["rs485"]["ok"] and charge.get("packs")
                                           and not charge.get("waiting")))
        try:
            checked = self.test.read_text(encoding="utf8") == json.dumps(rev)
        except OSError:
            checked = False
        checks = []
        def add(label, value):
            checks.append(dict(label=label, ok=bool(value)))
        add("Fresh battery, grid and safety readings", status["safety"]["ok"])
        add("Verified writable AC field (refresh the Bluetooth map)", writable)
        add("All installed packs have a full-charge reference", ready)
        settings = self.cfg.get("charge") or {}
        if st.rs_enabled and settings.get("reported_wh") and not self.cfg.get("measured"):
            live = {p["addr"]: (p.get("bms") or {}).get("reported_wh") for p in status["packs"]}
            add("Saved BMS capacities match the installed packs",
                set(live) == set(settings["packs"]) and
                all(live.get(addr) == wh for addr, wh in settings["reported_wh"].items()))
        add("Shutdown points allow enough time before reserve", sized(st.plan()))
        if plan.get("cut_cell_v") is not None and self.cfg.get("monitor_only") is True:
            add("Lowest-cell reserve meets the operating minimum", practice.operating_cells(self.cfg.get("thresholds", {})))
        if self.cfg.get("practice_file"):
            try:
                active = Path(self.cfg["data_dir"]) / "practice-active.json"
                current = json.loads(active.read_text()) == json.loads(Path(self.cfg["practice_file"]).read_text())
            except (ValueError, OSError):
                current = False
            add("Latest shutdown points in use", current)
        add("Remaining energy available", plan.get("left_wh") is not None)
        add("NUT running with a client on each current group", status["safety"]["nut_ok"] and stages
            and all(clients.get(prefix+"-"+g) for g in stages))
        add("Backup key configured", (self.folder/"recipient.json").is_file())
        add("Practice review completed for these settings", checked)
        add("Saved commissioning record matches", not self.invalid and (not armed or self.accepted == rev))
        manual = writable and not self.invalid and status["safety"]["ok"] and status["switches"]["ac"] is not None
        if not armed:
            add("Stable utility and AC on", status["grid"]["present"] is True and status["switches"]["ac"] is True
                and sd.grid_since_m is not None and time.monotonic()-sd.grid_since_m >= 60)
        valid = all(c["ok"] for c in checks)
        state = ("active" if valid else "degraded") if armed else (
            "ready" if valid else "recommission" if self.invalid or self.replacement.exists() else
            "practice" if plan else "monitoring")
        return dict(state=state, revision=rev, checks=checks, manual=manual, armed=armed, has_plan=bool(plan))

    def change(self, request):
        action = request["action"]
        require(request.get("role") == "admin" and request.get("confirmed") is True, "Admin confirmation required.")
        sd = self.sd
        status = self.st.status()
        report = status["protection"]
        rev = report["revision"]
        require(request.get("revision") == rev, "Protection settings changed. Refresh first.")
        require(self.st.grid_live() is True and status["switches"]["ac"] is True and not sd.hold
                and sd.phase()["phase"] == "normal" and not sd.s.get("cut_due") and not sd.s.get("restore")
                and not sd.s.get("cut") and not sd.s.get("told") and not self.jobs.running(),
                "Wait for normal grid and AC with no active actions.")
        if action == "disarm":
            powerstate.store(str(self.path), {"armed": False})
            sd.commissioned = self.invalid = False
            self.accepted = None
            self.path.unlink()
            self.test.unlink(missing_ok=True)
        elif action == "practice":
            require(not sd.armed_ac and practice.operating_cells(self.cfg.get("thresholds", {})) and sized(status["plan"]), "Review shutdown points before confirming practice.")
            powerstate.store(str(self.test), rev)
        elif action == "arm":
            require(report["state"] == "ready", "Complete all commissioning checks first.")
            require(sd.save(), "Unable to persist shutdown state.")
            powerstate.store(str(self.path), dict(armed=True, revision=rev))
            self.accepted = rev
            sd.commissioned = True
            self.replacement.unlink(missing_ok=True)
        else:
            raise Invalid("Unsupported protection action.")
        self.st.on_event("protection_changed", dict(action=action, by=request["by"]))
        return {"ok": True}

    def command(self, request):
        action = request["action"]
        with self.st.reader_lock, self.jobs.lock:
            require(0 < request["expires"] - time.time() <= 16, "Command expired.")
            require(request["id"] == self.u.id, "Select the intended unit.")
            test = getattr(self.st, "rundown", None)
            require(not test or test.state in ("failed", "saved", "reserve"), "Finish calibration first.")
            if action in ("arm", "disarm", "practice"):
                with practice.editing(self.folder):
                    return self.change(request)
            require(request["role"] in ("operator", "admin"), "Operator required.")
            if action == "force_cycle":
                require(request["role"] == "admin", "Administrator required.")
                result = self.jobs.force_cycle(request["by"], request["job"], [self.u.id])
            elif action == "cycle_now":
                require(self.jobs.view(self.u.id), "Check the current job.")
                result = self.jobs.cycle_now(request["by"], request["job"])
            else:
                status = self.st.status()
                require(status["protection"]["manual"] and self.st.grid_live() is True
                        and not self.sd.hold and not self.jobs.running() and idle_for(self.sd.s, action),
                        "Wait for utility, a verified AC reading and no automatic actions.")
                require(action in ("on", "off", "cycle"), "Unsupported AC command.")
                mode = request.get("mode", "graceful")
                if action == "on":
                    require(self.sd.grid_since_m is not None and time.monotonic()-self.sd.grid_since_m >= 60,
                            "Wait for one minute of stable utility.")
                if action != "on":
                    require(mode == "graceful" or request["role"] == "admin", "Hard cycle requires an administrator.")
                    if mode == "graceful":
                        require(sized(status.get("plan")), "Configure shutdown times before a graceful action.")
                        require(any(c["ok"] and c["label"].startswith("NUT running") for c in status["protection"]["checks"]),
                                "Connect a client to every group before graceful shutdown.")
                result = self.jobs.start(action, [self.u.id], request["by"], request.get("off_s", 15), mode)
            return dict(ok=True, job=result)
