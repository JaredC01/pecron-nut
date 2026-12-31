"""Live state of one site: latest readings, derived values, events, minute history."""

import math
from contextlib import nullcontext
import shutil
import socket
import subprocess
import threading
import time
from datetime import datetime
from time import monotonic
from pathlib import Path

import ble_switches
import stamp as _stamp

_HERE = Path(__file__).resolve().parent
# code = the node's Python files, its page and the e-paper renderer; page = just the page files
NODE_VERSION = _stamp.stamp(_stamp.files_in(*_HERE.glob("*.py"), _HERE / "static", _HERE / "epaper", patterns=("*.py", "*.js", "*.css", "*.html", "*.png")), _HERE)
PAGE_VERSION = _stamp.PageFingerprint(_HERE / "static", interval=5)

RS485_STALE_S = 10


def observe_bms(previous, rec):
    """Page 03 observations only. Never use the experimental counter as a charge source."""
    wh, counter = rec.get("bms_wh"), rec.get("counter")
    if type(counter) is not int or not 0 <= counter <= 65535:
        return {}
    if type(wh) is not int or not 1000 <= wh <= 10000:
        wh = None
    now = rec["m"]
    dt = now - previous["at"] if previous else 0
    continuous = previous and 0 < dt <= RS485_STALE_S and previous["wh"] == wh
    repeats = min(3, previous["repeats"] + 1) if continuous else 1
    # A decreasing word might be a wrap or a reset. Start a new observation
    # instead of adding 65536 without evidence. Each window lasts up to 10 min.
    if continuous and counter >= previous["counter"] and now - previous["start"] <= 600:
        start, first = previous["start"], previous["first"]
        drawn = previous["drawn"] + max(0, previous["amps"]) * dt / 3600
    else:
        start, first, drawn = now, counter, 0
    return dict(at=now, start=start, first=first, counter=counter, drawn=drawn,
                amps=rec["cur_a"], wh=wh, repeats=repeats, report=dict(
                    reported_wh=wh if repeats >= 3 else None, charging_flag=rec.get("charging_flag"),
                    counter=counter, counter_delta=counter-first if now > start else None,
                    discharge_ah=round(drawn, 5) if now > start else None))


CHG_A = 0.5            # summed pack current (A, charge) that starts a charge...
CHG_END_A = 0.2        # ...and the level it must drop under to end it (no flicker at the taper)
CHG_HOLD_S = 60        # a charging change must hold this long (top-up pulses after a full charge are shorter)
OWN_W = 30             # input watts beyond the output (passthrough load) that mean its own charger is running
AFTER_OUTAGE_S = 600   # a charge that starts this soon after the grid returns is the after-outage recharge
BLE_STALE_S = 60
GRID_CONFIRM = 2       # Bluetooth reads that must agree before the grid state changes (one odd read changes nothing)
TICK_STALE_S = 30      # the safety tick hasn't finished for this long: NUT reports the data as stale
SOC_MARGIN_PCT = 10    # fallback energy from the unit's own SoC (when the RS485 count is unusable): this much lower


def pi_usage(previous, root=Path("/proc")):
    """Whole-machine busy time since the previous sample, and OS-visible memory."""
    stats = dict(cpu_pct=None, ram_total_mib=None, ram_used_mib=None)
    try:
        with (root / "stat").open() as f:
            fields = f.readline().split()
        # Guest time is already counted in user/nice. Exclude idle and I/O wait.
        if fields[:1] == ["cpu"] and len(fields) >= 9:
            ticks = tuple(map(int, fields[1:9]))
            stats["_cpu_ticks"] = ticks
            if previous:
                changes = [n - old for n, old in zip(ticks, previous)]
                total = sum(changes)
                if total > 0 and min(changes) >= 0:
                    stats["cpu_pct"] = round(100 * (total - sum(changes[3:5])) / total, 1)
    except (OSError, ValueError):
        pass
    try:
        mem = {}
        for line in (root / "meminfo").read_text().splitlines():
            parts = line.split()
            if len(parts) == 3 and parts[0] in ("MemTotal:", "MemAvailable:") and parts[2] == "kB":
                mem[parts[0]] = int(parts[1])
        total, available = mem["MemTotal:"], mem["MemAvailable:"]
        if total > 0 and 0 <= available <= total:
            stats.update(ram_total_mib=round(total / 1024, 1), ram_used_mib=round((total - available) / 1024, 1))
    except (OSError, ValueError, KeyError):
        pass
    return stats


def valid_soc(value):
    return value if type(value) in (int, float) and 0 <= value <= 100 else None


def pi_metrics(pi):
    """Use the memory total at sampling time, including before a Pi replacement."""
    out = {}
    cpu = pi.get("cpu_pct")
    if type(cpu) in (float, int) and 0 <= cpu <= 100:
        out["pi_cpu_pct"] = cpu
    used, total = pi.get("ram_used_mib"), pi.get("ram_total_mib")
    if (type(used) in (float, int) and type(total) in (float, int)
            and 0 <= used <= total and 0 < total < math.inf):
        out["pi_ram_pct"] = round(100 * used / total, 2)
    # vcgencmd returns text. Keep the original diagnostics value even if parsing fails.
    temp = pi.get("temp_c")
    if type(temp) in (str, int, float):
        try:
            temp = float(temp)
        except (ValueError, OverflowError):
            pass
        else:
            if math.isfinite(temp):
                out["pi_temp_c"] = temp
    return out


def bluetooth_capacity(cfg):
    """Explicit usable Wh for the entire unit. Never infer capacity from old RS485 records."""
    wh = cfg.get("ble", {}).get("capacity_wh")
    return wh if type(wh) in (int, float) and 0 < wh <= 1_000_000 else None


def validate_hardware(cfg):
    """An absent reader is intentional. A failed configured reader never changes modes."""
    armed = any(cfg.get(k, {}).get("armed") is True for k in ("shutdown", "ac_control"))
    if cfg.get("monitor_only") is True and armed:
        raise ValueError("Monitoring-only installations must stay disarmed")
    for key in ("rs485", "ble", "epaper"):
        part = cfg.get(key, {})
        if not isinstance(part, dict) or type(part.get("enabled", True)) is not bool:
            raise ValueError(f"{key}.enabled must be a boolean")
    # Existing installations bundle the frame renderer alongside the node.
    # A minimal install without the renderer should not advertise its frame route.
    cfg.setdefault("epaper", {}).setdefault("enabled", (_HERE / "epaper" / "dash.py").is_file())
    if "ble" not in cfg:
        raise ValueError("Configure Bluetooth or explicitly disable it with RS485")
    if cfg.get("rs485", {}).get("enabled", "rs485" in cfg):
        return
    if not cfg.get("ble", {}).get("enabled", True):
        raise ValueError("Bluetooth is required without RS485")
    threshold = cfg.get("thresholds", {})
    margin = threshold.get("soc_fallback_margin_pct", SOC_MARGIN_PCT)
    if type(margin) not in (int, float) or not 0 < margin < 100:
        raise ValueError("Bluetooth-only operation requires a positive charge margin below 100%")
    if armed:
        reserve = threshold.get("reserve_wh")
        if (cfg["ble"].get("accept_reported_soc") is not True or not bluetooth_capacity(cfg)
                or type(reserve) not in (int, float)
                or not 0 < reserve < bluetooth_capacity(cfg) * (1 - margin / 100)):
            raise ValueError("Bluetooth-only automation requires acknowledgement, capacity and a usable reserve")


def now_iso():
    return datetime.now().isoformat(timespec="seconds")


def sh(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout.strip()
    except Exception:
        return ""


def local_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "?"


class State:
    def __init__(self, cfg, store):
        self.cfg, self.store = cfg, store
        if cfg.get("practice_file"):
            import practice
            self.practice_revision = None
            practice.refresh(cfg, startup=True)
        self.rs_enabled = cfg.get("rs485", {}).get("enabled", "rs485" in cfg) is True
        self.lock = threading.Lock()
        # Only standalone monitors can switch readers while running.
        self.reader_lock = threading.RLock() if cfg.get("monitor_only") is True else nullcontext()
        self.packs = {}            # addr -> latest decoded RS485 record (+ "t")
        self.bms = {}              # per-address observations for this adapter only
        self.ble = {}              # latest BLE fields
        self.ble_t = None
        self.rs485_t = None
        self.ble_m = None          # monotonic twins: freshness never trusts the wall clock (Audit 2026-12-21)
        self.rs485_m = None
        self.grid_cand = (None, 0)  # (reading, how many reads in a row) not yet taken as the grid state
        self.tick_m = None         # monotonic time the last safety tick finished
        self.event_errors = 0
        self.readers = {}
        self.grid_present = None
        self.outage = None         # dict while on battery
        self.recovering = None     # dict while the spread settles after an outage
        self.flags = {"rs485_silent": False, "ble_stale": False}
        self.samples = []
        self.cell_sums = {}        # pack -> [count, [sum per cell]] for this minute
        self.minute = None
        self.pi = {}
        self.started = time.time()
        self.charge = None         # ChargeCounter, set by main
        self.shutdown = None       # Shutdown, set by main
        self.nut = None            # NutServer, set by main (None when nut.enabled is false)
        self.rundown = None
        self.charging = None       # dict while charging: since, kind (float / after_outage / unknown), source (own / other)
        self.chg_cand = None       # (state, since, first estimate) of a charging change still being held
        self.grid_back_t = None    # when the grid last came back (for after-outage vs float)
        self.float_level = 0       # 0, 70 or 60: the float-overdue level last logged

    # ---- inputs
    def on_record(self, src, rec):
        ts = now_iso()
        with self.lock:
            if src == "rs485":
                rec["t"], rec["m"] = time.time(), monotonic()
                self.bms[rec["addr"]] = observe_bms(self.bms.get(rec["addr"]), rec)
                self.packs[rec["addr"]] = rec
                self.rs485_t, self.rs485_m = rec["t"], rec["m"]
                if self.charge and rec.get("cells") and rec.get("cur_a") is not None:
                    self.charge.feed(rec["name"], rec["t"], rec["cur_a"], rec["cells"], rec["m"])
            else:
                self.ble = rec
                self.ble_t, self.ble_m = time.time(), monotonic()
            test = self.rundown
            if test and test.active:
                try:
                    if self.unit_clients() or self.shutdown.armed_nut or self.shutdown.armed_ac:
                        test.fail("A client connected or control settings changed.")
                    elif src == "rs485":
                        test.pack(rec["m"], rec)
                    else:
                        output = rec.get("ac_data_output_hm") or {}
                        test.bluetooth(self.ble_m, self.grid(), ble_switches.confirmed(rec),
                                       output.get("ac_output_power"))
                except Exception:
                    test.fail("Invalid calibration reading. Restore utility and check the connections.")
        try:
            self.store.raw(src, rec, ts)
        except Exception as e:   # logging must never stop the readers (Audit 2026-12-21)
            self._log_fail("raw log", e)
        if src == "ble":
            if self.shutdown and self.grid() is not True:
                self.shutdown.interrupt_grid()
            with self.reader_lock:
                self._check_grid()
                self._check_charge()

    def on_event(self, etype, detail):
        """Best effort: a full disk or a locked database must never break the safety logic that logs the event."""
        try:
            self.store.add_event(now_iso(), etype, detail)
        except Exception as e:
            self._log_fail(f"event {etype}", e)

    def _log_fail(self, what, e):
        self.event_errors += 1
        if self.event_errors in (1, 10) or self.event_errors % 1000 == 0:
            print(f"{now_iso()} {self.cfg.get('unit', {}).get('id', '')}: {what} not stored ({self.event_errors} so far): {e!r}", flush=True)

    @staticmethod
    def age(m):
        """Seconds since a monotonic stamp (None = never)."""
        return monotonic() - m if m is not None else None

    def fresh(self, m, lim):
        return m is not None and monotonic() - m < lim

    def pack_fresh(self, p):
        return p.get("m") is not None and monotonic() - p["m"] <= RS485_STALE_S

    # ---- derived
    def ordered_packs(self):
        names = self.cfg.get("rs485", {}).get("names", {})
        order = [k.upper() for k in names]
        return [self.packs[a] for a in order if a in self.packs] + \
               [p for a, p in sorted(self.packs.items()) if a not in order]

    def batt_v(self):
        host = self.cfg.get("rs485", {}).get("host_addr", "FF").upper()
        p = self.packs.get(host)
        if p and "pack_mv" in p and self.pack_fresh(p):
            return p["pack_mv"] / 1000, "rs485"
        hv = (self.ble.get("host_packet_data_jdb") or {}).get("host_packet_voltage")
        if self.fresh(self.ble_m, BLE_STALE_S) and type(hv) in (int, float) and hv > 0 and math.isfinite(hv):
            return round(hv, 3), "ble"
        return None, None

    def grid(self):
        """Grid present: device_status 1 (on grid, any SoC) or input watts > 0.
        With no load and a full battery the input reads 0 W on grid, so
        input watts alone is not enough (seen 2026-12-14)."""
        if not self.ble:
            return None
        ds = self.ble.get("device_status_hm")
        inw = self.ble.get("total_input_power") or 0
        return ds == 1 or inw > 0

    def ac_conflict(self):
        with self.lock:
            return self.fresh(self.ble_m, BLE_STALE_S) and ble_switches.conflict(self.ble)

    def latest_grid(self):
        """A single read may veto a cut, but cannot establish an outage."""
        with self.lock:
            return self.grid() if self.fresh(self.ble_m, BLE_STALE_S) else None

    def grid_live(self):
        """Require agreement of the latest raw sample and confirmed grid in either direction."""
        with self.lock:
            if not self.fresh(self.ble_m, BLE_STALE_S):
                return None
            raw = self.grid()
            return raw if raw is self.grid_present else None

    def _check_grid(self):
        g = self.grid()
        if g is None:
            return
        if g == self.grid_present:
            self.grid_cand = (None, 0)
        else:
            # a change needs GRID_CONFIRM reads in a row (Audit 2026-12-21: one odd read must not start an outage)
            n = self.grid_cand[1] + 1 if self.grid_cand[0] == g else 1
            self.grid_cand = (g, n)
            if n < GRID_CONFIRM:
                g = self.grid_present      # not confirmed yet: carry on with what we had
                if g is None:
                    return
            else:
                self.grid_cand = (None, 0)
        prev, self.grid_present = self.grid_present, g
        bv, _ = self.batt_v()
        cmin = self.cell_min()
        sp = self.pack_spreads()
        if prev is None and g is False and not self.outage:
            # started (or restarted) while on battery: carry on the outage from its grid_lost event if no
            # grid_back came after it, so a node restart never ends or loses an outage; else start one now
            last = self.store.events(types=["grid_lost", "grid_back"], limit=1)
            ev = last[0] if last and last[0]["type"] == "grid_lost" else None
            since = None
            if ev:
                try:
                    since = datetime.fromisoformat(ev["ts"]).timestamp()
                except (ValueError, TypeError):
                    ev = None
            base = (ev or {}).get("spread") or dict(sp)
            mins = [x for x in ((ev or {}).get("batt_v"), bv) if x]
            cmins = [x for x in ((ev or {}).get("cell_min"), cmin) if x]
            self.outage = {"since": since or time.time(), "since_iso": ev["ts"] if ev else now_iso(),
                           "min_v": min(mins) if mins else None, "min_cell": min(cmins) if cmins else None,
                           "spread_base": dict(base), "spread_peak": {n: max(v, sp.get(n, 0)) for n, v in base.items()}}
            self.recovering = None
            if not ev:
                self.on_event("grid_lost", {"batt_v": bv, "cell_min": cmin, "spread": sp, "at_start": True})
        elif prev is True and g is False:
            self.outage = {"since": time.time(), "since_iso": now_iso(), "min_v": bv, "min_cell": cmin,
                           "spread_base": dict(sp), "spread_peak": dict(sp)}
            self.recovering = None
            self.on_event("grid_lost", {"batt_v": bv, "cell_min": cmin, "spread": sp})
        elif prev is False and g is True and self.outage:
            o = self.outage
            self.on_event("grid_back", {"seconds": round(time.time() - o["since"]), "since": o["since_iso"],
                                        "min_v": o["min_v"], "min_cell": o["min_cell"],
                                        "spread_base": o["spread_base"], "spread_peak": o["spread_peak"]})
            # watch the spread settle back to where it was before the outage
            self.recovering = {"t": time.time(), "base": o["spread_base"], "peak": o["spread_peak"]}
            self.grid_back_t = time.time()
            self.outage = None
        rc = getattr(self, "recovering", None)
        if rc and sp:
            back = all(sp.get(n, 0) <= b + 1 for n, b in rc["base"].items())
            waited = time.time() - rc["t"]
            if back or waited > 6 * 3600:
                self.on_event("spread_recovered", {"seconds": round(waited), "recovered": back,
                                                   "base": rc["base"], "peak": rc["peak"], "now": sp})
                self.recovering = None
        if self.outage:
            for n, v in sp.items():
                if v > self.outage["spread_peak"].get(n, -1):
                    self.outage["spread_peak"][n] = v
            if bv and (self.outage["min_v"] is None or bv < self.outage["min_v"]):
                self.outage["min_v"] = bv
            if cmin and (self.outage["min_cell"] is None or cmin < self.outage["min_cell"]):
                self.outage["min_cell"] = cmin

    # ---- charging: float recharges vs after-outage recharges, own charger vs charged from outside
    def pack_current(self):
        """Summed RS485 pack current (A, positive = discharge), or None without fresh RS485."""
        ps = [p for p in self.packs.values() if p.get("cur_a") is not None and self.pack_fresh(p)]
        return round(sum(p["cur_a"] for p in ps), 2) if ps else None

    def is_charging(self):
        cur = self.pack_current()
        if cur is not None:
            return cur <= -(CHG_END_A if self.charging else CHG_A)
        return self.charger_w() > OWN_W if self.grid_present else None

    def charger_w(self):
        """Watts this unit's own charger takes: input minus output. In UPS mode the input also carries the
        passthrough load (400 W of equipment = 400 W in), so input alone doesn't say it's charging (user, 2026-12-15)."""
        return (self.ble.get("total_input_power") or 0) - (self.ble.get("total_output_power") or 0)

    def _charge_estimate(self):
        est = (self._charge_status() or {}).get("total_pct")
        return round(est, 1) if isinstance(est, (int, float)) else None

    def charge_snapshot(self):
        bv, _ = self.batt_v()
        return {"soc": valid_soc(self.ble.get("battery_percentage")), "est": self._charge_estimate(),
                "cell_min": self.cell_min(), "batt_v": bv, "in_w": self.ble.get("total_input_power"),
                "out_w": self.ble.get("total_output_power"), "charger_w": self.charger_w(), "cur_a": self.pack_current()}

    def _check_charge(self):
        c = self.is_charging()
        if c is None:
            self.chg_cand = None
            return
        now = time.time()
        if c != bool(self.charging):
            if not self.chg_cand or self.chg_cand[0] != c:
                # Keep the estimate from the first observation, before the confirmation hold.
                self.chg_cand = (c, now, self._charge_estimate() if c else None)
            if now - self.chg_cand[1] < CHG_HOLD_S:
                return  # not held long enough yet
        else:
            self.chg_cand = None
        snap = self.charge_snapshot()
        if c and not self.charging:
            own = snap["charger_w"] > OWN_W
            prev = self.store.events(types=["charge_start", "charge_end"], limit=1)
            if prev and prev[0]["type"] == "charge_start" and now - self.started < 300:
                # node restarted mid-charge: carry on the charge already logged
                e = prev[0]
                e["ts"] = e.get("since") or e["ts"]  # the real start (logged since 2026-12-15 21:50), else the log time
                try:
                    since = datetime.fromisoformat(e["ts"]).timestamp()
                except (ValueError, TypeError):
                    since = now
                self.charging = {"since": since, "since_iso": e["ts"], "kind": e.get("kind", "unknown"),
                                 "source": e.get("source", "own" if own else "other"), "start": {k: e.get(k) for k in ("soc", "est", "cell_min", "batt_v")}}
                self.chg_cand = None
                return
            if self.grid_back_t and (self.chg_cand[1] if self.chg_cand else now) - self.grid_back_t <= AFTER_OUTAGE_S:
                kind = "after_outage"
            elif now - self.started < 300:
                kind = "unknown"  # already charging when the node started: can't tell why
            else:
                kind = "float"
            _, since, first_est = self.chg_cand
            self.chg_cand = None
            self.charging = {"since": since, "since_iso": datetime.fromtimestamp(since).isoformat(timespec="seconds"), "kind": kind, "source": "own" if own else "other",
                             "start": {k: snap[k] for k in ("soc", "est", "cell_min", "batt_v")}}
            # source 'other' = the packs charge but input isn't above output (its own charger idle): on a bonded dual-unit
            # site that is the partner unit charging both through the cascade cable (noted, never alerted)
            self.on_event("charge_start", {"first_est": first_est, "kind": kind, "source": self.charging["source"], "since": self.charging["since_iso"], **snap})
            self.float_level = 0
        elif not c and self.charging:
            ch = self.charging
            end = self.chg_cand[1] if self.chg_cand else now
            self.chg_cand = None
            self.on_event("charge_end", {"kind": ch["kind"], "source": ch["source"], "seconds": round(end - ch["since"]),
                                         "since": ch["since_iso"], "grid": self.grid_present,
                                         **{f"start_{k}": v for k, v in ch["start"].items()}, **snap})
            self.charging = None
        if not self.charging and self.grid_present and not (self.grid_back_t and now - self.grid_back_t <= AFTER_OUTAGE_S):
            self._check_float(snap)  # (right after an outage the unit recharges to 100 % anyway: no float check)

    def _check_float(self, snap):
        """On grid, not charging, overall SoC well below where the float recharge should have started: log it."""
        fl = self.cfg.get("float", {})
        start, warn, crit = fl.get("start_pct", 90), fl.get("warn_pct", 70), fl.get("crit_pct", 60)
        soc = snap.get("soc")
        if not isinstance(soc, (int, float)):
            return
        if not self.float_level and time.time() - self.started < 300:
            # node restarted while overdue: carry on the level already logged (no second event)
            last = self.store.events(types=["float_overdue", "charge_start"], limit=1)
            if last and last[0]["type"] == "float_overdue":
                self.float_level = last[0].get("level") or 0
        lvl = crit if soc <= crit else warn if soc <= warn else 0
        if lvl and (not self.float_level or lvl < self.float_level):
            self.on_event("float_overdue", {"level": lvl, "start_pct": start, **snap})
            self.float_level = lvl
        elif not lvl and self.float_level and soc > warn + 2:
            self.float_level = 0

    # ---- shutdown plan: the Wh trigger points worked out from the thresholds (nothing acts on them yet)
    def plan(self, charge_st=None, load_w=None, soc=None):
        """soc: the unit's own SoC (Bluetooth), used only when the counted charge is unusable (a pack missing
        or silent): then left_wh = (soc - SOC_MARGIN_PCT) % of the full capacity, and left_src says so."""
        thr = self.cfg.get("thresholds", {})
        if not thr.get("reserve_wh"):
            return None
        nv = thr.get("nominal_v", 50.9)
        import practice
        out = practice.plan(thr, load_w, fixed=self.cfg.get("monitor_only") is True)
        points, cut = out["groups"], out["cut_wh"]
        full_w = (load_w if load_w else thr.get("full_load_w", 0)) / thr.get("full_load_eff", 0.9)
        cs = charge_st or {}
        packs = cs.get("packs") or {}
        if self.cfg.get("calibrated") or self.cfg.get("measured"):
            expected = (self.cfg.get("measured") or {}).get("packs") or self.cfg["charge"]["packs"]
            labels = self.cfg["rs485"].get("names", {}) if self.cfg.get("calibrated") else {}
            if set(packs) != {labels.get(a, a) for a in expected}:
                return out  # Never count an unexpected pack using a guessed Ah rating.
        full_ah = sum(p["cap_ah"] for p in packs.values())
        # Standalone practice uses the entered usable energy as a ceiling. Per-pack
        # ratings determine the relative charge. Leave legacy control models alone.
        usable = bluetooth_capacity(self.cfg) if self.cfg.get("monitor_only") is True else None
        if usable and self.rs_enabled and (self.cfg.get("charge") or {}).get("reported_wh"):
            # An unreviewed extra address must not inflate the saved energy budget.
            import practice
            usable = practice.usable_wh(self.cfg)
        if usable and full_ah and (self.cfg.get("measured") or not self.cfg.get("calibrated")):
            rated = isinstance((self.cfg.get("charge") or {}).get("capacity_ah"), dict)
            nv = min(usable / full_ah, nv if self.cfg.get("measured") or not rated else 51.2)
        if packs and cs.get("total_pct") is not None:
            left_ah = sum(p["pct"] / 100 * p["cap_ah"] for p in packs.values() if p.get("pct") is not None)
            out.update(left_wh=round(left_ah * nv), full_wh=round(full_ah * nv))
            out["left_src"] = "counted"
        elif valid_soc(soc) is not None:
            if self.rs_enabled:
                full_wh = full_ah * nv
            else:
                full_wh = bluetooth_capacity(self.cfg)
            margin = float(thr.get("soc_fallback_margin_pct", SOC_MARGIN_PCT))
            if full_wh and 0 <= margin < 100:
                out.update(left_wh=round(max(0.0, soc - margin) / 100 * full_wh),
                           full_wh=round(full_wh), left_src="unit_soc")
        if out.get("left_wh") is not None:
            first = max(g["wh"] for g in points) if points else cut   # the earliest stage = the most energy left
            out["to_first_wh"] = round(out["left_wh"] - first)
            out["to_first_h"] = round(max(0, out["left_wh"] - first) / full_w, 2) if full_w else None
        return out

    def pack_spreads(self):
        return {p["name"]: max(p["cells"]) - min(p["cells"]) for p in self.ordered_packs()
                if p.get("cells") and self.pack_fresh(p)}

    def cell_min(self, fresh_only=True):
        # fresh packs only by default (Neon QA 2026-12-21): a pack gone silent must not hold an old low cell forever
        cs = [c for p in self.packs.values() if not fresh_only or self.pack_fresh(p) for c in p.get("cells", [])]
        return min(cs) if cs else None

    # ---- periodic: link health, pi stats, minute history
    def tick(self):
        """Every 5 s. The safety step runs FIRST and on its own: history, Pi stats or a storage error can delay
        or fail without ever skipping it (Audit 2026-12-21)."""
        t = time.time()
        if self.shutdown:
            with self.lock:
                ble_ok = self.fresh(self.ble_m, BLE_STALE_S)
                plan = self.plan(self._charge_status(), self._load_on_battery(),
                                 self.ble.get("battery_percentage") if ble_ok else None)
                conflict = ble_ok and ble_switches.conflict(self.ble)
                ac = ble_switches.confirmed(self.ble) if ble_ok else None
                grid = self.grid_present if ble_ok and self.grid() is self.grid_present else None
                read_m = self.ble_m
                cell = self.cell_min(fresh_only=True)
            self.shutdown.tick(t, grid, plan, cell, ac, read_m=read_m, ac_conflict=conflict)
            if (self.cfg.get("practice_file") and not self.shutdown.armed_nut and not self.shutdown.hold
                    and grid is True and ac is True
                    and self.shutdown.phase()["phase"] == "normal"):
                import practice
                revision = practice.revision(self.cfg)
                if revision and revision != self.practice_revision:
                    with self.lock:
                        if (self.grid_present is True and self.grid() is True
                                and ble_switches.confirmed(self.ble) is True and self.fresh(self.ble_m, BLE_STALE_S)
                                and practice.refresh(self.cfg)):
                            self.practice_revision = revision
        self.tick_m = monotonic()
        try:
            self._housekeeping(t)
        except Exception as e:
            self._log_fail("history/link check", e)

    def _housekeeping(self, t):
        for key, last, lim, a, b in (("rs485_silent", self.rs485_m, RS485_STALE_S, "rs485_silent", "rs485_resumed"),
                                     ("ble_stale", self.ble_m, BLE_STALE_S, "ble_stale", "ble_resumed")):
            if key == "rs485_silent" and not self.rs_enabled:
                continue
            stale = not self.fresh(last, lim)
            if stale and not self.flags[key] and (last is not None or t - self.started > lim * 2):
                self.flags[key] = True
                self.on_event(a, {"seconds": lim})
            elif not stale and self.flags[key]:
                self.flags[key] = False
                self.on_event(b, {})
        if not self.pi or t - self.pi.get("_t", 0) > 30:
            du = shutil.disk_usage("/")
            up = float(open("/proc/uptime").read().split()[0])
            self.pi = {**pi_usage(self.pi.get("_cpu_ticks")), "_t": t, "host": socket.gethostname(), "ip": local_ip(),
                       "throttled": sh(["vcgencmd", "get_throttled"]).replace("throttled=", ""),
                       "temp_c": sh(["vcgencmd", "measure_temp"]).replace("temp=", "").replace("'C", ""),
                       "uptime_s": int(up), "disk_used_gb": round(du.used / 1e9, 1),
                       "disk_total_gb": round(du.total / 1e9, 1), "data_mb": self.store.size_mb()}
        self._sample()

    def _charge_status(self):
        """Every pack the unit has (charge.known(): configured or ever counted) plus any answering now, each with
        a fresh estimate; the total is None unless all of them have one (Audit 2026-12-21: after a restart with
        one pack answering, that pack alone must not count as the whole unit)."""
        if not self.charge:
            return None
        names = list(dict.fromkeys(self.charge.known() + [p["name"] for p in self.ordered_packs() if p.get("cells")]))
        return self.charge.status(names, monotonic())

    def safety(self):
        """What the safety logic can see right now (for the page, the dashboard and NUT)."""
        tick_age = self.age(self.tick_m)
        grid_known = self.fresh(self.ble_m, BLE_STALE_S) and self.grid_present is not None
        cs = self._charge_status() or {}
        battery_known = cs.get("total_pct") is not None or self.cell_min(fresh_only=True) is not None
        if not self.rs_enabled:
            battery_known = (self.fresh(self.ble_m, BLE_STALE_S)
                             and valid_soc(self.ble.get("battery_percentage")) is not None)
        nut_on = bool(self.cfg.get("nut", {}).get("enabled", False))
        nut = self.nut
        nut_ok = bool(nut and nut.serving()) if nut_on else None
        if not nut_on and self.shutdown and self.shutdown.armed_nut and self.shutdown.groups():
            nut_ok = False   # stages armed but no NUT server: nobody can be told (Astra round 3 M-D)
        storage_ok = not (self.shutdown and self.shutdown.save_error)
        return {"storage_ok": storage_ok, "grid_known": grid_known, "battery_known": battery_known, "nut_ok": nut_ok,
                "tick_age_s": round(tick_age, 1) if tick_age is not None else None,
                "ok": bool(storage_ok and grid_known and battery_known and nut_ok is not False and tick_age is not None and tick_age < TICK_STALE_S)}

    def _load_on_battery(self):
        ac = self.ble.get("ac_data_output_hm") or {}
        return ac.get("ac_output_power") if self.grid_present is False else None

    # ---- what each NUT entry (one per shutdown stage) shows
    def nut_view(self):
        with self.lock:
            fresh = self.fresh(self.ble_m, BLE_STALE_S)
            plan = self.plan(self._charge_status(), self._load_on_battery(),
                             self.ble.get("battery_percentage") if fresh else None) or {}
            ticking = self.fresh(self.tick_m, TICK_STALE_S)
            on_batt = bool(self.shutdown and self.shutdown.s.get("on_battery_since"))
            bv, _ = self.batt_v()
            ac = self.ble.get("ac_data_output_hm") or {}
            unit = self.cfg.get("unit", {})
            grid, charging = (self.grid_present if fresh else None), bool(self.charging)
            if grid is None and on_batt:
                grid = False   # Bluetooth lost during an outage: still on battery as far as we know
            est = (self._charge_status() or {}).get("total_pct")
            if not self.rs_enabled:
                est = valid_soc(self.ble.get("battery_percentage")) if fresh else None
                if not fresh:
                    ac, charging = {}, False
            skipped = (self.shutdown.s.get("skip") or {}).get("group") if self.shutdown and self.shutdown.skip_active() else None
        # a skipped stage goes down with the next one (Audit P1-24): its point and the full-load span move there
        gs = plan.get("groups") or []
        point = {x["name"]: x["wh"] for x in gs}
        if skipped and skipped in point:
            later = [x["wh"] for x in gs if x["wh"] is not None and point[skipped] is not None and x["wh"] < point[skipped]]
            if later:
                point[skipped] = max(later)
        out = {}
        for g in plan.get("groups") or [{"name": n.get("name"), "label": n.get("label"), "wh": None}
                                         for n in self.cfg.get("thresholds", {}).get("groups") or []]:
            told, armed = self.shutdown.nut_flags(g["name"]) if self.shutdown else (False, False)
            st = ["OL"] if grid else ["OB"] if grid is False else []
            if grid and charging:
                st.append("CHRG")
            if armed:
                st = ["FSD"] + st + ([] if grid else ["LB"])
            runtime = None
            if plan.get("left_wh") is not None and g.get("wh") is not None and plan.get("full_cells_w"):
                # full load down to the first stage's point, then the network-only load (hosts are down by then)
                first = max(v for v in point.values() if v is not None)
                wh = point.get(g["name"], g["wh"])
                left, full_w, net_w = plan["left_wh"], plan["full_cells_w"], plan.get("net_cells_w") or plan["full_cells_w"]
                hours = max(0, left - max(first, wh)) / full_w + max(0, min(left, first) - wh) / net_w
                runtime = 0 if armed else round(hours * 3600)
            v = {"device.mfr": "Pecron", "device.model": unit.get("model", ""), "device.type": "ups",
                 "ups.mfr": "Pecron", "ups.model": unit.get("model", ""), "ups.id": f"{unit.get('name', '')} · {g.get('label') or g['name']}",
                 "ups.status": " ".join(st), "ups.realpower": ac.get("ac_output_power"),
                 "battery.charge": round(est) if isinstance(est, (int, float)) else None,
                 "battery.runtime": runtime, "battery.voltage": round(bv, 2) if bv else None,
                 "output.voltage": ac.get("ac_output_voltage"), "output.frequency": ac.get("ac_output_hz"),
                 "driver.name": "pecron-node", "driver.version": NODE_VERSION["stamp"]}
            out[g["name"]] = {"desc": f"{unit.get('name', 'Pecron')}: {g.get('label') or g['name']} shutdown stage",
                              "vars": {k: val for k, val in v.items() if val is not None and val != ""},
                              # a latched FSD is ALWAYS served, whatever the data (Audit 2026-12-21); otherwise
                              # unknown grid or a stalled safety tick = ERR DATA-STALE
                              "stale": not armed and (grid is None or not ticking)}
        return out

    def _sample(self):
        s = self.snapshot_metrics()
        m = datetime.now().strftime("%Y-%m-%dT%H:%M")
        if self.minute and m != self.minute and self.samples:
            samples, cells = self.samples, self.minute_cells()
            self.samples = []        # cleared first: a failed write loses one minute, never grows the list (Neon QA)
            self.cell_sums = {}
            try:
                self.store.add_minute(self.minute + ":00", aggregate(samples, cells))
            except Exception as e:   # the charge save and prune below still run
                self._log_fail("minute history", e)
            if self.charge:
                try:
                    with self.lock:
                        self.charge.save()
                except OSError as e:
                    print(f"{now_iso()} charge save failed {e!r}", flush=True)
            if m.endswith(":00"):
                self.store.prune()
        self.minute = m
        if s:
            self.samples.append(s)
        for p in self.ordered_packs():
            if p.get("cells") and self.pack_fresh(p):
                c = self.cell_sums.setdefault(p["name"], [0, [0] * len(p["cells"])])
                if len(c[1]) == len(p["cells"]):
                    c[0] += 1
                    c[1] = [a + b for a, b in zip(c[1], p["cells"])]

    def minute_cells(self):
        # each cell's average over the minute (mV, 0.1 mV), so 1 mV rounding flips don't look like movement
        avg = {n: [round(x / c, 1) for x in sums] for n, (c, sums) in self.cell_sums.items() if c}
        return avg or self.packs_cells()

    def packs_cells(self):
        return {p["name"]: p.get("cells") for p in self.ordered_packs() if p.get("cells")}

    def snapshot_metrics(self):
        bv, _ = self.batt_v()
        out = pi_metrics(self.pi)
        if bv is not None:
            out["batt_v"] = bv
        cs = [c for p in self.packs.values() if self.pack_fresh(p) for c in p.get("cells", [])]
        if cs:
            out.update(cell_min=min(cs) / 1000, cell_max=max(cs) / 1000, spread_mv=max(cs) - min(cs))
        for p in self.ordered_packs():
            if "pack_mv" not in p or not self.pack_fresh(p):
                continue
            n = p["name"]
            out[f"{n}.v"] = p["pack_mv"] / 1000
            out[f"{n}.a"] = p["cur_a"]
            out[f"{n}.t"] = max(p["temps_c"])
            out[f"{n}.soc"] = p["soc"]
            out[f"{n}.spread"] = max(p["cells"]) - min(p["cells"])
            if self.charge and self.charge.pct(n) is not None:
                out[f"{n}.est"] = round(self.charge.pct(n), 2)
        if self.charge:
            tot = self._charge_status()["total_pct"]
            if tot is not None:
                out["est_pct"] = tot
        if self.ble and self.fresh(self.ble_m, BLE_STALE_S):
            ac = self.ble.get("ac_data_output_hm") or {}
            out.update(load_w=ac.get("ac_output_power", 0), in_w=self.ble.get("total_input_power", 0),
                       out_w=self.ble.get("total_output_power", 0), soc_ble=valid_soc(self.ble.get("battery_percentage")),
                       inv_t=self.ble.get("inverter_temp"), grid=1 if self.grid() else 0)
        return out

    # ---- full status for the API
    def unit_clients(self, unit=None):
        """Logged-in NUT clients for this unit and its aliases at the selected identity revision."""
        if not self.nut:
            return {}
        if unit is None:
            unit = self.cfg.get("unit", {})
        prefixes = tuple(f"{c}-".upper() for c in [unit.get("short_code", unit.get("id")),
                                                   *unit.get("nut_aliases", [])])
        return {k: v for k, v in self.nut.client_list().items() if k.upper().startswith(prefixes)}

    def status(self):
        with self.reader_lock:
            status = self._status()
            if getattr(self, "protection", None):
                status["protection"] = self.protection.view(status)
                status["capabilities"]["manual_ac"] = status["protection"]["manual"]
            return status

    def _status(self):
        t = time.time()
        charging, outage = self.charging, self.outage   # the Bluetooth thread may clear them meanwhile (Neon QA)
        bv, src = self.batt_v()
        packs = []
        ble_packs = [p for p in self.ble.get("charging_pack_data_jdb") or []
                     if isinstance(p, dict) and "charging_pack_voltage" in p]
        hostb = self.ble.get("host_packet_data_jdb") or {}
        for p in self.ordered_packs():
            d = {k: p.get(k) for k in ("addr", "name", "cells", "pack_mv", "temps_c", "cur_raw", "cur_a", "soc", "tail", "raw")}
            d["age_s"] = round(self.age(p.get("m")), 1) if p.get("m") is not None else None
            observation = self.bms.get(p.get("addr"))
            if observation and observation["at"] == p.get("m") and self.pack_fresh(p):
                d["bms"] = observation["report"]
            d["est_pct"] = round(self.charge.pct(p["name"]), 1) if self.charge and self.charge.pct(p["name"]) is not None else None
            packs.append(d)
        cs = [(p["name"], i, c) for p in self.ordered_packs() if self.pack_fresh(p) for i, c in enumerate(p.get("cells", []))]
        low = min(cs, key=lambda x: x[2]) if cs else None
        # Meter, switch and freshness must refer to the same read.
        with self.lock:
            sample, sample_m = self.ble, self.ble_m
        ac = sample.get("ac_data_output_hm") or {}
        rs, bl = self.readers.get("rs485"), self.readers.get("ble")
        nut = self.nut
        last = self.store.events(types=["grid_back"], limit=1)
        thr = self.cfg.get("thresholds", {})
        ble_ok = self.fresh(sample_m, BLE_STALE_S)
        mode = "on_battery" if ble_ok and self.grid_present is False else "normal"
        charge_st = self._charge_status()
        load_now = self._load_on_battery()
        rs_age, bl_age = self.age(self.rs485_m), self.age(sample_m)
        unit = self.cfg.get("unit", {})
        return {
            "site": self.cfg["site"], "unit": dict(unit, capacity_wh=bluetooth_capacity(self.cfg)),
            "time": now_iso(), "mode": mode,
            "capabilities": {"rs485": self.rs_enabled, "epaper": self.cfg.get("epaper", {}).get("enabled", True),
                             "manual_ac": self.cfg.get("monitor_only") is not True},
            # present = None when Bluetooth is stale: a cached "present" must not look like a live reading
            "grid": {"present": self.grid_present if ble_ok else None, "last_known": self.grid_present,
                     "ups_mode": self.ble.get("ups_status_hm") if ble_ok and self.grid_present is True else None,
                     "device_status": self.ble.get("device_status_hm")},
            "battery": {"v": bv, "source": src,
                        "soc_ble": valid_soc(self.ble.get("battery_percentage")) if ble_ok else None,
                        "cell_min": low[2] if low else None, "cell_max": max(c for *_, c in cs) if cs else None,
                        "low": {"pack": low[0], "cell": low[1] + 1} if low else None,
                        "ble_host": hostb, "ble_packs": ble_packs,
                        "charge": charge_st},
            "power": {"load_w": ac.get("ac_output_power"), "ac_v": ac.get("ac_output_voltage"),
                      "ac_hz": ac.get("ac_output_hz"), "ac_pf": ac.get("ac_output_pf"),
                      "in_w": self.ble.get("total_input_power"), "out_w": self.ble.get("total_output_power"),
                      "dc_out_w": (sample.get("dc_data_output_hm") or {}).get("dc_output_power"),
                      "remain_min": self.ble.get("remain_time"), "remain_charge_min": self.ble.get("remain_charging_time")},
            "temps": {"inverter": self.ble.get("inverter_temp"), "battery": self.ble.get("battery_temp")},
            # None when Bluetooth is stale: a cached switch must never confirm an AC recovery (Astra round 3 M-H)
            "switches": {"ac": ble_switches.confirmed(sample) if ble_ok else None,
                         "dc": ble_switches.confirmed(sample, "dc") if ble_ok else None,
                         "ac_conflict": ble_ok and ble_switches.conflict(sample),
                         "dc_conflict": ble_ok and ble_switches.conflict(sample, "dc"),
                         "ac_last": ble_switches.confirmed(sample)},
            "packs": packs,
            "charging": ({"since": charging["since_iso"], "seconds": round(t - charging["since"]),
                          "kind": charging["kind"], "source": charging["source"], "start": charging["start"]}
                         if charging else None),
            "pack_current_a": self.pack_current(),
            "last_charge": (self.store.events(types=["charge_end"], limit=1) or [None])[0],
            "float": {"start_pct": self.cfg.get("float", {}).get("start_pct", 90), "warn_pct": self.cfg.get("float", {}).get("warn_pct", 70),
                      "crit_pct": self.cfg.get("float", {}).get("crit_pct", 60), "overdue_level": self.float_level or None},
            "outage": ({"since": outage["since_iso"], "seconds": round(t - outage["since"]),
                        "min_v": outage["min_v"], "min_cell": outage["min_cell"],
                        "spread_peak": outage["spread_peak"]} if outage else None),
            "last_outage": last[0] if last else None,
            "thresholds": thr,
            "plan": self.plan(charge_st, load_now, self.ble.get("battery_percentage") if ble_ok else None),
            "safety": self.safety(),
            "shutdown": self.shutdown.status() if self.shutdown else None,
            "ac_job": self.acjobs.view(self.cfg["unit"]["id"]) if getattr(self, "acjobs", None) else None,
            "links": {
                "rs485": {"age_s": round(rs_age, 1) if rs_age is not None else None,
                          "generation": (self.cfg.get("rs485") or {}).get("generation"),
                          "counted": sorted(self.charge.packs) if self.charge else [],
                          "ok": self.fresh(self.rs485_m, RS485_STALE_S),
                          **({k: v for k, v in rs.stats.items() if k not in ("polled", "answered")} if rs else {}),
                          "polled": sorted(rs.stats["polled"]) if rs else [],
                          "answered": sorted(rs.stats["answered"]) if rs else []},
                "ble": {"age_s": round(bl_age, 1) if bl_age is not None else None,
                        "ok": ble_ok,
                        **(dict(bl.stats, session_s=round(t - bl.stats["session_since"]) if bl.stats["session_since"] else None) if bl else {})},
                "nut": ({"enabled": True, "port": self.cfg.get("nut", {}).get("port", 3493),
                         "clients": self.unit_clients(unit),
                         **nut.stats} if nut else {"enabled": False}),
            },
            "pi": {k: v for k, v in self.pi.items() if not k.startswith("_")},
            "ble_fields": sample,
            "node": {"uptime_s": round(t - self.started), "version": NODE_VERSION["stamp"], "page": PAGE_VERSION.current()},
        }


def aggregate(samples, cells):
    keys = {k for s in samples for k in s}
    out = {}
    for k in sorted(keys):
        vals = [s[k] for s in samples if k in s and isinstance(s[k], (int, float))]
        if not vals:
            continue
        out[k] = [round(sum(vals) / len(vals), 4), min(vals), max(vals)]
    out["cells"] = cells
    out["n"] = len(samples)
    return out
