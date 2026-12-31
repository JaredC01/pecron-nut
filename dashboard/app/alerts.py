"""Alert engine: watches every site's live status and sends Pushover and email alerts.

Per site, two kinds of incident:
  battery  the grid has been out longer than the site's "alert after" (60 s by default)
  node     the dashboard has had no data from the site's node for 5 minutes
Flow: alert (Pushover emergency + email) -> Pushover repeats until acknowledged, email reminder every N min
-> acknowledged (dashboard button or Pushover app; stops repeats for everyone, "acknowledged by" goes out)
-> grid back / node back (summary). A maintenance mute holds pushes and emails; the page still shows all.
Short outages (under "alert after") send nothing and leave no incident; the node's own event log keeps them.
Round 3 (2026-12-21, previews A and B approved by the user):
  safety     the node can't run the shutdown sequence safely (grid or charge unknown, NUT server down, safety
             check stopped): amber + one normal push/email after 5 min on grid; emergency while on battery
  acrestore  the automatic AC restore failed (switch still reads OFF): emergency, also during a mute
  accut      the automatic AC cut (reserve, or the AC cycle after grid return) failed: emergency, also during a mute
"""

import secrets
import threading
import time
from types import SimpleNamespace
from collections import deque
from datetime import date, datetime

import channels
import mailer
import pushover
import tsinfo

NODE_SILENT_S = 300      # node incident alerts after this long without data
NODE_PENDING_S = 30      # ...and shows on the page (amber) after this long, so a missed poll shows nothing
PO_EXPIRE_S = 10800      # Pushover keeps repeating an emergency for at most 3 h; then a fresh one goes out
PO_BACKOFF = (30, 60, 120, 240, 300)
PO_REJECT_S = 900
RECEIPT_POLL_S = 60
QUOTA_CHECK_S = 6 * 3600  # Pushover monthly count lookup (every push also updates it)
TICK_S = 5
SAFETY_WARN_S = 300      # shutdown protection blind this long on grid: one normal push + email (user, 2026-12-21)
SAFETY_CRIT_S = 60       # ...on battery: emergency after this (a Bluetooth reconnect after a node restart takes ~30 s)


def dur(s):
    s = int(max(0, s))
    if s < 60:
        return f"{s} s"
    m = s // 60
    if m < 60:
        return f"{m} min"
    return f"{m // 60} h {m % 60} min" if m % 60 else f"{m // 60} h"


def clock(t):
    return datetime.fromtimestamp(t).strftime("%H:%M:%S")


def hm(t):
    return datetime.fromtimestamp(t).strftime("%H:%M")


def pack_order(p):
    address = str(p.get("addr") or p.get("name")).upper()
    if address in ("FF", "HOST"):
        return -1
    if len(address) == 2 and all(c in "0123456789ABCDEF" for c in address):
        return int(address, 16)
    if address.startswith("EB ") and len(address) <= 6 and address[3:].isdecimal() and int(address[3:]) < 255:
        return int(address[3:])
    return 256


def pack_label(name, addr=None):
    """FF always displays as HOST. Keep explicit expansion labels."""
    name = name or addr or "Pack"
    address = str(addr or name).upper()
    if address in ("FF", "HOST"):
        return "HOST"
    if str(name).upper() == address and len(address) == 2 and all(c in "0123456789ABCDEF" for c in address):
        return f"EB {int(address, 16)}"
    return name


def cell_location(st):
    low = (st.get("battery") or {}).get("low") or {}
    name = low.get("pack")
    if name:
        addr = next((p.get("addr") for p in st.get("packs") or [] if p.get("name") == name), None)
        return f"{pack_label(name, addr)} #{low.get('cell')}"


def snapshot(st):
    """The numbers alerts quote, from a node status."""
    b, pw = st.get("battery") or {}, st.get("power") or {}
    return {"est": (b.get("charge") or {}).get("total_pct"), "soc": b.get("soc_ble"),
            "capabilities": st.get("capabilities"),
            "protection": {"armed": st["protection"].get("armed")} if st.get("protection") else None,
            "load_w": pw.get("load_w"), "remain_min": pw.get("remain_min"),
            "cell_mv": b.get("cell_min"), "cell_at": cell_location(st)}


def float_snapshot(st):
    """The numbers float-recharge alerts quote: overall SoC (the average of all packs), each pack's, lowest cell."""
    b, pw = st.get("battery") or {}, st.get("power") or {}
    packs = [(pack_label(p.get("name"), p.get("addr")), p["soc"])
             for p in sorted(st.get("packs") or [], key=pack_order) if p.get("soc") is not None]
    lc = st.get("last_charge") or {}
    return {"soc": b.get("soc_ble"), "packs": packs, "cell_mv": b.get("cell_min"),
            "capabilities": st.get("capabilities"),
            "cell_at": cell_location(st),
            "in_w": pw.get("in_w"), "out_w": pw.get("out_w"),
            "last_charge_ts": lc.get("ts"), "last_charge_soc": lc.get("soc")}


def site_view(p, now, max_age=60):
    """One status-like view of a site with several units (one grid feed): grid present only when every fresh
    unit says so, gone when any unit says it's gone; the outage is the longest one. "_units" keeps each
    fresh unit's (id, name, status)."""
    fresh = [u for u in p.units if u.reachable and u.status and u.status_t and now - u.status_t < max_age]
    pres = [(u.status.get("grid") or {}).get("present") for u in fresh]
    # Audit 2026-12-21: a unit that went silent (or a Pi that never listed its units) makes "present" unknown,
    # so an outage on that unit can't be closed by the others' readings
    complete = len(fresh) == len(p.units) and not any(not n.units for n in getattr(p, "nodes", []))
    present = False if False in pres else True if complete and pres and all(x is True for x in pres) else None
    outs = [u.status.get("outage") for u in fresh if u.status.get("outage")]
    out = min(outs, key=lambda o: o.get("since") or "9") if outs else None
    return {"grid": {"present": present}, "outage": out,
            "_units": [(u.id, (u.status.get("unit") or {}).get("name") or u.meta.get("name"), u.status) for u in fresh]}


def safety_missing(sf):
    """What the node's safety block says is missing, in words."""
    out = []
    if not sf.get("grid_known"):
        out.append("grid unknown (Bluetooth stale)")
    if not sf.get("battery_known"):
        out.append("charge left unknown")
    if sf.get("storage_ok") is False:
        out.append("shutdown state cannot be saved")
    if sf.get("nut_ok") is False:
        out.append("NUT server not running")
    age = sf.get("tick_age_s")
    if not out:
        out.append("the node's safety check stopped" + (f" ({age:.0f} s ago)" if isinstance(age, (int, float)) else ""))
    return out


def bluetooth_only(x):
    return (x.get("capabilities") or {}).get("rs485") is False


def monitor_only(x):
    if x.get("protection"):
        return x["protection"].get("armed") is not True
    return (x.get("capabilities") or {}).get("manual_ac") is False


def charge_value(x):
    return x.get("soc" if bluetooth_only(x) else "est")


def charge_source(x):
    return "reported" if bluetooth_only(x) else "estimated"


def charge_text(x):
    value = charge_value(x)
    return f"{fmt_pct(value)} {charge_source(x)}" if value is not None else "charge unavailable"


def cell_line(x):
    if bluetooth_only(x):
        return ""
    at = f" ({x['cell_at']})" if x.get("cell_at") else ""
    return f"Lowest cell:      {fmt_cell(x.get('cell_mv'))}{at}\n"


def unit_summary(x):
    cell = "" if bluetooth_only(x) else f" · lowest cell {fmt_cell(x.get('cell_mv'))}"
    return f"{charge_text(x)} · {fmt_w(x.get('load_w'))}{cell}"


def display_code(unit):
    """The most recent reading wins, with inventory as fallback for a silent unit."""
    return (((unit.status or {}).get("unit") or {}).get("short_code")
            or (getattr(unit, "meta", None) or {}).get("short_code") or unit.id)


def unit_lines(units):
    """Email lines with each unit's numbers (multi-unit sites)."""
    out = ""
    for uid, x in units.items():
        at = f" ({x['cell_at']})" if x.get("cell_at") and not bluetooth_only(x) else ""
        code = x.get("short_code") or uid
        out += f"  {code + (' · ' + x['name'] if x.get('name') else ''):<24}{unit_summary(x)}{at}\n"
    return out


def fmt_pct(x):
    return f"{x:.0f} %" if isinstance(x, (int, float)) else "–"


def fmt_cell(mv):
    return f"{mv / 1000:.3f} V" if isinstance(mv, (int, float)) else "–"


def fmt_w(w):
    return f"{w:,.0f} W" if isinstance(w, (int, float)) else "–"


class Engine(threading.Thread):
    def __init__(self, db, sites, pollers, data_dir, public_url, stop):
        super().__init__(daemon=True, name="alerts")
        self.db, self.sites, self.pollers, self.data, self.stop = db, sites, pollers, data_dir, stop
        self.public_url = (public_url or "").rstrip("/")
        # Each dashboard owns its links, even when it also monitors another Pi.
        row = db.q("SELECT v FROM meta WHERE k='alert_links'", one=True)
        value = row[0] if row else "auto"
        self.link_choice = value if value in ("auto", "off") else self._safe_origin(value) or "off"
        self.delegated = lambda: False
        self.lock = threading.RLock()
        self.silent_since = {}
        self.started = time.time()
        self.errors = deque(maxlen=30)   # failed sends: {t, channel, site, text}
        self.last_ok = {}                # channel -> time of the last successful send (survives restarts via the audit log)
        for ch in ("email", "pushover", "webhook"):
            r = db.q("SELECT ts FROM audit WHERE action = 'alert_sent' AND detail LIKE ? AND id > "
                     "(SELECT coalesce(max(id),0) FROM audit WHERE action = 'notification_changed' AND detail LIKE ?) "
                     "ORDER BY id DESC LIMIT 1", (f'%"channel": "{ch}"%',)*2, one=True)
            if r:
                try:
                    self.last_ok[ch] = datetime.fromisoformat(r[0]).timestamp()
                except ValueError:
                    pass
        self.next_secret_check = 0
        self.next_cleanup = 0
        self.next_quota_check = 0

    # Presentation only. Detection and delivery keep their original clocks.
    _setup_deadline = None

    def begin_setup_wait(self):
        self._ready_units = set()
        self._setup_deadline = time.monotonic() + 60

    def initializing(self):
        deadline = self._setup_deadline
        return deadline is not None and time.monotonic() < deadline

    @staticmethod
    def _setup_fault(st):
        """A missing first reading is expected. Losing a prior reading isn't."""
        sf, grid, sd = st.get("safety") or {}, st.get("grid") or {}, st.get("shutdown") or {}
        links = st.get("links") or {}
        for name in (("ble",) if bluetooth_only(st) else ("ble", "rs485")):
            link = links.get(name) or {}
            if not link.get("ok") and link.get("age_s") is not None:
                return True
        return (not monitor_only(st) or grid.get("present") is False or grid.get("last_known") is False
                or bool(st.get("outage") or sd.get("on_battery_since"))
                or sf.get("storage_ok") is not True or sf.get("nut_ok") is False
                or (sf.get("tick_age_s") or 0) >= 30)

    def _observe_setup(self, units, fresh_units, complete):
        """End the one-time wait on readiness, a regression or a non-sensor fault."""
        if any(u.status_t is not None and u not in fresh_units for u in units):
            self._setup_deadline = None
            return
        ready = set()
        for unit in fresh_units:
            st = unit.status or {}
            if self._setup_fault(st):
                self._setup_deadline = None
                return
            if st["safety"].get("ok"):
                ready.add(unit.id)
        if not self._ready_units.issubset(ready) or (complete and len(ready) == len(fresh_units)):
            self._setup_deadline = None
        self._ready_units = ready

    # ---- loop
    def run(self):
        # Standalone setup can keep the web UI open for minutes before polling begins.
        # Only time spent monitoring counts toward a missing node's first deadline.
        self.started = time.time()
        while not self.stop.is_set():
            try:
                with self.lock:
                    self.tick(time.time())
            except Exception as e:  # never let one bad tick stop alerting
                print("alert engine error:", repr(e), flush=True)
            self.stop.wait(TICK_S)

    def multi(self, sid):
        return len(self.pollers[sid].units) > 1

    def float_kind(self, sid, uid, base="float"):
        """Per-unit incidents. Float (since 2026-12-15): "float" on a one-unit site, "float:<unit>" on a multi-unit
        site. safety / acrestore / accut always name the unit (Astra round 3 M-B): a site whose second Pi shows
        up later must never leave an unqualified incident behind that nothing re-checks."""
        if base != "float":
            return f"{base}:{uid}"
        # An added or removed link must not change another unit's existing incident key.
        p = self.pollers[sid]
        if getattr(p, "reserved", None):
            if uid.upper() in p.reserved:
                return f"{base}:{uid}"
            legacy = [u for u in p.units if u.id.upper() not in p.reserved]
            return f"{base}:{uid}" if len(legacy) > 1 else base
        return f"{base}:{uid}" if self.multi(sid) else base

    def tick(self, now):
        for sid in self.sites:
            try:   # one site's trouble never stops the others' alerts (Audit 2026-12-21)
                self.tick_site(sid, now)
            except Exception as e:
                print(f"alert engine error at {sid}:", repr(e), flush=True)
        self.tick_global(now)

    def close_unowned(self, sid, now, nodes, units, reserved):
        """Retire alerts only when their monitoring source has been explicitly removed.

        Missing readings from a registered Pi, including during replacement, are not
        removal. Keep shared feeds open until the remaining members confirm recovery.
        """
        ids = {u.id.upper() for u in units}
        feeds = {n.feed for n in nodes}
        for row in self.db.q("SELECT id,kind FROM incidents WHERE site=? AND ended_t IS NULL", (sid,)):
            base, _, owner = row["kind"].partition(":")
            if base == "battery":
                gone = owner not in feeds
            elif base in ("node", "float") and not owner:
                gone = not nodes
            elif base in ("float", "safety", "acrestore", "accut"):
                gone = owner.upper() in reserved and owner.upper() not in ids
            else:
                continue
            if gone:
                self.end(sid, self.db.incident(row["id"]), now, quiet=True)

    def tick_site(self, sid, now):
        p = self.pollers[sid]
        nodes = [n for n in getattr(p, "nodes", []) if getattr(n, "bench", False) is not True]
        us = [u for u in p.units if getattr(getattr(u, "node", None), "bench", False) is not True]
        if getattr(p, "reserved", None):
            # Use one inventory generation even if a report arrives during this tick.
            us = [u for n in nodes for u in n.units]
            self.close_unowned(sid, now, nodes, us, p.reserved)
        if not nodes and not us and getattr(p, "pairing_only", False) is True:
            self.silent_since.pop(sid, None)
            return
        fresh_units = [u for u in us if u.reachable and u.status_t and now - u.status_t < 60]
        # a Pi that hasn't listed its units yet counts as silent (Astra Pass 2 H10)
        fresh = bool(us) and len(fresh_units) == len(us) and all(n.units for n in nodes)
        self.check_node(sid, now, fresh)
        feeds = {getattr(n, "feed", "") for n in nodes} or {""}
        for feed in feeds:
            members = [u for u in us if getattr(getattr(u, "node", None), "feed", "") == feed]
            sources = [n for n in nodes if getattr(n, "feed", "") == feed]
            if not any(u in fresh_units for u in members):
                continue
            if len(members) == 1 and len(sources) <= 1 and not feed:
                self.check_battery(sid, now, members[0].status)
            else:
                view = site_view(SimpleNamespace(units=members, nodes=sources), now)
                self.check_battery(sid, now, view, "battery:" + feed if feed else "battery")
        for u in fresh_units:
            if u.status:
                self.check_float(sid, now, u.status, self.float_kind(sid, u.id))
                self.check_safety(sid, now, u.status, self.float_kind(sid, u.id, "safety"))
                self.check_autoac(sid, now, u.status, u.id)
        if sid == "local" and self.initializing():
            self._observe_setup(us, fresh_units, fresh)
        self.check_power(sid, now, fresh_units)
        kinds = ["battery", "node"] + [self.float_kind(sid, u.id, b) for u in us for b in ("float", "safety", "acrestore", "accut")]
        for kind in dict.fromkeys(kinds + [r["kind"] for r in self.db.q(
                "SELECT DISTINCT kind FROM incidents WHERE site = ? AND ended_t IS NULL", (sid,))]):
            inc = self.db.open_incident(sid, kind)
            if inc and inc["alerted_t"]:
                self.follow_up(sid, inc, now)

    def tick_global(self, now):
        if now >= self.next_cleanup:
            self.next_cleanup = now + 30
            # Closed and acknowledged incidents no longer get normal follow-up ticks.
            for row in self.db.q("SELECT id FROM incidents WHERE (ended_t >= ? OR acked_t >= ?) "
                                 "AND (json_extract(stats,'$.po_pending') IS NOT NULL OR "
                                 "(receipt IS NOT NULL AND coalesce(ack_via,'') != 'pushover'))",
                                 (now-PO_EXPIRE_S-120,)*2):
                self.stop_repeats(self.db.incident(row[0]), now)
        if now >= self.next_quota_check:  # monthly Pushover count, also right after a restart
            self.next_quota_check = now + QUOTA_CHECK_S
            po = pushover.load(self.data)
            if po:
                try:
                    pushover.limits(po)
                except pushover.PushError as e:
                    print("pushover limits lookup failed:", e, flush=True)
        if now >= self.next_secret_check:
            self.next_secret_check = now + 3600
            self.check_secret()

    # ---- detection
    def check_node(self, sid, now, fresh):
        inc = self.db.open_incident(sid, "node")
        if fresh:
            self.silent_since.pop(sid, None)
            if inc:
                self.end(sid, inc, now)
            return
        p = self.pollers[sid]
        since = self.silent_since.setdefault(sid, max(p.status_t or self.started, self.started))
        if now - since < NODE_PENDING_S:
            return
        if not inc:
            iid = self.db.new_incident(sid, "node", datetime.fromtimestamp(since).isoformat(timespec="seconds"), since)
            inc = self.db.incident(iid)
        if len(p.units) > 1 or len(p.nodes) > 1:  # which units are silent (several units / Pis at the site)
            silent = [display_code(u)
                      for u in p.units if not (u.reachable and u.status_t and now - u.status_t < 60)] \
                + [n.url for n in p.nodes if not n.units]
            if silent != inc["stats"].get("silent"):
                inc["stats"]["silent"] = silent
                self.db.update_incident(inc["id"], stats=inc["stats"])
        if not inc["alerted_t"] and now - inc["started_t"] >= NODE_SILENT_S:
            self.raise_alert(sid, inc, now)

    def check_battery(self, sid, now, st, kind="battery"):
        inc = self.db.open_incident(sid, kind)
        present = (st.get("grid") or {}).get("present")
        out = st.get("outage") or {}
        if present is not False:
            # only a clear "grid present" ends an outage; unknown (e.g. a node that just restarted and
            # has no Bluetooth reading yet) changes nothing
            if inc and present is True:
                self.end(sid, inc, now)
            return
        since = out.get("since")  # None right after a node restart: keep the outage we track
        if inc and since and inc["started"] == "unknown":
            self.db.x("UPDATE incidents SET started = ? WHERE id = ?", (since, inc["id"]))
            inc["started"] = since
        elif inc and since and inc["started"] != since and "_units" in st:
            # several units: each detects the outage a few seconds apart, and the earliest one may go silent, so a
            # different "since" is the same outage (Neon QA 2026-12-21: never a false grid back); keep the earliest
            if since < inc["started"]:
                try:
                    st_t = min(inc["started_t"], datetime.fromisoformat(since).timestamp())
                except (TypeError, ValueError):
                    st_t = inc["started_t"]
                self.db.x("UPDATE incidents SET started = ?, started_t = ? WHERE id = ?", (since, st_t, inc["id"]))
                inc["started"], inc["started_t"] = since, st_t
        elif inc and since and inc["started"] != since:  # a different outage than the one we track: close that one
            self.end(sid, inc, now)
            inc = None
        since = since or "unknown"
        if not inc:
            secs = out.get("seconds")
            started_t = now - secs if isinstance(secs, (int, float)) else now
            iid = self.db.new_incident(sid, kind, since, started_t)
            inc = self.db.incident(iid)
        s = inc["stats"]
        if "_units" in st:  # several units: each one's numbers, and the site's worst for the summary
            # Keep the stable key when a unit is renamed in the middle of an incident.
            per = {uid: dict(snapshot(ust), name=name, short_code=(ust.get("unit") or {}).get("short_code") or uid)
                   for uid, name, ust in st["_units"]}
            s["units"] = {**s.get("units", {}), **per}
            known = [x for x in per.values() if isinstance(charge_value(x), (int, float))]
            snap = dict(min(known, key=charge_value) if known else next(iter(per.values()), {}))
            cells = [x for x in per.values() if not bluetooth_only(x) and isinstance(x["cell_mv"], (int, float))]
            if cells:
                low = min(cells, key=lambda x: x["cell_mv"])
                snap.update(cell_mv=low["cell_mv"], cell_at=low["cell_at"])
            loads = [x["load_w"] for x in per.values() if isinstance(x.get("load_w"), (int, float))]
            snap["load_w"] = sum(loads) if loads else None
        else:
            snap = snapshot(st)
            per = {None: snap}
        s["last"] = snap
        s["has_cells"] = any(not bluetooth_only(x) for x in (s.get("units") or per).values())
        if "min_charge" not in s and s.get("min_est") is not None:
            s.update(min_charge=s["min_est"], min_source="estimated")
        for x in per.values():
            v = charge_value(x)
            if isinstance(v, (int, float)) and (s.get("min_charge") is None or v < s["min_charge"]):
                s.update(min_charge=v, min_source=charge_source(x))
            for k, key in (("min_est", "est"), ("min_soc", "soc"), ("min_cell", "cell_mv")):
                v = x.get(key)
                if isinstance(v, (int, float)) and (s.get(k) is None or v < s[k]):
                    s[k] = v
        self.db.update_incident(inc["id"], stats=s)
        inc["stats"] = s
        if not inc["alerted_t"] and now - inc["started_t"] >= self.db.alert_settings(sid)["after_s"]:
            self.raise_alert(sid, inc, now)

    def check_float(self, sid, now, st, kind="float"):
        """Float recharge overdue (user, 2026-12-15): on grid, not charging, overall SoC at or under the node's
        warn level (70 %: normal push + email, once) then its crit level (60 %: emergency, like on battery).
        The node decides the level (float.overdue_level); it also skips the first 10 min after the grid returns."""
        fl = st.get("float")
        if not isinstance(fl, dict):
            return  # node without the float check
        inc = self.db.open_incident(sid, kind)
        present = (st.get("grid") or {}).get("present")
        if present is None:
            return  # unknown (node just restarted): change nothing
        if inc and present is False:
            return self.end(sid, inc, now, quiet=True)  # grid lost: the on-battery alert takes over
        if inc and st.get("charging"):
            return self.end(sid, inc, now)  # the recharge started: tell everyone who was told
        lvl = fl.get("overdue_level")
        if not lvl:
            if inc:
                self.end(sid, inc, now)
            return
        snap = float_snapshot(st)
        if not inc:
            iid = self.db.new_incident(sid, kind, datetime.fromtimestamp(now).isoformat(timespec="seconds"), now)
            inc = self.db.incident(iid)
            inc["stats"].update(level=lvl, warn_pct=fl.get("warn_pct"), crit_pct=fl.get("crit_pct"),
                                start_pct=fl.get("start_pct"), first_soc=snap.get("soc"), warned_t=now)
        s = inc["stats"]
        s["last"] = snap
        if isinstance(snap.get("soc"), (int, float)) and (s.get("min_soc") is None or snap["soc"] < s["min_soc"]):
            s["min_soc"] = snap["soc"]
        if isinstance(snap.get("cell_mv"), (int, float)) and (s.get("min_cell") is None or snap["cell_mv"] < s["min_cell"]):
            s["min_cell"] = snap["cell_mv"]
        escalate = lvl < s.get("level", lvl) or (lvl <= (s.get("crit_pct") or 0) and not s.get("crit_t"))
        if escalate:
            s.update(level=lvl, crit_t=now)
        self.db.update_incident(inc["id"], stats=s)
        inc["stats"] = s
        if not inc["alerted_t"]:
            self.raise_alert(sid, inc, now)

    def check_safety(self, sid, now, st, kind="safety"):
        """Shutdown protection blind (Audit P1-21, preview A approved 2026-12-21): the node's safety block says it
        can't run the sequence safely. On grid: amber, then after SAFETY_WARN_S one normal push + email. On battery
        (an outage seen): emergency after SAFETY_CRIT_S. Muted by maintenance. Ends when the node says ok again."""
        sf = st.get("safety")
        if not isinstance(sf, dict):
            return   # node from before the safety block
        inc = self.db.open_incident(sid, kind)
        if sf.get("ok", True):
            if inc:
                self.end(sid, inc, now)
            return
        sd = st.get("shutdown") or {}
        present = (st.get("grid") or {}).get("present")
        on_batt = present is False or (present is None and bool(sd.get("on_battery_since") or
                                                               (inc and inc["stats"].get("on_batt"))))
        if not inc:
            iid = self.db.new_incident(sid, kind, datetime.fromtimestamp(now).isoformat(timespec="seconds"), now)
            inc = self.db.incident(iid)
        s = inc["stats"]
        s.update(what=safety_missing(sf), grid=present, on_batt=on_batt, last=snapshot(st))
        if sid == "local" and self.initializing():
            s["awaiting_readings"] = bool(
                not on_batt and not s.get("crit_t") and not self._setup_fault(st)
                and (sf.get("grid_known") is False or sf.get("battery_known") is False))
        if on_batt:
            if not isinstance(s.get("batt_t"), (int, float)) or not 0 < s["batt_t"] <= now:
                s["batt_t"] = now
        else:
            s.pop("batt_t", None)
        if on_batt and not s.get("crit_t") and now - s["batt_t"] >= SAFETY_CRIT_S:
            s["crit_t"] = now   # escalates an amber one too (follow_up then takes the emergency path)
        self.db.update_incident(inc["id"], stats=s)
        inc["stats"] = s
        if not inc["alerted_t"] and (s.get("crit_t") or (not on_batt and now - inc["started_t"] >= SAFETY_WARN_S)):
            self.raise_alert(sid, inc, now)

    def check_autoac(self, sid, now, st, uid):
        """The automatic AC restore or cut failed all its tries (Audit P1-15, preview B approved 2026-12-21):
        emergency, also during a mute. Ends when the switch reads as wanted, or the step is over (done, dropped or
        the sequence reset). A new round of tries starting doesn't end it."""
        sd = st.get("shutdown") or {}
        ac = (st.get("switches") or {}).get("ac")
        for base, rec, want in (("acrestore", sd.get("restore"), True), ("accut", sd.get("cut"), False)):
            kind = self.float_kind(sid, uid, base)
            inc = self.db.open_incident(sid, kind)
            live = bool(rec and rec.get("armed") and not rec.get("done"))
            if inc:
                if ac is want:
                    self.end(sid, inc, now)
                elif not live:   # step over without the switch confirming (grid lost again, sequence reset): the
                    self.end(sid, inc, now, quiet=True)   # on-battery alert or the next step takes over, no false all-clear
                else:
                    s = inc["stats"]
                    s.update(rec=rec, ac=ac)
                    self.db.update_incident(inc["id"], stats=s)
                continue
            if live and rec.get("failed") and ac is not want:
                iid = self.db.new_incident(sid, kind, datetime.fromtimestamp(now).isoformat(timespec="seconds"), now)
                inc = self.db.incident(iid)
                inc["stats"] = {"rec": rec, "ac": ac, "unit": uid, "grid_ok_since": sd.get("grid_ok_since"),
                                "last": snapshot(st)}
                self.db.update_incident(iid, stats=inc["stats"])
                self.raise_alert(sid, inc, now)

    def check_power(self, sid, now, fresh_units):
        """Manual power actions (user, 2026-12-16): failures only. Couldn't connect / AC off not confirmed = a one-time
        notice (amber banner, normal push + email to the starter and the site's alert list). A unit whose AC is
        not back on = EMERGENCY (like on battery: repeats until acknowledged, also during a mute); it ends when
        the unit's AC reads on again."""
        seen = set()
        for u in fresh_units:
            j = (u.status or {}).get("ac_job")
            if not isinstance(j, dict) or j.get("id") in seen or not j.get("result"):
                continue
            seen.add(j["id"])
            res = j["result"]
            if res in ("connect_failed", "off_failed", "error", "interrupted", "reserve", "left_off"):
                kind = f"power:{j['id']}"
                if self.db.q("SELECT 1 FROM incidents WHERE site = ? AND kind = ?", (sid, kind), one=True):
                    continue
                iid = self.db.new_incident(sid, kind, j.get("started") or "unknown", now)
                inc = self.db.incident(iid)
                inc["stats"] = {"job": j}
                self.db.update_incident(iid, stats=inc["stats"], alerted_t=now, ended_t=now)
                self.db.audit("system", "alert_raised", sid, {"kind": kind, "incident": iid, "result": res})
                if self.db.mute(sid):
                    continue
                title, text = self.text_power(sid, j, push=True)
                self.push(sid, title, text, priority=0)
                subject, body = self.text_power(sid, j)
                self.email(sid, subject, body, to=self.with_starter(sid, j))
                self.webhook(sid, "power", title, text, inc)
            elif res == "on_failed":
                kind = f"acon:{j['id']}"
                if self.db.q("SELECT 1 FROM incidents WHERE site = ? AND kind = ?", (sid, kind), one=True):
                    continue
                iid = self.db.new_incident(sid, kind, j.get("started") or "unknown", now)
                inc = self.db.incident(iid)
                per_all = j.get("per") or {}   # Neon QA 2026-12-21: Turn on never sets off_at, so go by what's still not on
                held = set(j.get("held_off") or [])   # left off at the reserve on purpose: not part of the emergency (M-C)
                off = [x for x in (j.get("went_off") or j.get("units") or []) if not (per_all.get(x) or {}).get("on_at")
                       and x not in held] or [x for x in (j.get("units") or []) if x not in held] or list(j.get("units") or [])
                inc["stats"] = {"job": j, "off": off}
                self.db.update_incident(iid, stats=inc["stats"])
                self.raise_alert(sid, inc, now)
        # AC-not-on emergencies end once every unit it names reads AC on again
        for r in self.db.q("SELECT id FROM incidents WHERE site = ? AND kind LIKE 'acon:%' AND ended_t IS NULL", (sid,)):
            inc = self.db.incident(r[0])
            p = self.pollers[sid]
            ok = []
            for uid in inc["stats"].get("off") or []:
                u = p.unit(uid)
                fresh = u and u.status and u.status_t and now - u.status_t < 60
                ok.append(bool(fresh and (u.status.get("switches") or {}).get("ac") is True))
            if ok and all(ok):
                self.end(sid, inc, now)

    def with_starter(self, sid, j):
        people = list(self.db.recipients(sid))
        u = self.db.user(username=j.get("by") or "")
        if (u and u["email"] and not u["disabled"]
                and all(n != u["username"] and a.casefold() != u["email"].casefold() for n, a in people)):
            people.append((u["username"], u["email"]))
        return people

    def text_power(self, sid, j, push=False):
        site = self.sites[sid]["name"]
        what = {"cycle": "power cycle", "off": "turn off"}.get(j.get("action"), "turn on")
        units = ", ".join(j.get("units") or [])
        both = len(j.get("units") or []) > 1
        res = j.get("result")
        head = {"connect_failed": f"{what} not started: couldn't connect",
                "off_failed": f"{what}: AC off not confirmed", "error": f"{what} stopped with an error",
                "interrupted": f"{what} interrupted", "reserve": f"{what} stopped by reserve protection",
                "left_off": f"{what}: AC left off for protection"}.get(res, f"{what} failed")
        if push:
            return f"{site}: {head}", f"{j.get('detail') or res}. Started by {j.get('by')}."
        lines = []
        for uid, per in (j.get("per") or {}).items():
            bits = []
            if per.get("connected_s") is not None:
                bits.append(f"connected ({per['connected_s']:.0f} s)")
            elif res == "connect_failed":
                bits.append("no answer over Bluetooth")
            if per.get("off_at"):
                bits.append(f"off {per['off_at'][11:19]}")
            if per.get("on_at"):
                bits.append(f"back on {per['on_at'][11:19]}")
            lines.append(f"{uid + ':':10} {' · '.join(bits) or '-'}\n")
        return (f"[{head.upper()}] {site} · {units}",
                f"{j.get('by')} started a {what} at {site} ({units}{', both units' if both else ''}) at {(j.get('started') or '')[11:16]}.\n"
                f"{j.get('detail') or res}.\n\n" + "".join(lines)
                + self.link_lines(sid, "Details")
                + f"\nYou get this because you started it or you're on {site}'s alert list.\n")

    # ---- the alert, its repeats and its acknowledgement
    def raise_alert(self, sid, inc, now):
        self.db.update_incident(inc["id"], alerted_t=now)
        inc["alerted_t"] = now
        m = self.db.mute(sid)
        self.db.audit("system", "alert_raised", sid, {"kind": inc["kind"], "incident": inc["id"],
                                                     **({"muted_until": hm(m["until"])} if m else {})})
        self.follow_up(sid, inc, now)

    def stop_repeats(self, inc, now):
        """Cancel a known receipt, or use the saved tag if the response was lost."""
        s = inc["stats"]
        if not (inc["receipt"] or s.get("po_pending")):
            return True
        if now < s.get("po_cancel_at", 0):
            return False
        until = s.get("po_until", (inc["last_po"] or now) + PO_EXPIRE_S + 60)
        if now < until:
            try:
                po = pushover.load(self.data)
                if not po:
                    raise pushover.PushError("Unavailable")
                if inc["receipt"]:
                    pushover.cancel(po, inc["receipt"])
                else:
                    pushover.cancel_tag(po, s["po_pending"])
            except Exception:
                s["po_cancel_at"] = now + 60
                self.db.update_incident(inc["id"], stats=s)
                self.fail("pushover", inc["site"], "Could not confirm cancellation of emergency repeats.")
                return False
        if s.get("po_pending"):
            # A lost reply cannot tell us whether the local emergency was delivered.
            # Keep the all-clear eligible even if central takes over before recovery.
            s["po_uncertain"] = True
        for key in ("po_pending", "po_until", "po_cancel_at", "po_single_at", "next_poll"):
            s.pop(key, None)
        inc.update(receipt=None, last_po=None)
        self.db.update_incident(inc["id"], receipt=None, last_po=None, stats=s)
        return True

    def emergency(self, sid, inc, now, retry_s):
        s = inc["stats"]
        if now < s.get("po_retry_at", 0):
            return
        # Don't stack repeating messages if the previous HTTP response was lost.
        if s.get("po_pending") and not self.stop_repeats(inc, now):
            # The cancellation endpoint itself could be unavailable. Keep a route for
            # urgent delivery without creating another uncancellable repeating alert.
            if now >= s.get("po_single_at", 0):
                s["po_single_at"] = now + max(60, retry_s)
                self.db.update_incident(inc["id"], stats=s)
                title, text = self.text_alert(sid, inc, now, push=True)
                if self.push(sid, title, text, priority=1) is not False:
                    s["po_n"] = s.get("po_n", 0) + 1
                    self.db.update_incident(inc["id"], stats=s)
            return
        title, text = self.text_alert(sid, inc, now, push=True, again=bool(inc["last_po"]))
        index = min(s.get("po_failures", 0), len(PO_BACKOFF)-1)
        tag = secrets.token_hex(16)
        s.update(po_pending=tag, po_until=now+PO_EXPIRE_S+60, po_retry_at=now+PO_BACKOFF[index],
                 po_failures=index+1)
        # Persist before I/O. The detector and the site loop can both run on this tick.
        inc.update(receipt=None, last_po=None)
        self.db.update_incident(inc["id"], receipt=None, last_po=None, stats=s)
        try:
            rid = self.push(sid, title, text, priority=2, retry_s=retry_s, tag=tag)
        except pushover.Rejected:
            s.pop("po_pending")
            s.pop("po_until")
            s["po_retry_at"] = now + PO_REJECT_S
            self.db.update_incident(inc["id"], stats=s)
            return
        if not rid:
            return
        for key in ("po_pending", "po_retry_at", "po_failures", "next_poll"):
            s.pop(key, None)
        s["po_n"] = s.get("po_n", 0) + 1
        inc.update(last_po=now, receipt=rid)
        self.db.update_incident(inc["id"], last_po=now, receipt=rid, stats=s)

    def follow_up(self, sid, inc, now):
        """Initial sends, repeats, reminders and the Pushover acknowledgement check for an alerted incident."""
        s = inc["stats"]
        if inc["acked_t"]:
            if s.get("ack_notify"):  # acknowledged on the dashboard: tell everyone once
                s.pop("ack_notify")
                self.db.update_incident(inc["id"], stats=s)
                self.send_ack(sid, inc)
            return
        if (self.db.mute(sid) or self.delegated()) and not inc["kind"].startswith(("acon", "acrestore", "accut")):  # AC trouble goes out even during a mute
            s["muted_any"] = True
            self.db.update_incident(inc["id"], stats=s)
            self.stop_repeats(inc, now)
            return
        cfg = self.db.alert_settings(sid)
        po = pushover.load(self.data)
        warning = inc["kind"].startswith(("float", "safety")) and not s.get("crit_t")
        # Independent of email recipients and Pushover receipts. Once per level, even on repeat ticks.
        stage = "warning" if warning else "alert"
        if s.get("hook_stage") != stage and channels.hook(self.data):
            title, text = self.text_alert(sid, inc, now, push=True)
            s["hook_stage"] = stage
            self.db.update_incident(inc["id"], stats=s)
            self.webhook(sid, stage, title, text, inc)
        if warning:
            if not s.get("warn_sent"):  # the 70 % / protection-blind warning: one normal push + one normal email, no repeats
                title, text = self.text_alert(sid, inc, now, push=True)
                if po and not s.get("warn_po_t"):   # one push only, whatever happens to the email (Audit 2026-12-21)
                    s["warn_po_t"] = now
                    if self.push(sid, title, text, priority=0) is not False:
                        s["po_n"] = s.get("po_n", 0) + 1
                subject, body = self.text_alert(sid, inc, now)
                sent = self.email(sid, subject, body)
                if sent is None and not s.get("warn_wait_t"):
                    s["warn_wait_t"] = now  # nobody on the list yet: keep it due a while
                if sent is not None or now - s.get("warn_wait_t", now) > 3600:
                    if sent:
                        s["email_n"] = s.get("email_n", 0) + 1
                    s["warn_sent"] = now
                self.db.update_incident(inc["id"], stats=s)
            return
        if po and (not inc["last_po"] or now - inc["last_po"] >= PO_EXPIRE_S):
            self.emergency(sid, inc, now, cfg["po_min"] * 60)
        if not inc["last_email"] or now - inc["last_email"] >= cfg["email_min"] * 60:
            n = s.get("email_n", 0) + 1
            subject, body = self.text_alert(sid, inc, now, reminder=n - 1 if inc["last_email"] else 0)
            sent = self.email(sid, subject, body, high=True)  # on battery / node not reporting, and reminders
            if sent is not None:  # None = email not set up or nobody on the list yet: stays due, so the
                if sent:          # first one goes out as soon as someone is added
                    s["email_n"] = n
                self.db.update_incident(inc["id"], last_email=now, stats=s)  # also on failure: no retry storm
                inc["last_email"] = now
        if po and inc["receipt"] and now >= s.get("next_poll", 0):
            s["next_poll"] = now + RECEIPT_POLL_S
            self.db.update_incident(inc["id"], stats=s)
            try:
                r = pushover.receipt(po, inc["receipt"])
            except pushover.PushError as e:
                return self.fail("pushover", sid, f"checking the acknowledgement: {e}")
            if r.get("acknowledged"):
                who = pushover.member_name(po, r.get("acknowledged_by"), r.get("acknowledged_by_device"))
                self.ack(inc["id"], who, "pushover", float(r.get("acknowledged_at") or now))

    def ack(self, iid, who, via, t=None):
        """Acknowledge an incident (dashboard user or Pushover). False if it was already acknowledged or is over."""
        with self.lock:
            inc = self.db.incident(iid)
            if not inc or inc["acked_t"] or inc["ended_t"] or not inc["alerted_t"]:
                return False
            if inc["kind"].startswith(("float", "safety")) and not inc["stats"].get("crit_t"):
                return False  # the warning level has nothing to acknowledge (it doesn't repeat)
            t = t or time.time()
            s = inc["stats"]
            s["ack_notify"] = True
            self.db.update_incident(iid, acked_t=t, acked_by=who, ack_via=via, stats=s)
            self.db.audit(who if via == "dashboard" else "pushover", "alert_acked", inc["site"],
                          {"kind": inc["kind"], "incident": iid, "by": who, "via": via})
            if via == "dashboard":
                self.stop_repeats(inc, t)
            return True

    def send_ack(self, sid, inc):
        if self.db.mute(sid) or self.delegated():
            return
        title, text = self.text_ack(sid, inc, push=True)
        self.push(sid, title, text, priority=0)
        subject, body = self.text_ack(sid, inc)
        self.email(sid, subject, body)
        self.webhook(sid, "acknowledged", title, text, inc)

    def end(self, sid, inc, now, quiet=False):
        """Grid back, node back, or float recharge started. Incidents that never alerted just disappear.
        quiet: close without any message (a float incident when the grid goes: the on-battery alert takes over)."""
        if not inc["alerted_t"]:
            self.db.x("DELETE FROM incidents WHERE id = ?", (inc["id"],))
            return
        self.db.update_incident(inc["id"], ended_t=now)
        inc["ended_t"] = now
        if not inc["acked_t"]:
            self.stop_repeats(inc, now)
        notified = any(inc["stats"].get(k) for k in
                       ("po_n", "po_pending", "po_uncertain", "email_n", "hook_stage", "warn_sent"))
        muted = bool(self.db.mute(sid)) or (self.delegated() and not notified)
        if quiet:
            inc["stats"]["quiet"] = True
            self.db.update_incident(inc["id"], stats=inc["stats"])
        self.db.audit("system", "alert_ended", sid, {"kind": inc["kind"], "incident": inc["id"],
                                                    "lasted": dur(now - inc["started_t"]), **({"muted": True} if muted else {}),
                                                    **({"quiet": True} if quiet else {})})
        if inc["kind"].startswith(("acon", "acrestore", "accut")):
            muted = False   # its emergency went out during a mute too, so does the all-clear
        if muted or quiet:  # maintenance: nothing goes out, not even the summary (user, 2026-12-15); the page still shows it
            return
        title, text = self.text_back(sid, inc, now, push=True)
        self.push(sid, title, text, priority=0)
        subject, body = self.text_back(sid, inc, now, muted=inc["stats"].get("muted_any"))
        self.email(sid, subject, body)
        self.webhook(sid, "recovered", title, text, inc)

    # ---- message text
    @staticmethod
    def _safe_origin(value):
        try:
            return channels.dashboard_origin(value)
        except channels.Invalid:
            return ""

    def automatic_url(self):
        return self._safe_origin(self.public_url or tsinfo.self_url())

    def base_url(self):
        choice = self.link_choice
        if choice == "auto":
            return self.automatic_url()
        return "" if choice == "off" else choice

    def link_settings(self):
        choice = self.link_choice
        automatic = self.automatic_url()
        mode = choice if choice in ("auto", "off") else "custom"
        return dict(mode=mode, automatic=automatic,
                    url=automatic if mode == "auto" else "" if mode == "off" else choice)

    def set_links(self, body):
        """Called under the notification lock. Only explicit choices override automatic links."""
        mode = channels.field(body, "mode")
        url = channels.field(body, "url")
        channels.require(mode in ("auto", "off", "custom"), "Choose how to include dashboard links.")
        channels.require(mode == "custom" or not url, "Only a custom link needs an address.")
        choice = channels.dashboard_origin(url) if mode == "custom" else mode
        if choice == self.link_choice:
            return False
        self.db.x("INSERT OR REPLACE INTO meta (k, v) VALUES ('alert_links', ?)", (choice,))
        self.link_choice = choice
        return True

    def link(self, sid):
        base = self.base_url()
        return f"{base}/?site={sid}" if base and sid else base

    def link_lines(self, sid, what="Acknowledge or mute"):
        u = self.link(sid)
        return f"\n{what}: {u}\n" if u else ""

    def name(self, sid, inc=None):
        """(site name, unit wording). One-unit site: the unit's name. Several units: the unit an incident belongs
        to (float), else none (the incident covers the whole site)."""
        p = self.pollers[sid]
        site = self.sites[sid]["name"]
        if inc and inc["kind"].startswith("battery:"):
            return site + " · " + inc["kind"].split(":", 1)[1], None
        uid = inc["kind"].split(":", 1)[1] if inc and inc["kind"].startswith(("float:", "safety:", "acrestore:", "accut:")) else None
        if uid:
            u = p.unit(uid)
            meta = ((u.status or {}).get("unit") or {}) if u else {}
            code = display_code(u) if u else uid
            return (f"{site} · {code}" if len(p.units) > 1 else site), meta.get("name")
        if len(p.units) > 1:
            return site, None
        return site, ((p.status or {}).get("unit") or {}).get("name")

    def text_alert(self, sid, inc, now, push=False, again=False, reminder=0):
        site, unit = self.name(sid, inc)
        whole = f"{site} ({unit})" if unit else site
        cfg = self.db.alert_settings(sid)
        if inc["kind"].startswith("float"):
            return self.text_float(sid, inc, now, push, again, reminder, site, whole, cfg)
        if inc["kind"].startswith("safety"):
            return self.text_safety(sid, inc, now, push, again, reminder, site, whole, cfg)
        if inc["kind"].startswith(("acrestore", "accut")):
            return self.text_autoac(sid, inc, now, push, again, reminder, site, whole, cfg)
        if inc["kind"].startswith("acon"):
            j, off = inc["stats"].get("job") or {}, inc["stats"].get("off") or []
            what = {"cycle": "power cycle", "off": "turn off"}.get(j.get("action"), "turn on")
            detail = j.get("detail") or f"{', '.join(off)}: AC ON not confirmed."
            if push:
                return (f"{site}: {', '.join(off)} AC NOT BACK ON", f"{what.capitalize()} by {j.get('by')}. "
                        + detail + (" Still unacknowledged." if again else ""))
            subj = f"[AC NOT BACK ON{f' · reminder {reminder}' if reminder else ''}] {site} · {', '.join(off)}"
            return subj, (f"{j.get('by')} started a {what} at {site} at {(j.get('started') or '')[11:16]}.\n"
                          f"{detail}\nCheck the grid, battery and AC status before any manual action.\n"
                          + self.link_lines(sid)
                          + f"\nYou get this because you're on {site}'s alert list.\n"
                          f"A reminder follows every {cfg['email_min']} min until someone acknowledges.\n")
        if inc["kind"] == "node":
            silent = inc["stats"].get("silent")
            if silent:
                site = f"{site} · {', '.join(silent)}"
                whole = site
            if push:
                return (f"{site}: NODE NOT REPORTING", f"No data from the site's node for {dur(now - inc['started_t'])}. "
                        "The site may have lost power or its network, or the node stopped." + (" Still unacknowledged." if again else ""))
            subj = f"[NODE NOT REPORTING{f' · reminder {reminder}' if reminder else ''}] {site}"
            return subj, (f"{whole}: the dashboard has had no data from the site's node for {dur(now - inc['started_t'])}.\n\n"
                          f"Last data:        {clock(inc['started_t'])}\n"
                          "The site may have lost power or its network, or the node stopped.\n"
                          + self.link_lines(sid)
                          + f"\nYou get this because you're on {site}'s alert list.\n"
                          f"A reminder follows every {cfg['email_min']} min until someone acknowledges.\n")
        x = inc["stats"].get("last") or {}
        out = dur(now - inc["started_t"])
        pec = f"Pecron estimates {dur(x['remain_min'] * 60)} left." if isinstance(x.get("remain_min"), (int, float)) else ""
        units = inc["stats"].get("units") if self.multi(sid) else None
        if push and units:
            per = " | ".join(f"{u.get('short_code') or uid} {unit_summary(u)}" for uid, u in units.items())
            return (f"{site} ON BATTERY", f"Grid out {out}. {per}" + (" Still unacknowledged." if again else ""))
        if units:
            subj = f"[ON BATTERY{f' · reminder {reminder}' if reminder else ''}] {site}" + (f" · {out}" if reminder else f" · {len(units)} units")
            return subj, (f"{whole} is running on battery.\n\n"
                          f"Grid lost:        {clock(inc['started_t'])} (out {out})\n"
                          f"Units:\n{unit_lines(units)}"
                          + self.link_lines(sid)
                          + f"\nYou get this because you're on {site}'s alert list.\n"
                          f"A reminder follows every {cfg['email_min']} min until someone acknowledges.\n")
        if push:
            return (f"{site} ON BATTERY", f"Grid out {out}. {unit_summary(x)}. {pec}" + (" Still unacknowledged." if again else ""))
        subj = f"[ON BATTERY{f' · reminder {reminder}' if reminder else ''}] {site}" + (f" · {out}" if reminder else (f" · {unit}" if unit else ""))
        return subj, (f"{whole} is running on battery.\n\n"
                      f"Grid lost:        {clock(inc['started_t'])} (out {out})\n"
                      f"Charge:           {charge_text(x)}"
                      + ("" if bluetooth_only(x) else f"   (reported {fmt_pct(x.get('soc'))})")
                      + "\n"
                      f"Load:             {fmt_w(x.get('load_w'))}\n"
                      + cell_line(x)
                      + (f"Time left:        about {dur(x['remain_min'] * 60)} (Pecron's estimate)\n" if isinstance(x.get('remain_min'), (int, float)) else "")
                      + self.link_lines(sid)
                      + f"\nYou get this because you're on {site}'s alert list.\n"
                      f"A reminder follows every {cfg['email_min']} min until someone acknowledges.\n")

    def text_float(self, sid, inc, now, push, again, reminder, site, whole, cfg):
        s = inc["stats"]
        x = s.get("last") or {}
        soc, start = x.get("soc"), s.get("start_pct") or 90
        crit = bool(s.get("crit_t"))
        lvl = s.get("level")
        cell = "" if bluetooth_only(x) else f" Lowest cell {fmt_cell(x.get('cell_mv'))}."
        warned = f"warned at {s.get('warn_pct')} % at {hm(s['warned_t'])}" if s.get("warned_t") else ""
        if push:
            if crit:
                return (f"{site}: Float recharge overdue · {lvl} %",
                        f"Still not charging on grid power ({warned}).{cell} "
                        "If nothing changes, the unit drains to 0 % and turns its outputs off." + (" Still unacknowledged." if again else ""))
            return (f"{site}: Float recharge overdue",
                    f"{fmt_pct(soc)} reported on grid power. The unit should have started its float recharge at {start} %.{cell}")
        packs = " · ".join(f"{n} {v} %" for n, v in x.get("packs") or [])
        grid = f"present · unit's charger {fmt_w((x.get('in_w') or 0) - (x.get('out_w') or 0))}" \
               + (f" (in {fmt_w(x.get('in_w'))}, load {fmt_w(x.get('out_w'))})" if x.get("out_w") else "")
        last = ""
        if x.get("last_charge_ts"):
            try:
                lt = datetime.fromisoformat(x["last_charge_ts"]).strftime("%b %d %H:%M").replace(" 0", " ")
            except ValueError:
                lt = x["last_charge_ts"]
            last = f"Last recharge:    ended {lt}" + (f" at {x['last_charge_soc']} %" if x.get("last_charge_soc") is not None else "") + "\n"
        lines = (f"Reported charge:  {fmt_pct(soc)}\n"
                 + (f"Packs:            {packs}\n" if packs else "")
                 + f"Grid:             {grid}\n"
                 + cell_line(x))
        if crit:
            subj = f"[FLOAT RECHARGE OVERDUE · {lvl} %{f' · reminder {reminder}' if reminder else ''}] {site}"
            return subj, (f"{whole} is at {fmt_pct(soc)} on grid power and still not charging.\n"
                          f"{warned[0].upper() + warned[1:] if warned else 'Overdue'}; the float recharge should have started at {start} %.\n\n"
                          + lines + "\nIf nothing changes, the unit drains to 0 % and turns its outputs off,\neven with the grid present.\n"
                          + self.link_lines(sid)
                          + f"\nYou get this because you're on {site}'s alert list.\n"
                          f"A reminder follows every {cfg['email_min']} min until someone acknowledges.\n")
        return (f"[FLOAT RECHARGE OVERDUE] {site} · {lvl} %",
                f"{whole} is at {fmt_pct(soc)} on grid power and not charging.\n"
                f"The unit should have started its float recharge at {start} %.\n\n"
                + lines + last
                + (f"\nIf it reaches {s.get('crit_pct')} %, an emergency alert goes out.\n" if s.get("crit_pct") else "")
                + self.link_lines(sid, "Details")
                + f"\nYou get this because you're on {site}'s alert list.\n")

    def text_safety(self, sid, inc, now, push, again, reminder, site, whole, cfg):
        s = inc["stats"]
        x = s.get("last") or {}
        what = s.get("what") or ["the node can't run the shutdown sequence safely"]
        crit = bool(s.get("crit_t"))
        current = crit and s.get("on_batt") is not False
        grid = "present" if s.get("grid") is True else "lost (on battery)" if s.get("grid") is False else "unknown"
        if monitor_only(x):
            tag = "ON BATTERY · MONITORING PROBLEM" if current else "MONITORING PROBLEM"
            reasons = "; ".join(s.get("what") or ["monitoring check failed"])
            reasons = reasons.replace("shutdown state", "node state").replace("safety check", "monitoring check")
            detail = f"{reasons}. Grid {grid}, {charge_text(x)}."
            if push:
                return f"{site}: {tag}", detail + (" Still unacknowledged." if again else "")
            return (f"[{tag}] {site}", f"{whole} · since {hm(inc['started_t'])}\n{detail}\n"
                    + self.link_lines(sid, "Acknowledge or mute" if crit else "Details"))
        if push:
            head = f"{site}: {'ON BATTERY AND PROTECTION BLIND' if current else 'shutdown protection blind'}"
            return head, (f"{'; '.join(what)}. " + ("The node can't time the shutdowns during this outage. " if current else
                          "Hosts can't be told to shut down on time. " if any("NUT" in w for w in what) else "")
                          + f"Grid {grid}, {charge_text(x)}." + (" Still unacknowledged." if again else ""))
        tag = "ON BATTERY AND PROTECTION BLIND" if current else "PROTECTION BLIND"
        subj = f"[{tag}{f' · reminder {reminder}' if reminder else ''}] {site}"
        return subj, (f"{whole}: the node can't run the shutdown sequence safely right now.\n\n"
                      f"What's missing:   {'; '.join(what)} (since {hm(inc['started_t'])})\n"
                      f"Grid:             {grid}\n"
                      f"Charge left:      {charge_text(x)}\n"
                      + cell_line(x) + "\n"
                      + ("Hosts can't be told to shut down until this is fixed. Check AC control and the reserve locally.\n"
                         if any("NUT" in w for w in what) else "The node may not shut hosts down on time until this is fixed.\n")
                      + self.link_lines(sid, "Acknowledge or mute" if crit else "Details")
                      + f"\nYou get this because you're on {site}'s alert list.\n"
                      + (f"A reminder follows every {cfg['email_min']} min until someone acknowledges.\n" if crit else ""))

    def text_autoac(self, sid, inc, now, push, again, reminder, site, whole, cfg):
        s = inc["stats"]
        r = s.get("rec") or {}
        restore = inc["kind"].startswith("acrestore")
        cycle = not restore and r.get("kind") == "cycle"
        tries = r.get("tries") or 3
        nxt = (r.get("next_try") or "")[11:16]
        if restore:
            head, sw = "AC NOT BACK ON", "OFF"
            what = "the automatic restore after the outage"
            effect = "everything on the unit is without power"
            act = "Use Turn on in the dashboard, or switch AC on at the unit."
        elif cycle:
            head, sw = "AC CYCLE FAILED", "ON"
            what = "the AC cycle after the grid returned"
            effect = "machines told to shut down won't power back on by themselves"
            act = "Use Power cycle in the dashboard, or switch the AC off and on at the unit."
        else:
            head, sw = "AC CUT FAILED", "ON"
            what = "the AC cut at the reserve"
            effect = "the unit may drain to 0 % and then needs the AC turned on by hand after the grid returns"
            act = "Switch the AC output off at the unit if the battery is near empty."
        if push:
            return (f"{site}: {head}", f"{what[0].upper() + what[1:]}: AC switch still reads {sw} after {tries} tries."
                    + (f" Next tries at {nxt}." if nxt else "") + f" {effect[0].upper() + effect[1:]}." + (" Still unacknowledged." if again else ""))
        subj = f"[{head}{f' · reminder {reminder}' if reminder else ''}] {site}"
        return subj, (f"{whole}: {what} didn't go through.\n\n"
                      f"AC switch:        still reads {sw} after {tries} tries\n"
                      + (f"Next tries:       {nxt} (every 15 min until it reads {'ON' if restore else 'OFF'})\n" if nxt else "")
                      + f"Effect:           {effect}\n\n{act}\n"
                      + self.link_lines(sid)
                      + f"\nYou get this because you're on {site}'s alert list.\n"
                      f"A reminder follows every {cfg['email_min']} min until someone acknowledges.\n")

    def text_ack(self, sid, inc, push=False):
        site, unit = self.name(sid, inc)
        whole = f"{site} ({unit})" if unit else site
        how = "in Pushover" if inc["ack_via"] == "pushover" else "on the dashboard"
        after = dur(inc["acked_t"] - inc["alerted_t"])
        what = {"battery": "on-battery", "node": "node-not-reporting", "float": "float-recharge-overdue", "acon": "AC-not-back-on",
                "safety": "protection-blind", "acrestore": "AC-not-back-on", "accut": "AC-cut-failed"}.get(inc["kind"].split(":")[0], inc["kind"])
        x = inc["stats"].get("last") or {}
        now = time.time()
        if inc["kind"].startswith("safety") and monitor_only(x):
            what = "monitoring"
        still = (f"Still on battery: {dur(now - inc['started_t'])} · {charge_text(x)} · {fmt_w(x.get('load_w'))}"
                 if inc["kind"].startswith("battery") else f"Still not charging: {fmt_pct(x.get('soc'))} on grid power"
                 if inc["kind"].startswith("float") else f"AC ON unconfirmed: {', '.join(inc['stats'].get('off') or [])}"
                 if inc["kind"].startswith("acon") else f"Still missing: {'; '.join(inc['stats'].get('what') or [])}"
                 if inc["kind"].startswith("safety") else "Still not confirmed by the AC switch"
                 if inc["kind"].startswith(("acrestore", "accut")) else f"Still no data from the node ({dur(now - inc['started_t'])}).")
        if push:
            return (f"{site}: acknowledged", f"By {inc['acked_by']} {how} at {hm(inc['acked_t'])}, {after} after the alert. "
                    f"Reminders stopped. {still}.")
        return (f"[ACKNOWLEDGED] {site} · by {inc['acked_by']} at {hm(inc['acked_t'])}",
                f"{whole}: the {what} alert was acknowledged.\n\n"
                f"By:               {inc['acked_by']}, {how}\n"
                f"At:               {clock(inc['acked_t'])} ({after} after the alert)\n"
                f"Reminders:        stopped for everyone\n\n{still}\n" + self.link_lines(sid, "Details"))

    def text_back(self, sid, inc, now, push=False, muted=False):
        site, unit = self.name(sid, inc)
        whole = f"{site} ({unit})" if unit else site
        s = inc["stats"]
        lasted = dur(now - inc["started_t"])
        acked = f"{inc['acked_by']} at {hm(inc['acked_t'])}" if inc["acked_t"] else "nobody"
        sent = f"{s.get('po_n', 0)} Pushover, {s.get('email_n', 0)} email{'s' if s.get('email_n', 0) != 1 else ''}"
        if inc["kind"].startswith("acon"):
            off = ", ".join(s.get("off") or [])
            if push:
                return f"{site}: {off} AC back on", f"After {lasted}."
            return (f"[AC BACK ON] {site} · {off} · after {lasted}",
                    f"{site}: {off} AC output reads ON again ({lasted} after the alert).\n\n"
                    f"Acknowledged:     {acked}\n"
                    f"Alerts sent:      {sent}\n" + self.link_lines(sid, "Details"))
        if inc["kind"].startswith("safety"):
            if monitor_only(s.get("last") or {}):
                if push:
                    return f"{site}: monitoring back to normal", f"After {lasted}."
                return (f"[MONITORING RESTORED] {site} · after {lasted}",
                        f"{whole}: all monitoring checks pass again.\n" + self.link_lines(sid, "Details"))
            if push:
                return f"{site}: shutdown protection back", f"After {lasted}."
            return (f"[PROTECTION BACK] {site} · after {lasted}" + (" · during maintenance" if muted else ""),
                    f"{whole}: the node can run the shutdown sequence again ({lasted} after it couldn't).\n\n"
                    f"Was missing:      {'; '.join(s.get('what') or [])}\n"
                    f"Acknowledged:     {acked}\n"
                    f"Alerts sent:      {sent}\n" + self.link_lines(sid, "Details"))
        if inc["kind"].startswith(("acrestore", "accut")):
            restore = inc["kind"].startswith("acrestore")
            what = "AC back on" if restore else "AC cut confirmed" if (s.get("rec") or {}).get("kind") != "cycle" else "AC cycle went through"
            if push:
                return f"{site}: {what}", f"After {lasted}."
            return (f"[{what.upper()}] {site} · after {lasted}",
                    f"{whole}: {what} ({lasted} after the alert).\n\n"
                    f"Acknowledged:     {acked}\n"
                    f"Alerts sent:      {sent}\n" + self.link_lines(sid, "Details"))
        if inc["kind"].startswith("float"):
            x = s.get("last") or {}
            soc = x.get("soc")
            if push:
                return f"{site}: Float recharge started", f"At {fmt_pct(soc)}, after being overdue since {s.get('warn_pct')} %."
            return (f"[FLOAT RECHARGE STARTED] {site} · at {fmt_pct(soc)}" + (" · during maintenance" if muted else ""),
                    f"{whole}: the float recharge has started.\n\n"
                    f"Overdue:          from {fmt_pct(s.get('first_soc'))} ({hm(inc['started_t'])}) to {fmt_pct(soc)} ({hm(now)})\n"
                    + ("" if bluetooth_only(x) else f"Lowest cell:      {fmt_cell(s.get('min_cell'))}\n")
                    + f"Acknowledged:     {acked}\n"
                    f"Alerts sent:      {sent}\n" + ("During maintenance (alerts muted).\n" if muted else "")
                    + self.link_lines(sid, "Details"))
        if inc["kind"] == "node":
            if push:
                return f"{site}: node reporting again", f"No data for {lasted}; it's back."
            return (f"[NODE BACK] {site} · silent {lasted}" + (" · during maintenance" if muted else ""),
                    f"{whole}: the node is reporting again.\n\n"
                    f"Silent:           {clock(inc['started_t'])} – {clock(now)} ({lasted})\n"
                    f"Acknowledged:     {acked}\n"
                    f"Alerts sent:      {sent}\n" + ("During maintenance (alerts muted).\n" if muted else "")
                    + self.link_lines(sid, "Details"))
        units = s.get("units") if self.multi(sid) else None
        low = s.get("min_charge", s.get("min_est"))
        source = s.get("min_source", "estimated")
        charge = f"{fmt_pct(low)} {source}" if low is not None else "unavailable"
        if push:
            names = f" ({', '.join(u.get('short_code') or uid for uid, u in units.items())})" if units else ""
            return f"{site}: grid back", f"Out {lasted}. Lowest charge {charge}{names}."
        return (f"[GRID BACK] {site} · out {lasted}" + (" · during maintenance" if muted else ""),
                f"{whole}: grid is back.\n\n"
                f"Outage:           {clock(inc['started_t'])} – {clock(now)} ({lasted})\n"
                f"Lowest charge:    {charge}\n"
                + (f"Lowest cell:      {fmt_cell(s.get('min_cell'))}\n" if s.get("has_cells", True) else "")
                + (f"Last reading per unit:\n{unit_lines(units)}" if units else "")
                + f"Acknowledged:     {acked}\n"
                f"Alerts sent:      {sent}\n" + ("During maintenance (alerts muted).\n" if muted else "")
                + self.link_lines(sid, "Details"))

    # ---- sending
    def fail(self, channel, sid, text):
        self.errors.append({"t": time.time(), "channel": channel, "site": sid, "text": text})
        self.db.audit("system", "alert_send_failed", sid, {"channel": channel, "error": text[:300]})
        print(f"alert {channel} failed ({sid}): {text}", flush=True)

    def webhook(self, sid, event, title, message, inc=None):
        url = channels.hook(self.data)
        if not url:
            return False
        payload = {"event": event, "site": sid, "kind": inc["kind"] if inc else event,
                   "incident": inc["id"] if inc else None, "title": title, "message": message,
                   "time": int(time.time())}
        try:
            accepted = channels.post_webhook(url, payload)
        except Exception:
            # Credentials may be embedded in the path. Never propagate transport errors.
            accepted = False
        if not accepted:
            self.fail("webhook", sid, "Webhook failed. Check HTTPS, the URL and the receiver.")
            return False
        self.last_ok["webhook"] = time.time()
        self.db.audit("system", "alert_sent", sid, {"channel": "webhook", "event": event})
        return True

    def push(self, sid, title, text, priority=0, retry_s=1800, tag=None):
        """Returns the receipt (emergency), None (sent) or False (not set up or failed)."""
        po = pushover.load(self.data)
        if not po:
            return False
        try:
            rid = pushover.send(po, title, text, priority=priority, url=self.link(sid) or None,
                                url_title="Open the dashboard", retry_s=retry_s, expire_s=PO_EXPIRE_S, tag=tag)
        except pushover.Rejected:
            self.fail("pushover", sid, "Pushover rejected the request. Check the token, group and quota.")
            if priority == 2:
                raise
            return False
        except Exception:
            self.fail("pushover", sid, "Pushover delivery failed. Check the token, group and quota.")
            return False
        self.last_ok["pushover"] = time.time()
        self.db.audit("system", "alert_sent", sid, {"channel": "pushover", "title": title, "priority": priority})
        return rid

    def email(self, sid, subject, body, to=None, high=False):
        """Email everyone on the site's alert list (or the given list). True if at least one went out,
        False if every send failed, None if email isn't set up or there is nobody to send to."""
        cfg = mailer.load(self.data)
        people = to if to is not None else self.db.recipients(sid)
        if not cfg or not people:
            return None
        ok, failed = [], 0
        for user, addr in people:
            try:
                mailer.send(cfg, addr, subject, body, high=high)
                ok.append(user)
            except Exception:
                failed += 1
        if ok:
            self.last_ok["email"] = time.time()
            self.db.audit("system", "alert_sent", sid, {"channel": "email", "subject": subject, "to": ok})
        if failed:
            # Keep a partial failure visible even if the last recipient succeeded.
            reason = ("Check SMTP, TLS, authentication and addresses." if cfg.get("provider") == "smtp"
                      else "Check Microsoft Graph credentials, mailbox and Mail.Send permissions.")
            self.fail("email", sid, f"Email delivery failed for {failed} of {failed + len(ok)}. " + reason)
        return bool(ok)

    # ---- the Graph client secret runs out; warn global admins 30, 7 and 1 day(s) before
    def secret_days_left(self):
        cfg = mailer.load(self.data)
        try:
            return (date.fromisoformat(cfg["secret_expires"]) - date.today()).days if cfg and cfg.get("secret_expires") else None
        except ValueError:
            return None

    def check_secret(self):
        left = self.secret_days_left()
        if left is None or left > 30:
            return
        step = 1 if left <= 1 else 7 if left <= 7 else 30
        key = f"secret_warned_{mailer.load(self.data)['secret_expires']}_{step}"
        if self.db.q("SELECT 1 FROM meta WHERE k = ?", (key,), one=True):
            return
        self.db.x("INSERT INTO meta VALUES (?, ?)", (key, datetime.now().isoformat(timespec="seconds")))
        admins = [(u["username"], u["email"]) for u in self.db.users() if u["global_admin"] and not u["disabled"] and u["email"]]
        when = "has EXPIRED" if left < 0 else f"expires in {left} day{'s' if left != 1 else ''}"
        self.email(None, f"[ACTION NEEDED] UPS alert email: the client secret {when}",
                   f"The Microsoft Graph client secret used for UPS alert emails {when} "
                   f"({mailer.load(self.data)['secret_expires']}).\n\nMake a new secret in Entra (App registrations > UPS Alerts > "
                   "Certificates & secrets), then update the value and expiry date in Admin notification settings. "
                   "When it expires, alert emails stop.\n", to=admins, high=True)
