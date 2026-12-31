"""Shutdown and restore sequence (thresholds decided by the user 2026-12-15).

On battery, each NUT stage (thresholds.groups, earliest first) is told to shut down when the counted charge
falls to its Wh point (State.plan) or, as a backup, the lowest cell falls to its backup_cell_v. A stage, once
told, stays told (latched) until the AC has been restored. Telling a stage also tells every earlier stage.

AC cut: a confirmed reserve (cut_wh or backup reserve_cell_v) during an established outage takes priority
over remaining grace. The last grid sample must still show battery operation at dispatch. Cycle rule (user): once anything was told to shut down, the AC is ALWAYS cut and restored,
even if the grid came back first, so BIOS "power on after AC loss" brings everything back. If the grid
returns while stages are down, the remaining stages are told too (so nothing loses power uncleanly), then
the AC is cut once they've had their shutdown time.

Restore: AC back on once the grid has been present restore_min without a break (and the AC has been off at
least min_off_s), when the AC went off because of us or an outage. An AC switched off by hand with the grid
present is left alone.

Unarmed (the default): nothing is sent to NUT clients or the unit. Every step is still worked out and logged
with armed=false ("would ..."), and treated as done so the rest of the sequence can be followed.

Only a confirmed outage reserve can bypass normal cycle gates. Practice actions are display-only.
Grace counts only while serving latched FSD. Service breaks pause it on battery and reset it on utility.
A process restart always starts a full window. Wall times are for persistence and operator displays.
"""

import json
import powerstate
import os
import threading
from datetime import datetime
from time import monotonic

MARGIN_S = 60          # extra wait on top of a stage's shutdown time before the AC is cut
WRITE_RETRY_S = 90     # an AC write not read back by then is sent again
WRITE_TRIES = 3
FAILED_RETRY_S = 900   # a write that failed all its tries gets a new set of tries this often
CONFIRM_S = 15         # a trigger must hold this long on consecutive ticks
JUMP_S = 30            # wall clock and monotonic clock disagree by more than this = a clock step
GAP_S = 30             # ticks further apart than this = we weren't watching (restart the unbroken-grid wait)
MANUAL_RECHECK_S = 60  # an AC found off on grid becomes "outage" if the grid turns out lost within this
TIME_KEYS = ("ac_off_t", "grid_ok_since", "on_battery_since")
REC_TIME_KEYS = ("t", "sent_t", "done", "failed")
KINDS = ("reserve", "cycle")
_num = powerstate.timestamp


def _opt(v, check):
    return v is None or check(v)


def iso(t):
    return datetime.fromtimestamp(t).isoformat(timespec="seconds") if t else None


class Shutdown:
    def __init__(self, cfg, data_dir, on_event, ac_write=None, ac_cancel=None, nut_ok=None):
        self.cfg = cfg
        self.on_event = on_event
        self.ac_write = ac_write          # callable(want: bool, reason: str) -> None (queued on the BLE link)
        self.ac_cancel = ac_cancel        # callable() -> None: drop a queued write that hasn't gone out
        self.nut_ok = nut_ok or (lambda: False)   # callable() -> bool: NUT clients can see us right now
        self.path = os.path.join(data_dir, "shutdown.json")
        self.s = self._fresh()
        self.hold = None                  # id of a manual power action (acjob) running: no automatic steps meanwhile
        self.lock = threading.RLock()     # the ticker and the web server (skip / cancel) both change the state
        self.held = {}                    # trigger key -> monotonic time it started holding
        self.last = None                  # (wall, monotonic) of the last tick
        self.save_error = None
        self.notes = set()                # one-time log lines already written (waiting for NUT, ...)
        self.seen = (None, None)          # (grid, ac_on) of the last tick, for phase()
        self.grid_live = None             # callable() -> True/False/None: the grid as Bluetooth reads it right now
        self.epoch = None
        self.grid_sample = None
        self.grace = {}                   # stage -> effective monotonic start, excluding pauses
        self.was_serving = False
        self.grace_tick = None
        self.dispatch = None
        self.off_ticket = None
        self.practice = None              # never an input to a real write
        self.grid_since_m = None
        self.off_since_m = None
        self.load()
        # fixed by the user (2026-12-15): always cycle the AC once anything was told; no minimum charge for AC on.
        # Other values aren't supported: say so once instead of silently pretending (Neon QA 2026-12-21)
        thr = self.thr
        if thr.get("cycle_ac_after_shutdown", True) is not True or thr.get("ac_on_min_pct") is not None:
            self.on_event("config_ignored", {"keys": {"cycle_ac_after_shutdown": thr.get("cycle_ac_after_shutdown", True),
                                                      "ac_on_min_pct": thr.get("ac_on_min_pct")},
                                             "why": "not supported: the AC is always cycled and restored with no minimum charge"})
        if self.armed_nut and not self.armed_ac and self.groups():
            # hosts told for real can't be brought back by an AC cycle the node isn't allowed to do
            self.on_event("config_warning", {"why": "shutdown is armed but AC control isn't: machines told to shut "
                                                    "down won't be power-cycled back on"})

    # ---- settings
    @property
    def thr(self):
        return self.cfg.get("thresholds", {})

    @property
    def armed_nut(self):
        return getattr(self, "commissioned", False) or self.cfg.get("shutdown", {}).get("armed") is True

    @property
    def armed_ac(self):
        return getattr(self, "commissioned", False) or self.cfg.get("ac_control", {}).get("armed") is True

    def groups(self):
        return [g["name"] for g in self.thr.get("groups") or []]

    def group_cfg(self, name):
        return next((g for g in self.thr.get("groups") or [] if g["name"] == name), {})

    # ---- persisted state
    @staticmethod
    def _fresh():
        return {"told": {},          # group -> {"t", "why", "armed", "manual"?}
                "cut": None,         # {"t", "why", "kind", "armed", "tries", "sent_t"} once the AC cut was decided
                "restore": None,     # {"t", "armed", "tries", "sent_t"} once the AC-on was decided
                "ac_off_reason": None,  # "cut" | "outage" | "manual" while the AC is off
                "ac_off_t": None,
                "grid_ok_since": None,
                "on_battery_since": None}

    def load(self):
        def lost(detail):
            self.s["recovered"] = detail["why"]
            self.on_event("shutdown_state_lost", detail)

        d = powerstate.load(self.path, self._invalid, lost)
        if d is None:
            return
        self.s = d
        # Intent is recomputed with current evidence. Preserve real latches and off provenance.
        d["grid_ok_since"] = None
        d.pop("cut_due", None)
        d.pop("cut_kind", None)
        for k in ("cut", "restore"):
            r = d[k]
            if r and not r["armed"]:
                d[k] = None
        if d["cut"] and not d["cut"].get("done"):
            if d["cut"]["tries"]:
                d["cut_sent"] = True
            d["cut"] = None
        d["restore"] = None

    @staticmethod
    def _invalid(d):
        """None when a saved state has the shape this code expects, else why not. Every field the code reads is
        checked here (Astra Pass 2: a record missing "armed" used to pass and then crash every tick)."""
        boolish = lambda v: isinstance(v, bool)
        text = lambda v: isinstance(v, str)
        count = lambda v: isinstance(v, int) and not isinstance(v, bool) and v >= 0
        if not isinstance(d, dict):
            return "not an object"
        if not Shutdown._fresh().keys() <= d.keys() or not isinstance(d["told"], dict):
            return "told"
        for g, i in d.get("told", {}).items():
            if not (isinstance(i, dict) and _num(i.get("t")) and text(i.get("why"))
                    and g and boolish(i.get("armed")) and _opt(i.get("manual"), boolish)
                    and (not i.get("manual") or i["armed"])):
                return f"told.{g}"
        for k in ("cut", "restore"):
            r = d.get(k)
            if r is None:
                continue
            if not (isinstance(r, dict) and _num(r.get("t")) and boolish(r.get("armed")) and count(r.get("tries"))
                    and "sent_t" in r and (r["tries"] > 0) == (r["sent_t"] is not None)
                    and r["tries"] <= WRITE_TRIES and (not r.get("failed") or r["tries"] == WRITE_TRIES)
                    and (r["armed"] or not any(r.get(x) for x in ("tries", "done", "failed")))
                    and all(_opt(r.get(x), _num) for x in ("sent_t", "done", "failed"))
                    and count(r.get("retry_n", 0))):
                return k
            if k == "cut" and not (text(r.get("why")) and r.get("kind") in KINDS):
                return k
        for k in TIME_KEYS:
            if not _opt(d.get(k), _num):
                return k
        if d.get("ac_off_reason") not in (None, "cut", "outage", "manual"):
            return "ac_off_reason"
        if bool(d["ac_off_reason"]) != bool(d["ac_off_t"]):
            return "off time"
        if ("cut_due" in d or "cut_kind" in d) and not (text(d.get("cut_due")) and d["cut_due"]
                                                        and d.get("cut_kind") in KINDS and not d["cut"]):
            return "cut_due"
        if d["grid_ok_since"] and d["on_battery_since"]:
            return "conflicting grid states"
        if d["cut"] and d["cut"].get("done") and not d["ac_off_reason"]:
            return "cut without observed OFF"
        if d["restore"] and d["restore"]["armed"] and d["ac_off_reason"] not in ("cut", "outage"):
            return "restore without observed OFF"
        if not _opt(d.get("intentional_off"), boolish):
            return "intentional off"
        if not _opt(d.get("cut_sent"), boolish):
            return "cut_sent"
        if "wait_restarts" in d and not count(d["wait_restarts"]):
            return "wait_restarts"
        if not _opt(d.get("nut_armed"), boolish):
            return "nut_armed"
        if not _opt(d.get("recovered"), text):
            return "recovered"
        sk = d.get("skip")
        if sk is not None and not (isinstance(sk, dict) and text(sk.get("group")) and _num(sk.get("t"))
                                   and _num(sk.get("outage")) and _opt(sk.get("cancelled_t"), _num)
                                   and text(sk.get("by")) and _opt(sk.get("cancelled_by"), text)):
            return "skip"
        return None

    def save(self):
        try:
            powerstate.store(self.path, self.s)
            self.save_error = None
            return True
        except (OSError, ValueError) as e:
            if self.save_error is None:
                self.on_event("shutdown_save_failed", {"err": repr(e)})
            self.save_error = repr(e)
            return False

    # ---- small helpers
    def _note(self, key, etype, detail):
        """Log an event once until the condition clears (_clear_note)."""
        if key not in self.notes:
            self.notes.add(key)
            self.on_event(etype, detail)

    def _clear_note(self, key):
        self.notes.discard(key)

    def _cancel(self):
        self.dispatch = None
        if self.ac_cancel:
            self.ac_cancel()

    def _held(self, key, cond, mono):
        """cond has been true on every tick for CONFIRM_S."""
        if not cond:
            self.held.pop(key, None)
            return False
        return mono - self.held.setdefault(key, mono) >= CONFIRM_S

    # ---- main step (every 5 s from State.tick)
    def tick(self, now, grid, plan, cell_mv, ac_on, mono=None, read_m=None, ac_conflict=False):
        """grid: True/False/None, plan: State.plan() dict or None, cell_mv: lowest cell or None,
        ac_on: the AC switch as last read over Bluetooth (True/False/None). mono: monotonic time (tests)."""
        with self.lock:
            self._tick(now, grid, plan, cell_mv, None if ac_conflict else ac_on,
                       monotonic() if mono is None else mono, read_m, ac_conflict)

    # ---- hosts bypass (user, 2026-12-16): an admin skips the FIRST stage once per outage, on battery only;
    # it then goes down with the next stage (telling a stage tells every earlier one). Cancel = back to normal
    # (already past its point = told on the next tick). Not possible once that stage was told.
    def skip_state(self):
        sk = self.s.get("skip")
        if not sk or sk.get("outage") != self.s.get("on_battery_since"):
            return None   # from an earlier outage: spent
        return sk

    def skip_active(self):
        """A skip counts only until the skipped stage is told (with the next one): then it's over (Neon QA)."""
        sk = self.skip_state()
        return bool(sk and not sk.get("cancelled_t") and sk.get("group") not in self.s["told"])

    def skip(self, now, by):
        """None if done, else why not."""
        with self.lock:
            names = self.groups()
            if len(names) < 2:
                return "there is no later stage to shut the hosts down with"
            if not self.s.get("on_battery_since"):
                return "only while on battery"
            if self.hold:
                return "a power action is running"
            if names[0] in self.s["told"]:
                return f"{self.group_cfg(names[0]).get('label', names[0])} was already told to shut down"
            if self.skip_state():
                return "the skip was already used this outage"
            self.s["skip"] = {"group": names[0], "by": str(by)[:64], "t": now, "outage": self.s["on_battery_since"]}
            self.on_event("stage_skipped", {"group": names[0], "label": self.group_cfg(names[0]).get("label", names[0]),
                                            "with": self.group_cfg(names[1]).get("label", names[1]), "by": str(by)[:64]})
            self.save()
            return None

    def cancel_skip(self, now, by):
        with self.lock:
            sk = self.skip_state()
            if not sk or not self.skip_active():
                return "nothing skipped right now"
            sk.update(cancelled_by=str(by)[:64], cancelled_t=now)
            self.on_event("skip_cancelled", {"group": sk["group"], "label": self.group_cfg(sk["group"]).get("label", sk["group"]),
                                             "by": str(by)[:64]})
            self.save()
            return None

    def _tick(self, now, grid, plan, cell_mv, ac_on, mono, read_m, ac_conflict=False):
        self.seen = (grid, ac_on)
        before = json.dumps(self.s, sort_keys=True)
        was_ok = self.s["grid_ok_since"]
        self._clock(now, mono)
        self._reconcile_arming()
        # Captured after the dirty-state snapshot so clearing provenance is durable.
        # With no in-process ticket, a fresh sample after boot supersedes old intent.
        if ac_on is True and read_m is not None and not self.hold:
            ticket = self.off_ticket
            if (ticket and ticket.verified_by(read_m)) or (not self.s["cut"] and
                    (ticket is None or ticket.cancelled_before(read_m))):
                self.s.pop("cut_sent", None)
                self.off_ticket = None
        self._track_ac(now, grid, ac_on)
        s = self.s
        if grid is True:
            if self.grid_since_m is None:
                s["grid_ok_since"] = now
                self.grid_since_m = mono
            s["on_battery_since"] = None
        else:
            self.grid_since_m = None
            s["grid_ok_since"] = None
            if grid is False:
                s["on_battery_since"] = s["on_battery_since"] or now
        if was_ok and not s["grid_ok_since"] and s["ac_off_reason"]:
            s["wait_restarts"] = s.get("wait_restarts", 0) + 1
        if ac_on is False:
            if self.off_since_m is None:
                self.off_since_m = mono
        elif ac_on is True or ac_conflict:
            self.off_since_m = None

        if s["restore"] and (not self._grid_steady(grid) or not self.armed_ac):
            self._drop("restore", "grid wait interrupted or AC disarmed")
        c = s["cut"]
        if c and not c.get("done") and ac_on is not False and not self._cut_allowed(c["kind"], grid):
            self._drop("cut", "cut conditions changed")
        if self.hold or s.get("intentional_off"):
            self.held.clear()
        else:
            battery = grid is False or (grid is None and s["on_battery_since"])
            if battery and plan:
                cell_v = cell_mv / 1000 if cell_mv is not None else None
                self._on_battery(now, mono, plan, plan.get("left_wh"), cell_v)
            else:
                self.held.clear()
            if grid is True and s["told"] and not s["cut"] and ac_on is True and self.groups():
                self._tell(now, self.groups()[-1], "grid back with stages down: AC will be cycled")
        self._service_grace(now, mono)
        if ac_conflict and not self.hold:
            # Continue NUT staging, but neither confirm nor retry a switch.
            # Require a new minimum OFF interval before a restore.
            self._cancel()
            if s["restore"]:
                self._drop("restore", "AC switch conflicts with output")
        elif not self.hold and not s.get("intentional_off"):
            self._check_writes(now, ac_on, grid)
            if not s["cut"] and not s["restore"] and ac_on is not False:
                self._decide_cut(now, grid, ac_on)
            self._maybe_restore(now, grid, ac_on)
        if self.save_error or json.dumps(self.s, sort_keys=True) != before:
            self.save()

    def _drop(self, step, why):
        self.s[step] = None
        self._cancel()
        self.on_event(f"ac_{step}_dropped", {"why": why})

    def interrupt_grid(self):
        """A single contrary BLE sample between ticks also interrupts the restore wait."""
        with self.lock:
            self.grid_since_m = None

    def _grid_steady(self, grid):
        return (grid is True and self.grid_since_m is not None and
                self.last[1] - self.grid_since_m >= (self.thr.get("restore_min") or 15) * 60)

    def _service_grace(self, now, mono):
        epoch = getattr(self.nut_ok, "epoch", None)
        active = {g for g, i in self.s["told"].items() if self._really_told(i)}
        serving = bool(active and self.nut_ok())
        interrupted = not serving or self.epoch is not epoch or not self.was_serving
        self.epoch = epoch
        if interrupted and not self.s["on_battery_since"]:
            self.grace.clear()
        # On battery retain served seconds across listener breaks. A restart
        # or a gap in monitoring always starts a new window (_clock).
        previous = self.grace_tick if self.grace_tick is not None else mono
        self.grace_tick = mono
        self.was_serving = serving
        self.grace = {g: start + (mono - previous if interrupted else 0)
                      for g, start in self.grace.items() if g in active}
        if active and not serving:
            self._note("nut_down", "shutdown_waiting_nut", {"stages": sorted(active)})
            return
        self._clear_note("nut_down")
        for g in active:
            if g not in self.grace or interrupted:
                start = self.grace.setdefault(g, mono)
                self.s["told"][g]["t"] = now - (mono - start)

    def _cycle_ready(self):
        names = self.groups()
        if not self.nut_ok() or self.epoch is not getattr(self.nut_ok, "epoch", None):
            return False
        return bool(names and all(
            self.nut_flags(g)[1] and g in self.grace and
            self.last[1] - self.grace[g] >= (self.group_cfg(g).get("shutdown_min") or 0) * 60 + MARGIN_S
            for g in names))

    def _cut_allowed(self, kind, grid):
        if not self.armed_ac:
            return False
        if kind == "reserve":
            # This is the battery floor. Neither a healthy listener nor a
            # partially served shutdown window can spend the remaining reserve.
            return grid is not True and bool(self.s.get("on_battery_since"))
        return kind == "cycle" and grid is True and self._cycle_ready()

    def _still_wanted(self, want, rec, attempt):
        with self.lock:
            cur = self.s["restore" if want else "cut"]
            if (cur is not rec or not self.armed_ac or not rec["armed"] or self.hold or
                    self.dispatch is not attempt or rec.get("done") or rec.get("failed") or not self.grid_live):
                return False
            if not want and rec["kind"] == "reserve":
                raw = (self.grid_sample or self.grid_live)()
                return raw is False and self._cut_allowed("reserve", raw)
            grid = self.grid_live()
            return self._grid_steady(grid) if want else self._cut_allowed(rec["kind"], grid)

    def _clock(self, now, mono):
        """Check the wall clock against the monotonic one: a step shifts every stored time with it."""
        if self.last:
            dw, dm = now - self.last[0], mono - self.last[1]
            if abs(dw - dm) > JUMP_S:
                self._shift(dw - dm)
                self.on_event("clock_step", {"seconds": round(dw - dm)})
            if dm > GAP_S or dm < 0:
                self.grace.clear()
                self.grid_since_m = None
                self.s["grid_ok_since"] = None
                self.held.clear()   # we weren't watching: no trigger has held "on consecutive ticks"
        self.last = (now, mono)

    def _shift(self, j):
        s = self.s
        for k in TIME_KEYS:
            if s.get(k) is not None:
                s[k] += j
        for info in s["told"].values():
            info["t"] += j
        for rec in (s["cut"], s["restore"]):
            for k in REC_TIME_KEYS:
                if rec and rec.get(k):
                    rec[k] += j
        sk = s.get("skip")
        if sk:
            for k in ("t", "outage", "cancelled_t"):
                if sk.get(k):
                    sk[k] += j

    def _reconcile_arming(self):
        # A practice tell is evidence of neither a real shutdown nor a current threshold.
        if self.armed_nut and any(not i["armed"] for i in self.s["told"].values()):
            self.s["told"] = {g: i for g, i in self.s["told"].items() if i["armed"]}
            self.held.clear()
        if self.practice and self.armed_nut:
            self.practice = None

    def _track_ac(self, now, grid, ac_on):
        s = self.s
        cut = s["cut"]
        if ac_on is True and (s["ac_off_reason"] or (cut and cut.get("done"))):
            if s["restore"]:
                self.on_event("ac_restore_ok", {"tries": s["restore"]["tries"],
                                                "seconds": round(now - s["restore"]["t"])})
            return self._reset(now, "AC observed back on")
        if ac_on is False:
            self.off_ticket = None
            self.practice = None
        if ac_on is False and s.get("intentional_off"):
            s["ac_off_reason"] = "manual"
            s["ac_off_t"] = s["ac_off_t"] or now
            return
        if ac_on is True and not self.hold:
            s.pop("intentional_off", None)
        if ac_on is False and s["ac_off_reason"] is None:
            if cut and not cut["tries"]:
                # Nothing was dispatched before this independent switch-off.
                s["cut"] = cut = None
            # why is it off? ours, an outage (on battery, or the unit cut itself at 0 %), or by hand
            s["ac_off_reason"] = "cut" if cut else "outage" if (grid is False or s["on_battery_since"]
                                                                 or s.get("recovered") or s.get("cut_sent")) else "manual"
            s["ac_off_t"] = now
        elif (ac_on is False and s["ac_off_reason"] == "manual" and grid is False
              and now - (s["ac_off_t"] or now) <= MANUAL_RECHECK_S):
            # the AC switch reads at once, the grid change needs two reads: the grid was really lost (H9)
            s["ac_off_reason"] = "outage"
        elif ac_on is True:
            s.pop("recovered", None)

    def _reset(self, now, after, armed=None):
        s = self.s
        if s["told"] or s["cut"] or s.get("cut_due") or s["restore"]:
            self.on_event("shutdown_reset", {"armed": self.armed_ac if armed is None else armed,
                                             "stages": list(s["told"]), "after": after})
        keep = {k: s.get(k) for k in ("grid_ok_since", "on_battery_since", "skip")}   # skip stays spent this outage
        self.s = self._fresh()
        self.s.update(keep)
        self.grace.clear()
        self.off_since_m = self.practice = self.off_ticket = None
        self.held.clear()   # any trigger must hold its full time again
        self._cancel()

    def manual_tell(self, now, why):
        """Graceful power cycle: tell every stage now, so clients really see FSD even when unarmed."""
        with self.lock:
            names = self.groups()
            if names:
                self.practice = None
                self._tell(now, names[-1], why, armed=True, manual=True)
                self.save()

    def after_cycle(self, now, after="power cycle"):
        """A manual power action brought the AC back on: everything told is back up through it, so start fresh."""
        with self.lock:
            self._reset(now, after, armed=True)
            return self.save()

    def keep_off(self):
        """Persist operator intent before dispatch, even if the process dies during the write."""
        with self.lock:
            self.s["intentional_off"] = True
            return self.save()

    def expect_off(self):
        """Keep attribution across a timed-out manual send, even before OFF is observed."""
        with self.lock:
            self.s["cut_sent"] = True
            return self.save()

    def mark_outage_off(self, now):
        """A manual cycle left the AC off (reserve reached on battery): restore it like after an outage."""
        with self.lock:
            self.s["ac_off_reason"], self.s["ac_off_t"] = "outage", now
            self.save()

    def _tell(self, now, name, why, armed=None, manual=False):
        """Tell a stage (and every earlier one) to shut down."""
        armed = self.armed_nut if armed is None else armed
        names = self.groups()
        upto = names[:names.index(name) + 1] if name in names else [name]
        for g in upto:
            if g not in self.s["told"]:
                self.s["told"][g] = {"t": now, "why": why if g == name else f"before {name}", "armed": armed}
                if manual:
                    self.s["told"][g]["manual"] = True
                self.on_event("shutdown_stage", {"group": g, "label": self.group_cfg(g).get("label", g),
                                                 "why": self.s["told"][g]["why"], "armed": armed})
            elif manual or (armed and not self.s["told"][g].get("armed")):
                # told earlier as "would"; now really told: its shutdown time starts now
                self.s["told"][g].update(armed=True, t=now, manual=manual or self.s["told"][g].get("manual", False))

    def _on_battery(self, now, mono, plan, left, cell_v):
        skipped = self.s["skip"]["group"] if self.skip_active() else None
        for g in plan.get("groups") or []:
            if g["name"] in self.s["told"] or g["name"] == skipped:
                # not checked this tick: its hold timers must start over (Astra round 3 M-F)
                self.held.pop(("wh", g["name"]), None)
                self.held.pop(("cell", g["name"]), None)
                continue
            wh_hit = self._held(("wh", g["name"]), left is not None and left <= g["wh"], mono)
            cell_hit = self._held(("cell", g["name"]), bool(cell_v is not None and g.get("backup_cell_v")
                                                            and cell_v <= g["backup_cell_v"]), mono)
            if wh_hit:
                self._tell(now, g["name"], f"{left} Wh left (stage point {g['wh']} Wh)"
                           + (", from the unit's own SoC" if plan.get("left_src") == "unit_soc" else ""))
            elif cell_hit:
                self._tell(now, g["name"], f"lowest cell {cell_v:.3f} V (backup {g['backup_cell_v']} V)")
        res_wh = self._held(("wh", "reserve"), left is not None and left <= plan["cut_wh"], mono)
        res_cell = self._held(("cell", "reserve"), bool(cell_v is not None and plan.get("cut_cell_v")
                                                        and cell_v <= plan["cut_cell_v"]), mono)
        if not (res_wh or res_cell):
            self.s.pop("cut_due", None)
            self.s.pop("cut_kind", None)
        if (res_wh or res_cell) and not self.s["cut"]:
            if self.groups():
                self._tell(now, self.groups()[-1], "reserve reached")
            self.s["cut_due"] = (f"{left} Wh left (reserve {plan['cut_wh']} Wh)" if res_wh
                                 else f"lowest cell {cell_v:.3f} V (reserve {plan['cut_cell_v']} V)")
            self.s["cut_kind"] = "reserve"

    def _decide_cut(self, now, grid, ac_on):
        s = self.s
        if grid is True:
            s.pop("cut_due", None)
            s.pop("cut_kind", None)
            if not s["told"] or ac_on is not True:
                return
            kind, why = "cycle", "grid back with stages down (AC cycle)"
        elif s.get("on_battery_since") and s.get("cut_kind") == "reserve":
            kind, why = "reserve", s["cut_due"]
        else:
            return
        real = self._cut_allowed(kind, grid)
        if not real:
            if any(i["armed"] for i in s["told"].values()):
                if not self.armed_ac:
                    self._note("told_no_cycle", "config_warning", {"why": "real shutdown latched, AC control disarmed"})
                return
            if self.practice or any(now - i["t"] < (self.group_cfg(g).get("shutdown_min") or 0) * 60 + MARGIN_S
                                    for g, i in s["told"].items()):
                return
        rec = {"t": now, "why": why, "kind": kind, "armed": real, "tries": 0, "sent_t": None}
        self.on_event("ac_cut", {"why": why, "armed": real})
        if real:
            self.practice = None
            s.pop("cut_due", None)
            s.pop("cut_kind", None)
            s["cut"] = rec
            self._send(now, rec, False, "cut")
        else:
            self.practice = rec

    def _really_told(self, info):
        return bool(info.get("armed") and (self.armed_nut or info.get("manual")))

    def _send(self, now, rec, want, reason, *, requeue=False):
        if rec["armed"] and self.armed_ac and self.ac_write:
            if not want:
                # Journal the proposed attempt before dispatch. Failed checkpoints
                # leave the previous retry deadline and attribution untouched.
                previous = rec["tries"], rec["sent_t"], self.s.get("cut_sent")
                rec.update(tries=rec["tries"] + (0 if requeue else 1), sent_t=now)
                self.s["cut_sent"] = True
                if not self.save():
                    rec.update(tries=previous[0], sent_t=previous[1])
                    if not previous[2]:
                        self.s.pop("cut_sent", None)
                    return
            else:
                rec.update(tries=rec["tries"] + 1, sent_t=now)
            self.dispatch = attempt = object()
            ticket = self.ac_write(want, reason, guard=lambda: self._still_wanted(want, rec, attempt))
            if not want:
                self.off_ticket = ticket

    def _check_writes(self, now, ac_on, grid=None):
        """Re-send an AC write that hasn't read back; after WRITE_TRIES say so, keep reading back, and start a
        new set of tries every FAILED_RETRY_S (a Bluetooth spell must not leave the rack dark for good)."""
        for rec, want, kind in ((self.s["cut"], False, "cut"), (self.s["restore"], True, "restore")):
            if not rec or not rec["armed"] or rec.get("done"):
                continue
            if ac_on is want:
                rec["done"] = now
                self.on_event(f"ac_{kind}_ok", {"tries": rec["tries"], "seconds": round(now - rec["t"]),
                                                "after_failing": bool(rec.get("failed"))})
            elif not self.armed_ac:
                continue
            elif not want and rec.get("kind") != "reserve" and grid is True and not self._cycle_ready():
                # an AC cycle retry waits for NUT and the full shutdown time again (Astra round 3 H-A)
                self._note("cycle_retry_wait", "ac_cycle_waiting_nut", {"stages": list(self.s["told"]), "retry": True})
                continue
            elif rec.get("failed"):
                if now - rec["failed"] >= FAILED_RETRY_S:
                    rec.update(failed=None, tries=0, sent_t=None, retry_n=rec.get("retry_n", 0) + 1)
                    self.on_event(f"ac_{kind}_retry", {"round": rec["retry_n"]})
                    self._send(now, rec, want, kind)
            elif not want and rec.get("kind") == "reserve" and self.grid_sample and self.grid_sample() is not False:
                # A link outage must not exhaust retries or start the 15-minute
                # failure backoff before Bluetooth can even dispatch the command.
                continue
            elif (not want and rec.get("kind") == "reserve" and rec["tries"] > 0
                  and self.off_ticket is not None and self.off_ticket.cancelled_m is not None and self.grid_sample):
                # Only a queued attempt can be cancelled. Re-journal its full
                # retry window through the same pre-dispatch check as a new OFF.
                self._send(now, rec, False, kind, requeue=True)
            elif not rec["tries"] or now - rec["sent_t"] >= WRITE_RETRY_S:
                if rec["tries"] >= WRITE_TRIES:
                    rec["failed"] = now
                    self._cancel()
                    self.on_event(f"ac_{kind}_failed", {"tries": rec["tries"]})
                else:
                    self._send(now, rec, want, kind)

    def _maybe_restore(self, now, grid, ac_on):
        s = self.s
        if s.get("intentional_off") or s["restore"] or not self._grid_steady(grid):
            return
        min_off = self.cfg.get("ac_control", {}).get("min_off_s", 60)
        if ac_on is False and s["ac_off_reason"] in ("cut", "outage"):
            if self.armed_ac and self.off_since_m is not None and self.last[1] - self.off_since_m >= min_off:
                s["restore"] = {"t": now, "armed": True, "tries": 0, "sent_t": None}
                self.on_event("ac_restore", {"armed": True, "after": s["ac_off_reason"],
                                             "grid_stable_min": round((self.last[1] - self.grid_since_m) / 60)})
                self._send(now, s["restore"], True, "restore")
        elif self.practice and now - self.practice["t"] >= min_off:
            self.practice = None
            self.on_event("ac_restore", {"armed": False, "after": "practice",
                                         "grid_stable_min": round((self.last[1] - self.grid_since_m) / 60)})
            if not any(i["armed"] for i in s["told"].values()):
                s["told"].clear()

    def phase(self):
        """Where the sequence stands, for the page and the e-paper (Neon M12, preview D approved 2026-12-21):
        normal | on_battery | shutting_down | ac_off | grid_wait | restore_failed, plus "would" when the step is
        only worked out (not armed)."""
        s = self.s
        grid, ac_on = self.seen
        cut, r = s["cut"], s["restore"]
        would = False
        if r and r["armed"] and r.get("failed") and not r.get("done"):
            ph = "restore_failed"
        elif (ac_on is False and s["ac_off_reason"] in ("cut", "outage")):
            ph = "grid_wait" if grid is True else "ac_off"
            would = bool(cut and not cut["armed"])
        elif self.practice and not any(i["armed"] for i in s["told"].values()):
            ph, would = ("grid_wait" if grid is True else "ac_off"), True
        elif s["told"]:
            ph = "shutting_down"
            would = not any(self._really_told(i) for i in s["told"].values())
        elif s["on_battery_since"] or grid is False:
            ph = "on_battery"
        else:
            ph = "normal"
        return {"phase": ph, "would": would}

    # ---- what NUT clients see, per stage
    def nut_flags(self, name):
        """(told, armed): told = this stage was told to shut down; armed = clients really see it (LB + FSD):
        told for real and shutdown still armed (or a graceful power cycle told it)."""
        info = self.s["told"].get(name)
        return bool(info), bool(info and self._really_told(info))

    def status(self):
        with self.lock:
            return self._status()

    def _status(self):
        s = dict(self.s, cut=self.s["cut"] or self.practice)
        return {"armed": {"nut": self.armed_nut, "ac": self.armed_ac},
                "told": {g: {"since": iso(i["t"]), "why": i["why"], "armed": self._really_told(i)} for g, i in s["told"].items()},
                "cut": ({"at": iso(s["cut"]["t"]), "why": s["cut"]["why"], "armed": s["cut"]["armed"],
                         "done": iso(s["cut"].get("done")), "failed": bool(s["cut"].get("failed")),
                         "kind": s["cut"].get("kind"), "tries": s["cut"]["tries"], "retries": s["cut"].get("retry_n", 0),
                         "next_try": iso(s["cut"]["failed"] + FAILED_RETRY_S) if s["cut"].get("failed") else None}
                        if s["cut"] else None),
                "cut_due": s.get("cut_due"),
                "restore": ({"at": iso(s["restore"]["t"]), "armed": s["restore"]["armed"], "done": iso(s["restore"].get("done")),
                             "failed": bool(s["restore"].get("failed")), "retries": s["restore"].get("retry_n", 0),
                             "tries": s["restore"]["tries"], "sent_at": iso(s["restore"].get("sent_t")),
                             "next_try": iso(s["restore"]["failed"] + FAILED_RETRY_S) if s["restore"].get("failed") else None}
                            if s["restore"] else None),
                "ac_off_reason": s["ac_off_reason"],
                "ac_off_at": iso(s["ac_off_t"]),
                "wait_restarts": s.get("wait_restarts", 0),
                "restore_s": (self.thr.get("restore_min") or 15) * 60,
                "grid_ok_since": iso(s["grid_ok_since"]),
                "on_battery_since": iso(s["on_battery_since"]),
                "hold": self.hold,
                **self.phase(),
                "nut_ok": self.nut_ok(),
                "save_error": self.save_error,
                "recovered": s.get("recovered"),
                "skip": ({"group": sk["group"], "by": sk["by"], "at": iso(sk["t"]), "active": self.skip_active(),
                          "cancelled_by": sk.get("cancelled_by"), "cancelled_at": iso(sk.get("cancelled_t"))}
                         if (sk := self.skip_state()) else None)}
