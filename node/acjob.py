"""Manual AC power cycle and Turn on, sent by the dashboard (decided by the user, 2026-12-16).

Only two actions exist: a CYCLE (AC off, wait off_s, AC back on by itself) and TURN ON (only while AC is off).
Explicit Off holds AC off until manually restored. DC is never written. Works whether or not shutdown / AC control are armed (arming
only gates the automatic sequence). A cycle is refused at or below the reserve; it is allowed on battery.

Steps of a cycle (one unit, or every unit of a pair on this Pi together):
  connect   every unit's Bluetooth session must be up with a fresh read; if any isn't within CONNECT_S,
            nothing is cut (result connect_failed)
  grace     graceful only: every NUT stage of every unit is told to shut down (FSD, even when unarmed),
            then the longest shutdown time + 60 s, or until "Cycle now"
  off       AC off on every unit, back to back, each read back (TRIES writes, TRY_S apart)
  wait      off_s from the last confirmed off
  on        AC on on every unit that went off, read back, TRIES writes; a unit still off = on_failed
Turn on = connect, then the on step.

Requests are signed: HMAC-SHA256 with the Pi's control key (data_dir/control.key, made on first start,
root-only; the user reads it once with sudo cat and enters it on the dashboard) over
"<METHOD>\n<path>\n<unix time>\n<sha256 of the body>". Off by more than SKEW_S, or a signature seen before,
is refused. The key never crosses the network.

The job is saved to data_dir/ac_job.json at every step. After a node restart (Audit 2026-12-21):
  connect / grace   carries on where it was
  off               reconcile: waits for fresh readings; units that read off get a full off_s from now, then
                    on; if none went off, the job ends "interrupted" (nothing was cut)
  wait              keeps the confirmed OFF deadline when the clock is trustworthy, else waits off_s
  on                the on step
Also (Audit 2026-12-21): waits run on the monotonic clock; on battery the reserve is checked again before
the off step and before the on step (never cut or switch back on at the reserve); the queued Bluetooth write
is dropped when a job ends; any good end resets the shutdown sequence (Turn on too); Cycle now names the job
it was shown for; the replay list survives a restart (data_dir/control-seen.json).
Round 3 (Astra Pass 2, 2026-12-21):
- a node restart always resets grace. NUT breaks pause it during an outage and reset it on utility;
- after a cycle each unit gets its own recovery check. Missing battery evidence waits up to 120 s;
- "on battery" for the reserve checks means "not known to be on grid": stale Bluetooth or an unknown grid is
  treated as on battery, and an unknown charge on battery blocks the off step like the reserve does;
- every AC write carries a check the Bluetooth thread runs right before sending (after a fresh read): the job
  is still in that step and, for an off-write, the reserve still isn't reached;
- a pair where only one unit reached the reserve during the wait: the other unit is switched back on;
- restarted during the off step with a unit's AC still unknown after CONNECT_S: that unit is handed to the
  automatic restore (treated as off by an outage) and any graceful tells stay, so the AC cycle still happens;
- any unit that went off (or may have) and wasn't read back on at the end is handed to the automatic restore;
- Cycle now must name the job (no job id = refused).
"""

import hashlib
import hmac
import json
import powerstate
import os
import secrets
import threading
import time
from datetime import datetime
from time import monotonic

import ble_switches
import units as unitcfg

SKEW_S = 60
CONNECT_S = 60
RECOVERY_S = 120
TRY_S = 40
TRIES = 3
FRESH_S = 20
POLL_S = 0.5
MARGIN_S = 60
OFF_MIN, OFF_MAX = 15, 300


def synchronized():
    # A marker from systemd-timesyncd, when available. Without it, require
    # elapsed realtime and monotonic time to agree across the process restart.
    return os.path.isfile("/run/systemd/timesync/synchronized")


def iso(t):
    return datetime.fromtimestamp(t).isoformat(timespec="seconds") if t else None


# ---- signing
def load_key(data_dir):
    path = os.path.join(data_dir, "control.key")
    if not os.path.exists(path):
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_hex(32) + "\n")
    with open(path) as f:
        return f.read().strip().encode()


def sign(key, method, path, ts, body):
    msg = f"{method.upper()}\n{path}\n{int(ts)}\n{hashlib.sha256(body or b'').hexdigest()}".encode()
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


class Verifier:
    def __init__(self, key, data_dir=None):
        self.key, self.seen, self.lock = key, {}, threading.Lock()
        self.path = os.path.join(data_dir, "control-seen.json") if data_dir else None
        if self.path:
            try:
                with open(self.path) as f:
                    d = json.load(f)
                now = time.time()
                self.seen = {str(k): float(v) for k, v in d.items() if now - float(v) <= 2 * SKEW_S}
            except (OSError, ValueError, TypeError, AttributeError):
                self.seen = {}

    def _save(self):
        if not self.path:
            return
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w") as f:
                json.dump(self.seen, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except OSError:
            pass

    def check(self, method, path, ts, sig, body, now=None):
        """None when the request is genuine, else why not."""
        now = now or time.time()
        try:
            ts = int(ts)
        except (TypeError, ValueError):
            return "missing or bad time"
        if abs(now - ts) > SKEW_S:
            return "time off by more than 60 s (check the clocks)"
        if not sig or not hmac.compare_digest(sign(self.key, method, path, ts, body), str(sig)):
            return "bad signature"
        with self.lock:
            for s, t in list(self.seen.items()):
                if now - t > 2 * SKEW_S:
                    del self.seen[s]
            if sig in self.seen:
                return "replayed request"
            self.seen[sig] = now
            self._save()
        return None


class Refused(Exception):
    pass


# ---- jobs
class Jobs:
    def __init__(self, units, data_dir, nut_ok=None):
        self.nut_ok = nut_ok or (lambda: False)
        self.units = {u.id.upper(): u for u in units}
        self.order = [u.id for u in units]
        self.path = os.path.join(data_dir, "ac_job.json")
        self.lock = threading.RLock()
        self.job = None
        self.now_evt = threading.Event()
        self.thread = None
        self.released = set()
        self.boot_m = monotonic()
        self.wait_end_m = None
        self.override_id = None
        self.epoch = None

        def lost(detail):
            for u in units:
                u.state.on_event("ac_job_lost", detail)

        self.job = powerstate.load(self.path, self._invalid, lost)

    def _invalid(self, j):
        required = {"id", "action", "mode", "off_s", "units", "by", "started", "phase",
                    "until", "until_t", "ended", "result", "detail", "per"}
        if not isinstance(j, dict) or not required <= j.keys():
            return "missing job fields"
        if any(not isinstance(j[k], str) or not j[k] for k in ("id", "by", "started")):
            return "identity"
        us = j["units"]
        if (not isinstance(us, list) or not us or any(x not in self.order for x in us)
                or len(us) != len(set(us))):
            return "units"
        if len(us) > 1 and sorted(us[1:]) != sorted(unitcfg.paired([u.cfg for u in self.units.values()], us[0])):
            return "pair"
        if not isinstance(j["per"], dict) or set(j["per"]) != set(us):
            return "per"
        for k in ("went_off", "maybe_off", "held_off", "telemetry_timeout", "recovery_wait"):
            ids = j.get(k, [])
            if not isinstance(ids, list) or any(x not in us for x in ids) or len(set(ids)) != len(ids):
                return k

        def date(v):
            if not isinstance(v, str):
                return False
            try:
                return powerstate.timestamp(datetime.fromisoformat(v).timestamp())
            except (ValueError, OSError, OverflowError):
                return False

        for k in ("started", "until", "ended", "told", "resumed", "nut_paused"):
            if j.get(k) is not None and not date(j[k]):
                return k
        for info in j["per"].values():
            if not isinstance(info, dict):
                return "per record"
            for k, v in info.items():
                if k in ("on_at", "off_at") and date(v):
                    continue
                if k in ("tries_on", "tries_off") and type(v) is int and 1 <= v <= TRIES:
                    continue
                if k == "connected_s" and powerstate.number(v) and v >= 0:
                    continue
                return "per field"
        phase = j["phase"]
        if any(j.get(k) is not None and not isinstance(j[k], str) for k in ("detail", "now_by", "forced_by")):
            return "operator detail"
        if j.get("waiting_for") not in (None, "nut", "telemetry"):
            return "wait reason"
        if "grace_paused" in j and type(j["grace_paused"]) is not bool:
            return "grace pause"
        if "off_clock" in j:
            clock = j["off_clock"]
            if (not isinstance(clock, dict) or not powerstate.timestamp(clock.get("wall"))
                    or not powerstate.number(clock.get("mono")) or clock["mono"] < 0
                    or type(clock.get("synced")) is not bool or phase not in ("wait", "on", "done", "failed")):
                return "off clock"
        if j.get("telemetry_timeout") and (j.get("result") != "on_failed" or
                not set(j["telemetry_timeout"]) <= set(j.get("maybe_off", []))):
            return "telemetry timeout"
        if phase in ("done", "failed"):
            if j["result"] not in ("ok", "error", "reserve", "connect_failed", "off_failed", "interrupted",
                                    "on_failed", "left_off"):
                return "result"
            if not j["ended"] or not isinstance(j["result"], str) or (phase == "done") != (j["result"] == "ok"):
                return "terminal"
        elif j["ended"] is not None or j["result"] is not None:
            return "running"
        timed = phase in ("connect", "grace", "wait")
        if timed:
            if not j["until"] or not powerstate.timestamp(j["until_t"]):
                return "deadline"
        elif j["until"] is not None or j["until_t"] is not None:
            return "unexpected deadline"
        if j["action"] == "on":
            if (phase not in ("connect", "on", "done", "failed") or j["mode"] is not None or j["off_s"] is not None
                    or j.get("went_off") or j.get("maybe_off") or j.get("held_off")):
                return "Turn on phase"
        elif j["action"] in ("cycle", "off"):
            if j["action"] == "off" and (phase in ("wait", "on") or len(us) != 1 or j["mode"] != "graceful"):
                return "explicit off"
            if j["mode"] not in ("hard", "graceful") or type(j["off_s"]) is not int or not OFF_MIN <= j["off_s"] <= OFF_MAX:
                return "cycle settings"
            if phase not in ("connect", "grace", "off", "reconcile", "wait", "on", "done", "failed"):
                return "cycle phase"
            if phase == "grace" and j["mode"] != "graceful":
                return "grace mode"
            if phase in ("grace", "off", "reconcile", "wait", "on") and j["mode"] == "graceful" and not j.get("told"):
                return "missing graceful tell"
            if phase in ("wait", "on"):
                went = set(j.get("went_off", []))
                confirmed = {uid for uid, info in j["per"].items() if info.get("on_at")}
                if not went or not confirmed <= went or not (went - confirmed) <= set(j.get("maybe_off", [])):
                    return "went_off"
                if confirmed.intersection(j.get("maybe_off", [])):
                    return "conflicting AC evidence"
            if phase in ("off", "reconcile", "wait", "on") and "maybe_off" not in j:
                return "maybe_off"
        else:
            return "action"
        if phase in ("connect", "grace", "off", "reconcile", "wait", "on") and j.get("held_off"):
            return "unexpected hold"
        if phase in ("connect", "grace") and (j.get("maybe_off") or j.get("went_off") or
                any(set(i) - {"connected_s"} for i in j["per"].values())):
            return "premature write"
        if phase in ("off", "reconcile", "wait") and any("on_at" in i or "tries_on" in i for i in j["per"].values()):
            return "premature confirmation"

    def save(self):
        try:
            powerstate.store(self.path, self.job)
            return True
        except (OSError, ValueError) as e:
            self._event("ac_job_save_failed", {"err": repr(e)})
            return False

    def running(self):
        return bool(self.job and not self.job.get("ended"))

    def view(self, uid=None):
        with self.lock:
            j = self.job
            if not j or (uid and uid.upper() not in [x.upper() for x in j["units"]]):
                return None
            out = json.loads(json.dumps(j))
            for k in ("started", "until", "ended", "told"):   # unix times too: the dashboard may run in another zone
                if out.get(k + "_t") is None:
                    out[k + "_t"] = datetime.fromisoformat(out[k]).timestamp() if out.get(k) else None
            return out

    def resume(self):
        """At node start: carry on a job that was running."""
        with self.lock:
            if not self.running():
                return
            j = self.job
            j["resumed"] = iso(time.time())
            for uid in j["units"]:
                j["per"].setdefault(self.units[uid.upper()].id, {})
            if j["phase"] == "off" and not j.get("maybe_off"):
                return self._end("interrupted", "restart before any OFF intent was recorded")
            if j["phase"] == "off":
                j["phase"] = "reconcile"   # did the off write go out before the restart? read the AC to see
            elif j["phase"] == "wait":
                self._off_wait(j["went_off"], resume=True)
            elif j["phase"] == "grace":
                # clients may not have seen FSD while the node was down: the full shutdown time again from now
                # (Astra round 3 B2), however long the restart took
                end = time.time() + self._grace_s([self.units[x.upper()] for x in j["units"]])
                j.update(until=iso(end), until_t=end, nut_paused=None)
            self.save()
            self._go()

    def _off_wait(self, went, resume=False):
        j = self.job
        now, m = time.time(), monotonic()
        clock = j.get("off_clock") if resume else None
        remaining = j["off_s"]
        if clock:
            elapsed = now - clock["wall"]
            delta = m - clock["mono"]
            consistent = abs(j["until_t"] - clock["wall"] - remaining) < 0.01
            # A sync marker can survive a wall-clock step. Only use it when
            # monotonic time has gone backwards, proving a reboot. Otherwise
            # require agreement and never shorten the wait by clock skew.
            if consistent and elapsed >= 0 and delta >= 0 and abs(elapsed - delta) < 1:
                remaining = max(0, remaining - min(delta, elapsed))
            elif consistent and elapsed >= 0 and delta < 0 and clock["synced"] and synchronized():
                remaining = max(0, remaining - elapsed)
            else:
                clock = None
        if not clock:
            clock = dict(wall=now, mono=m, synced=synchronized())
        self.wait_end_m = m + remaining
        end = clock["wall"] + j["off_s"]
        fields = dict(phase="wait", until=iso(end), until_t=end, went_off=went, off_clock=clock)
        if resume:
            # resume() checkpoints under the job lock. Do not let a failed
            # startup checkpoint prevent the node's safety ticker from starting.
            j.update(fields)
        else:
            self._set(**fields)

    # ---- unit access
    def _ble(self, u):
        return u.state.readers.get("ble")

    def _ac(self, u):
        """(AC switch from a fresh read or None, monotonic time of that read)."""
        st = u.state
        with st.lock:
            m = st.ble_m
            fresh = m is not None and m > self.boot_m and 0 <= monotonic() - m < FRESH_S
            return ble_switches.confirmed(st.ble) if fresh else None, m or 0

    def _on_battery(self, u):
        """Not known to be on grid (Astra Pass 2 H7): stale Bluetooth or an unknown grid counts as on battery,
        so the reserve checks never fail open."""
        st = u.state
        return st.grid_live() is not True

    def _established_outage(self, u):
        grid = u.state.grid_live()
        return grid is False or bool(grid is None and u.state.shutdown and u.state.shutdown.s.get("on_battery_since"))

    def _too_low(self, u):
        """Why this unit must not be switched off now (on battery at the reserve, or on battery with the charge
        unknown), else None."""
        if not self._on_battery(u):
            return None
        return self._battery_issue(u)

    def _ready(self, u):
        b = self._ble(u)
        return bool(b and b.stats.get("connected")) and self._ac(u)[0] is not None

    def _event(self, kind, data):
        for uid in self.job["units"]:
            self.units[uid.upper()].state.on_event(kind, data)

    # ---- start
    def start(self, action, unit_ids, by, off_s=15, mode="hard"):
        with self.lock:
            if self.running():
                raise Refused("another power action is still running on this Pi")
            if action == "off" and (mode != "graceful" or len(unit_ids) != 1):
                raise Refused("Turn off requires a single unit and graceful shutdown")
            if action not in ("cycle", "off", "on"):
                raise Refused("unknown action")
            if not unit_ids:
                raise Refused("no unit given")
            us = []
            for uid in unit_ids:
                u = self.units.get(str(uid).upper())
                if not u:
                    raise Refused(f"unknown unit {uid}")
                if not self._ble(u):
                    raise Refused(f"{u.id}: Bluetooth is not set up, so the AC can't be switched")
                if u.state.ac_conflict():
                    raise Refused(f"{u.id}: conflicting AC readings, check the output first")
                us.append(u)
            if len(us) > 1:
                ucfgs = [x.cfg for x in self.units.values()]
                first = us[0].id
                if sorted(x.id for x in us[1:]) != sorted(unitcfg.paired(ucfgs, first)):
                    raise Refused("several units at once only for paired units on this Pi")
            if action in ("cycle", "off"):
                try:
                    off_s = int(off_s)
                except (TypeError, ValueError):
                    raise Refused("off time must be a whole number of seconds")
                if not OFF_MIN <= off_s <= OFF_MAX:
                    raise Refused(f"off time must be {OFF_MIN} to {OFF_MAX} s")
                if mode not in ("hard", "graceful"):
                    raise Refused("mode must be hard or graceful")
                if mode == "graceful" and not any(u.state.shutdown and u.state.shutdown.groups() for u in us):
                    raise Refused("no NUT stages here: only a hard cycle")
                if mode == "graceful" and not self.nut_ok():
                    raise Refused("the NUT server isn't running, so no stage can be told: only a hard cycle")
                for u in us:
                    ac, _ = self._ac(u)
                    if ac is False:
                        raise Refused(f"{u.id}: AC output is already off (use Turn on)")
                    why = self._at_reserve(u)
                    if why:
                        raise Refused(f"{u.id}: {why}: a power cycle isn't allowed at or below the reserve")
                    if self._too_low(u):
                        raise Refused(f"{u.id}: on battery and the charge left isn't known right now: no power cycle")
            else:
                off_s, mode = None, None
                for u in us:
                    ac, _ = self._ac(u)
                    if ac is True:
                        raise Refused(f"{u.id}: AC output is already on")
            now = time.time()
            self.job = {"id": f"{int(now * 1000):x}", "action": action, "mode": mode, "off_s": off_s,
                        "units": [u.id for u in us], "by": str(by or "?")[:64], "started": iso(now),
                        "phase": "connect", "until": iso(now + CONNECT_S), "until_t": now + CONNECT_S, "ended": None, "result": None,
                        "detail": None, "per": {u.id: {} for u in us}}
            self.now_evt.clear()
            self.override_id = None
            self.released.clear()
            self.wait_end_m = None
            if not self.save():
                self.job = None
                raise Refused("cannot save power action")
            self._event("ac_job_start", {"job": self.job["id"], "action": action, "mode": mode, "off_s": off_s,
                                         "units": self.job["units"], "by": self.job["by"]})
            self._go()
            return self.view()

    def cycle_now(self, by, job_id=None):
        with self.lock:
            if not job_id:   # Astra Pass 2 H11: an old page must never skip a newer job's wait
                raise Refused("Cycle now must name the power action (reload the page)")
            if not self.job or str(job_id) != self.job.get("id"):
                raise Refused("that power action has already finished")
            if not self.running() or self.job["phase"] != "grace":
                raise Refused("no graceful wait to skip")
            if self.job.get("waiting_for") or not self.nut_ok():
                raise Refused("the graceful wait is paused")
            self.job["now_by"] = str(by or "?")[:64]
            self.save()
            self.now_evt.set()
            return self.view()

    def _plan_cell(self, u):
        st = u.state
        with st.lock:
            soc = st.ble.get("battery_percentage") if st.fresh(st.ble_m, FRESH_S * 3) else None
            return st.plan(st._charge_status(), st._load_on_battery(), soc), st.cell_min(fresh_only=True)

    def _battery_issue(self, u, allow_unknown=False):
        plan, cell = self._plan_cell(u)
        left = (plan or {}).get("left_wh")
        floor = (plan or {}).get("cut_cell_v")
        if left is not None and left <= plan["cut_wh"]:
            return f"{left} Wh left (reserve {plan['cut_wh']} Wh)"
        if cell is not None and floor and cell / 1000 <= floor:
            return f"lowest cell {cell / 1000:.3f} V (reserve {floor} V)"
        if not allow_unknown and left is None and (cell is None or not floor):
            return "unknown"

    def _at_reserve(self, u):
        return self._battery_issue(u, allow_unknown=True)

    def _force_ready(self, us):
        return all(self._ready(u) and self._ac(u)[0] is True and not self._battery_issue(u) for u in us)

    def force_cycle(self, by, job_id, units):
        """Only a signed dashboard admin request can authorize this one running wait."""
        with self.lock:
            j = self.job
            if (not self.running() or not job_id or job_id != j["id"] or units != j["units"]
                    or j["phase"] != "grace" or j["mode"] != "graceful"
                    or j.get("waiting_for") != "nut" or self.nut_ok() or self.override_id):
                raise Refused("that graceful wait is no longer paused for NUT")
            if not self._force_ready([self.units[x.upper()] for x in units]):
                raise Refused("fresh AC ON and battery readings above reserve are required")
            operator = str(by or "?")[:64]
            self._set(forced_by=operator)
            self._event("ac_job_force", {"job": job_id, "units": units, "by": operator})
            self.override_id = job_id  # deliberately never restored from disk
            return self.view()

    # ---- run
    def _go(self):
        for uid in self.job["units"]:
            if self.job["action"] == "cycle" and self.job["phase"] == "on" and self.job["per"][uid].get("on_at"):
                self.released.add(uid)
                continue
            sd = self.units[uid.upper()].state.shutdown
            if sd:
                with sd.lock:
                    sd.hold = self.job["id"]
                    sd._cancel()
        self.thread = threading.Thread(target=self._run, daemon=True, name="acjob")
        self.thread.start()

    def _set(self, **kw):
        with self.lock:
            self.job.update(kw)
            if not self.save():
                raise OSError("power action checkpoint failed")

    def _grace_s(self, us):
        wait = 0
        for u in us:
            sd = u.state.shutdown
            if sd and sd.groups():
                wait = max([wait] + [(sd.group_cfg(g).get("shutdown_min") or 0) * 60 for g in sd.groups()])
        return wait + MARGIN_S

    def _end(self, result, detail=None):
        with self.lock:
            j = self.job
            j.update(ended=iso(time.time()), result=result, detail=detail, phase="done" if result == "ok" else "failed",
                     until=None, until_t=None)
            for uid in j["units"]:
                if uid in self.released:
                    continue  # its automatic controller may already be handling a new outage
                u = self.units[uid.upper()]
                b = self._ble(u)
                if b:
                    b.cancel_ac()
                sd = u.state.shutdown
                if sd:
                    with sd.lock:
                        if j["per"][uid].get("on_at"):
                            sd.after_cycle(time.time(), "power cycle" if j["action"] == "cycle" else "turn on")
                        elif j["action"] == "off":
                            if uid in j.get("maybe_off", []):
                                sd.keep_off()
                            elif sd.s.pop("intentional_off", None):
                                sd.save()
                        elif uid in j.get("went_off", []):
                            sd.mark_outage_off(time.time())
                        elif uid in j.get("maybe_off", []):
                            sd.expect_off()
                        sd.hold = None
            self.save()
            self._event("ac_job_end", {"job": j["id"], "action": j["action"], "mode": j["mode"], "result": result,
                                       "detail": detail, "units": j["units"], "by": j["by"]})

    def _run(self):
        try:
            self._steps()
        except Exception as e:  # never leave a job hanging
            self._end("error", repr(e))

    def _steps(self):
        j = self.job
        us = [self.units[x.upper()] for x in j["units"]]
        if j["phase"] == "connect":
            t0 = monotonic()
            while True:
                waiting = [u for u in us if not self._ready(u)]
                for u in us:
                    if u not in waiting and "connected_s" not in j["per"][u.id]:
                        j["per"][u.id]["connected_s"] = round(monotonic() - t0, 1)
                if not waiting:
                    break
                if any(getattr(u.state, "protection", None) for u in us):
                    return self._end("connect_failed", "A fresh connection is required. Please try again.")
                if monotonic() - t0 > CONNECT_S:
                    names = ", ".join(u.id for u in waiting)
                    return self._end("connect_failed", f"couldn't reach {names} over Bluetooth within {CONNECT_S} s; nothing was switched")
                time.sleep(POLL_S)
            self._set(per=j["per"])
            if j["action"] == "on":
                self._set(phase="on", until=None, until_t=None)
            elif j["mode"] == "graceful":
                now = time.time()
                end = now + self._grace_s(us)
                self._set(phase="grace", until=iso(end), until_t=end, told=iso(now))
            else:
                self._set(phase="off", until=None, until_t=None, maybe_off=[])
        if j["phase"] == "grace":
            if not self._wait_grace(us):
                return
            self._set(phase="off", until=None, until_t=None, nut_paused=None, waiting_for=None, maybe_off=[])
        if j["phase"] == "off":
            low = [f"{u.id}: {why}" for u in us if (why := self._too_low(u))]
            if low:
                return self._end("reserve", "; ".join(low) + ": automatic protection takes over")
            # Both the job and the automatic owner must survive a crash before dispatch.
            self._set(maybe_off=[u.id for u in us])
            for u in us:
                sd = u.state.shutdown
                if sd and not (sd.keep_off() if j["action"] == "off" else sd.expect_off()):
                    raise OSError("cannot persist possible OFF")
            went = self._switch(us, False)
            unsure = [u.id for u in us if u not in went and u.id in j["maybe_off"]]
            if not went:
                if unsure:
                    return self._end("off_failed", f"AC unconfirmed for {', '.join(unsure)}. Check the output and "
                                     "automatic restore arming before relying on recovery.")
                return self._end("off_failed", "AC output didn't go off; nothing was cut")
            if j["action"] == "off":
                self._set(went_off=[u.id for u in went])
                return self._end("ok")
            self._off_wait([u.id for u in went])
        if j["phase"] == "reconcile":   # restarted during the off step
            end_m = monotonic() + CONNECT_S
            while any(self._ac(u)[0] is None for u in us) and monotonic() < end_m:
                time.sleep(POLL_S)
            observed = {u.id: self._ac(u)[0] for u in us}
            off = [uid for uid, ac in observed.items() if ac is False]
            unknown = [uid for uid, ac in observed.items() if ac is None]
            if unknown:
                # can't tell whether the off-write went out: never claim nothing was cut (Astra Pass 2 H6).
                # Off-or-unknown units go to the automatic restore; graceful tells stay, so the AC cycle happens
                self._set(maybe_off=unknown + off)
                if j["action"] == "off":
                    return self._end("interrupted", "AC could not be verified after restart. Check the output. Automatic restore is held.")
                return self._end("interrupted", f"the node restarted during the off step and {', '.join(unknown)} "
                                 "couldn't be read; left to the automatic restore")
            self._set(maybe_off=off)
            if not off:
                return self._end("interrupted", "AC reads on after restart. No further OFF requested.")
            if j["action"] == "off":
                return self._end("ok")
            self._off_wait(off)
        if j["phase"] == "wait":
            end_m = self.wait_end_m if self.wait_end_m is not None else monotonic() + j["off_s"]
            while monotonic() < end_m:
                time.sleep(min(POLL_S, max(0.01, end_m - monotonic())))
            self._set(phase="on", until=None, until_t=None)
        if j["phase"] == "on":
            targets = [self.units[x.upper()] for x in (j.get("went_off") or j["units"])]
            if j["action"] == "cycle":
                if not self._recover(targets):
                    return
                ok = targets
            else:
                ok = self._switch(targets, True)
            missing = [u.id for u in targets if u not in ok]
            if missing:
                return self._end("on_failed", f"{', '.join(missing)} AC still reads OFF after {TRIES} on-writes")
            stuck = [x for x in j["units"] if x not in (j.get("went_off") or j["units"])]
            if stuck:
                return self._end("off_failed", f"{', '.join(stuck)} AC didn't go off; the others were cycled")
            return self._end("ok")

    def _recover(self, targets):
        """Independent ON attempts. A missing response is never a negative acknowledgement."""
        j = self.job
        pending = [u for u in targets if not j["per"][u.id].get("on_at")]
        tickets, retry_at, attempts = {}, {}, {}
        held, unknown, failed = [], [], []
        deadline = monotonic() + RECOVERY_S
        while pending:
            waiting = []
            for u in list(pending):
                uid, now = u.id, monotonic()
                ac, read = self._ac(u)
                ticket = tickets.get(uid)
                if ac is True and (ticket is None or ticket.verified_by(read) or ticket.cancelled_before(read)):
                    # Includes a fresh post-restart ON, even if we never saw the write return.
                    self._ble(u).cancel_ac()
                    # The next boot treats on_at as proof of completed handoff.
                    # Persist the latch reset first. Until both checkpoints are
                    # durable the hold stays in place and recovery can re-read ON.
                    sd = u.state.shutdown
                    if sd and not sd.after_cycle(time.time()):
                        raise OSError(f"{uid}: cannot save shutdown reset after AC ON")
                    with self.lock:
                        j["per"][uid]["on_at"] = iso(time.time())
                        j["maybe_off"].remove(uid)
                        self._set(per=j["per"], maybe_off=j["maybe_off"])
                    if sd:
                        with sd.lock:
                            sd.hold = None
                    self.released.add(uid)
                    pending.remove(u)
                    continue
                if ticket and now < retry_at[uid] and ticket.cancelled_m is None:
                    continue  # let the next poll confirm even a timed-out send
                why = self._too_low(u)
                if why and why != "unknown":
                    held.append(uid)
                elif attempts.get(uid, 0) >= TRIES:
                    failed.append(uid)
                elif why or ac is None or not self._ready(u):
                    if now < deadline:
                        waiting.append(uid)
                        continue
                    unknown.append(uid)
                else:
                    attempts[uid] = attempts.get(uid, 0) + 1
                    j["per"][uid]["tries_on"] = attempts[uid]
                    self._set(per=j["per"])
                    tickets[uid] = self._ble(u).request_ac(True, f"power cycle by {j['by']}",
                        ttl=TRY_S - 5, guard=self._guard(u, True, j["id"]))
                    retry_at[uid] = now + TRY_S
                    continue
                self._ble(u).cancel_ac()
                pending.remove(u)
            if waiting != j.get("recovery_wait", []):
                self._set(recovery_wait=waiting)
            if pending:
                time.sleep(POLL_S)
        if not (held or unknown or failed):
            return True
        messages = []
        if unknown:
            messages.append(f"{', '.join(unknown)}: AC restore withheld after {RECOVERY_S} s without usable "
                            "battery or Bluetooth readings")
        if failed:
            messages.append(f"{', '.join(failed)}: AC ON not confirmed after {TRIES} attempts")
        if held:
            messages.append(f"{', '.join(held)}: AC left off at reserve")
        for u in targets:
            if u.id in held + unknown + failed:
                armed = u.state.shutdown and u.state.shutdown.armed_ac
                messages.append(f"{u.id}: " + ("automatic restore requires a steady grid" if armed else
                                                "automatic restore disarmed, operator action required"))
        with self.lock:
            j.update(held_off=held, telemetry_timeout=unknown)
            self._end("on_failed" if unknown or failed else "left_off", ". ".join(messages))
        return False

    def _latched(self, us):
        stages = [(u.state.shutdown, g) for u in us if u.state.shutdown for g in u.state.shutdown.groups()]
        return bool(stages and self.nut_ok() and all(sd.nut_flags(g)[1] for sd, g in stages))

    def _wait_grace(self, us):
        """Never derive elapsed grace from a persisted deadline or a disconnected interval."""
        for u in us:
            sd = u.state.shutdown
            if sd and sd.groups():
                sd.manual_tell(time.time(), f"power cycle by {self.job['by']} (graceful)")
                if sd.save_error:
                    raise OSError("cannot persist graceful tell")
        duration = self._grace_s(us)
        elapsed, last, was_serving = 0, None, False
        paused = object()
        while True:
            m = monotonic()
            off = [u for u in us if self._ac(u)[0] is False]
            if off:
                # The node did not issue OFF. Attribute only a known outage here,
                # leaving a manual switch-off on utility power alone.
                for u in off:
                    sd = u.state.shutdown
                    if sd and (u.state.grid_live() is False or sd.s.get("on_battery_since")):
                        sd.mark_outage_off(time.time())
                self._end("interrupted", "AC already off during graceful wait. Automatic protection takes over.")
                return False
            low = [u.id for u in us if self._on_battery(u) and self._at_reserve(u)]
            if low:
                self._end("reserve", ", ".join(low) + ": reserve reached, automatic protection takes over")
                return False
            serving = self._latched(us)
            epoch = getattr(self.nut_ok, "epoch", None)
            outage = any(self._established_outage(u) for u in us)
            gap = last is not None and m - last > 3
            changed = self.epoch is not epoch
            if gap or (not outage and (not serving or changed)):
                elapsed = 0
            elif serving and was_serving and not changed:
                elapsed += m - last
            if not serving or changed or gap:
                self.now_evt.clear()
            self.epoch = epoch
            last, was_serving = m, serving
            if self.override_id == self.job["id"]:
                if not serving and not self.nut_ok() and self._force_ready(us):
                    return True
                self.override_id = None
            remaining = max(0, duration - elapsed)
            due = remaining == 0 or self.now_evt.is_set()
            ready = all(self._ready(u) for u in us)
            if serving and due:
                unsafe = [u.id for u in us if self._ready(u) and u.state.grid_live() is False and self._too_low(u)]
                if unsafe:
                    self._end("reserve", ", ".join(unsafe) + ": cannot verify safe charge on battery. "
                              "Automatic protection takes over.")
                    return False
                if ready and all(not self._too_low(u) for u in us):
                    return True
            reason = "nut" if not serving else "telemetry" if due else None
            pause_key = (reason, bool(outage) if not serving else False)
            if pause_key != paused or changed or gap:
                pause = iso(time.time()) if not serving else None
                end = time.time() + remaining
                self._set(until=iso(end), until_t=end, nut_paused=pause, waiting_for=reason,
                          grace_paused=bool(outage and not serving))
                if reason:
                    self._event("ac_job_" + reason + "_wait", {"job": self.job["id"]})
                paused = pause_key
                last = monotonic()  # a slow checkpoint is not a break in listener service
            time.sleep(POLL_S)

    def _guard(self, u, want, job_id):
        """Checked by the Bluetooth thread right before it sends (after a fresh read)."""
        def ok():
            with self.lock:
                j = self.job
                if not j or j.get("id") != job_id or j.get("ended") or j.get("phase") != ("on" if want else "off"):
                    return False
            if want and j["action"] == "on" and getattr(u.state, "protection", None):
                return u.state.grid_live() is True
            if want:   # never switch back on at the reserve on battery (the cycle leaves it off instead)
                return j["action"] == "on" or not self._too_low(u)
            if j["mode"] == "graceful":
                if self.override_id == job_id:
                    return not self.nut_ok() and self._force_ready([u])
                if (self.epoch is not getattr(self.nut_ok, "epoch", None)
                        or not self._latched([self.units[x.upper()] for x in j["units"]])):
                    return False
            return self._too_low(u) is None
        return ok

    def _switch(self, us, want):
        """Write want to every unit back to back, then read back; re-send to the ones not there yet.
        Returns the units that read back want."""
        j = self.job
        key = "on" if want else "off"
        done, left = [], list(us)
        for attempt in range(1, TRIES + 1):
            sent = {}
            for u in left:
                sent[u.id] = self._ble(u).request_ac(want, f"{j['action']} by {j['by']}",
                                        ttl=TRY_S - 5, guard=self._guard(u, want, j["id"]))
                if not want and u.state.shutdown:
                    with u.state.shutdown.lock:
                        u.state.shutdown.off_ticket = sent[u.id]
                j["per"][u.id][f"tries_{key}"] = attempt
            self._set(per=j["per"])
            t_end = monotonic() + TRY_S
            while left and monotonic() < t_end:
                for u in list(left):
                    ac, t = self._ac(u)
                    if ac is want and sent[u.id].verified_by(t):
                        if want and u.id in j.get("maybe_off", []):
                            j["maybe_off"].remove(u.id)
                        left.remove(u)
                        done.append(u)
                        j["per"][u.id][f"{key}_at"] = iso(time.time())
                        self._set(per=j["per"])
                time.sleep(POLL_S)
            if not left:
                break
        for u in left:
            self._ble(u).cancel_ac()
            ac, t = self._ac(u)
            if not want and ac is True and sent[u.id].verified_by(t):
                j["maybe_off"].remove(u.id)
        self._set(per=j["per"])
        return done
