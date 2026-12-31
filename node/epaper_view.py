"""Build the e-paper frame from live status: the exact image the panel should show.

The web page shows this same PNG, so a frozen, blank or unpowered panel can be
spotted by comparing it with the page.
"""

import io
import json
import math
import sqlite3
import sys
import threading
import time
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "epaper"))
import dash  # noqa: E402

STALE_S = 60
_cache = {}   # unit id -> {"t", "png", "frame_at"}
_lock = threading.Lock()


def _age_txt(s):
    """How long a failed link has been silent. Whole minutes, so a routine frame doesn't change every second."""
    if s is None:
        return "no data yet"
    return "last <1 m ago" if s < 60 else f"last {int(s // 60)} m ago" if s < 5400 else f"last {int(s // 3600)} h ago"


_told_clients = {}   # unit id -> NUT clients counted when the shutdown screen first showed (the "of Y")


def _stages(st):
    # The energy plan can be absent even when NUT stages are configured.
    return ((st.get("plan") or {}).get("groups") or
            (st.get("thresholds") or {}).get("groups") or [])


def _stage_label(group):
    # State.plan uses the internal key as a default when no label is set.
    label = group.get("label")
    return label if label and label != group["name"] else "Stage"


def _nut_footer(st):
    """Footer NUT line (Neon L18, preview E approved 2026-12-21): client count, split by stage."""
    nut = (st.get("links") or {}).get("nut") or {}
    if not nut.get("enabled"):
        return "NUT  not set up yet", 0
    unit = st.get("unit") or {}
    codes = [unit.get("short_code") or unit.get("id"), *unit.get("nut_aliases", [])]
    per = {}
    for k, v in (nut.get("clients") or {}).items():
        group = next((k[len(c)+1:] for c in codes if c and k.upper().startswith(c.upper() + "-")), k)
        per[group] = per.get(group, 0) + len(v)
    n = sum(per.values())
    txt = f"NUT  {n} client{'s' if n != 1 else ''}"
    if n:
        for group in _stages(st):
            count = per.get(group["name"])
            if count:
                txt += f"  ·  {_stage_label(group)} {count}"
    return txt, n


def _by_hand(st):
    return (st.get("shutdown") or {}).get("ac_off_reason") == "manual"


def _manual_off(st):
    """The AC reads off and someone turned it off: nothing is counting down and nothing restores it."""
    return _by_hand(st) and (st.get("switches") or {}).get("ac") is False


def _sequence_mode(st):
    """Use one decision for screen selection and the refresh schedule."""
    sd = st.get("shutdown") or {}
    if _by_hand(st) and (st.get("switches") or {}).get("ac") is not True:
        if _manual_off(st) and st.get("mode") != "on_battery":
            return "manual_off"
        return None
    if sd.get("would"):
        return None
    if sd.get("phase") == "shutting_down":
        if any(info.get("armed") for info in (sd.get("told") or {}).values()):
            return "shutting_down"
    elif sd.get("phase") in ("grid_wait", "restore_failed") and (sd.get("armed") or {}).get("ac") is not False:
        return "restore"
    return None


def _seq(st, n_clients):
    """Which sequence screen the panel shows (Neon M12, preview E approved 2026-12-21), from shutdown.phase. Only
    real steps switch the screen: an unarmed "would" stays on the normal screens."""
    sd = st.get("shutdown") or {}
    ph, uid = sd.get("phase"), (st.get("unit") or {}).get("id") or "?"
    mode = _sequence_mode(st)
    if mode != "shutting_down":
        _told_clients.pop(uid, None)
    if mode == "manual_off":
        return {"mode": "manual_off", "ac_off_at": (sd.get("ac_off_at") or "")[11:16] or "--:--"}
    if mode is None:
        return {}
    now = time.time()
    def ts(iso):
        try:
            return datetime.fromisoformat(iso).timestamp() if iso else None
        except ValueError:
            return None
    if mode == "shutting_down":
        told = {g: i for g, i in (sd.get("told") or {}).items() if i.get("armed")}
        groups = _stages(st)
        starts = {name: ts(info.get("since")) for name, info in told.items()}
        # "All stages told" is true when the last rack has been signaled.
        last_t = max((t for t in starts.values() if t is not None), default=None)
        active = [g for g in groups if g["name"] in told]
        if len(active) == 1:
            who = _stage_label(active[0])
        else:
            who = "every stage" if active and len(active) == len(groups) else "shutdown clients"
        y = max(_told_clients.setdefault(uid, n_clients), n_clients)
        _told_clients[uid] = y
        # AC cut: on grid the cycle comes once every told stage has had its time; on battery at the reserve
        right, right_s = "--:--", "until AC output off"
        plan = st.get("plan") or {}
        grid = (st.get("grid") or {}).get("present")
        if sd.get("hold"):
            right_s = "manual power action"
        elif (sd.get("armed") or {}).get("ac") is False:
            right_s = "AC control disarmed"
        elif sd.get("nut_ok") is False:
            right_s = "NUT not serving"
        elif grid is True:
            # Match Shutdown._cycle_ready: each stage has its own start and grace.
            if active and len(active) == len(groups) and all(t is not None for t in starts.values()):
                deadline = max(starts[g["name"]] + (g.get("shutdown_min") or 0) * 60 + 60 for g in active)
                right = dash.mmss(max(0, deadline - now))
        elif ((grid is False or sd.get("on_battery_since")) and plan.get("left_wh") is not None
              and plan.get("cut_wh") is not None and plan.get("net_cells_w")):
            h = max(0.0, (plan["left_wh"] - plan["cut_wh"]) / plan["net_cells_w"])
            right, right_s = (dash.hm(round(h * 60)) if h >= 1 else dash.mmss(h * 3600)), "until AC output off (est.)"
        return {"mode": "shutting_down", "fsd_at": datetime.fromtimestamp(last_t).strftime("%H:%M") if last_t is not None else "--:--",
                "told_who": who, "ac_cut_txt": (right, right_s), "nut_now": n_clients, "nut_told": y,
                "sec_required": int(sd.get("restore_s") or 900)}   # step 4 "AC back on after N min" (Astra round 3 M-E)
    need = sd.get("restore_s") or 900
    ok_t = ts(sd.get("grid_ok_since"))
    stable = min(need, now - ok_t) if ok_t else 0
    off = ts(sd.get("ac_off_at"))
    r = sd.get("restore") or {}
    nxt = ts(r.get("next_try")) if ph == "restore_failed" else None
    if nxt:   # failed: the big countdown runs to the next round of tries, not a finished wait (Astra round 3 M-E)
        stable = max(0, need - max(0, nxt - now))
    on_at = nxt or (now + need - stable)
    return {"mode": "restore", "ac_off_at": datetime.fromtimestamp(off).strftime("%H:%M") if off else "--:--",
            "sec_stable": int(stable), "sec_required": int(need), "ac_on_at": datetime.fromtimestamp(on_at).strftime("%H:%M"),
            "flickers": sd.get("wait_restarts") or 0}


def _pack_number(pack):
    addr = (pack.get("addr") or pack.get("name") or "").upper()
    if addr in ("FF", "HOST"):
        return -1
    if len(addr) == 2 and all(c in "0123456789ABCDEF" for c in addr):
        return int(addr, 16)
    if addr.startswith("EB ") and len(addr) <= 6 and addr[3:].isdecimal() and int(addr[3:]) < 255:
        return int(addr[3:])
    return 256


def _pack_label(pack):
    """Translate a raw RS485 name only for display. Stored names key the charge history."""
    name = pack.get("name") or pack.get("addr") or "Pack"
    number = _pack_number(pack)
    if number == -1:
        return "HOST"
    if number < 255 and name.upper() == (pack.get("addr") or name).upper():
        return f"EB {number}"
    return name


def _cell_packs(packs):
    # The existing frame fits three groups. Keep the host and both extrema
    # so the displayed minimum and spread cover larger installations too.
    ordered = sorted(packs, key=_pack_number)
    if len(ordered) <= 3:
        return ordered
    low = min(ordered, key=lambda p: min(p["cells"]))
    high = max(ordered, key=lambda p: max(p["cells"]))
    priority = [ordered[0], low, high, *ordered]
    selected = {p.get("addr") or p["name"]: p for p in priority}
    return sorted(list(selected.values())[:3], key=_pack_number)


def _layout(cfg):
    """Read only the supervisor's display request. A layout change needs no restart."""
    panel = cfg.get("epaper") or {}
    layout = panel.get("layout")
    source = (cfg.get("ble") or {}).get("config")
    if panel.get("managed") and source:
        try:
            request = json.loads(Path(source).with_name("display.json").read_text(encoding="utf-8"))
            if isinstance(request, dict):
                layout = request.get("layout")
        except (OSError, ValueError, RecursionError):
            pass
    return layout if layout in ("current", "cells", "strips", "voltages") else "current"


def _last_outage(lo):
    if not lo:
        return "none recorded"
    start = lo.get("since")
    when = datetime.fromisoformat(start or lo["ts"])
    seconds = int(lo.get("seconds") or 0)
    if not start:
        when -= timedelta(seconds=seconds)
    hours, mins = divmod(seconds // 60, 60)
    duration = f"{hours}h {mins:02d}m" if hours else f"{mins}m {seconds % 60:02d}s"
    return f"{when:%b %d %H:%M} · {duration}"


def _points(st):
    """Use the same two-load model and deferred first point as State.nut_view."""
    plan, sd = st.get("plan") or {}, st.get("shutdown") or {}
    groups = _stages(st)
    skip = sd.get("skip") or {}
    left, full = plan.get("left_wh"), plan.get("full_cells_w")
    light = plan.get("net_cells_w") or full
    points = [g.get("wh") for g in groups]
    deferred = len(points) > 1 and skip.get("active") and skip.get("group") == groups[0]["name"]
    if deferred:
        points[0] = points[1]
    out = []
    for i, (group, wh) in enumerate(zip(groups, points), 1):
        minutes = None
        told = (sd.get("told") or {}).get(group["name"]) or {}
        if (left is not None and wh is not None and points[0] is not None and full and full > 0
                and light > 0 and st["grid"].get("present") is not None):
            hours = max(0, left - points[0]) / full + max(0, min(left, points[0]) - wh) / light
            minutes = round(hours * 60)
        suffix = "th" if 11 <= i % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(i % 10, "th")
        out.append(dict(label=f"{i}{suffix}", minutes=minutes, wh=wh,
                        cell=group.get("backup_cell_v"), deferred=bool(i == 1 and deferred),
                        signaled=told.get("armed") is True))
    return out


def _amps(raw):
    # RS485 and history are discharge-positive. The display uses charge-positive.
    if type(raw) in (float, int) and math.isfinite(raw):
        return -raw if raw else 0
    return None


@lru_cache(maxsize=2)
def _history(store, end, fields):
    """Sixty closed wall-clock minutes. Preserve holes and align every pack to the same axis."""
    samples = {key: [None] * 60 for key in fields}
    start = end - timedelta(minutes=60)
    closed = False
    for row in store.minutes(hours=2, limit=121, fields=fields):
        slot = (datetime.fromisoformat(row["ts"]) - start) // timedelta(minutes=1)
        if 0 <= slot < 60:
            closed |= slot == 59
            for key in fields:
                values = row.get(key)
                if isinstance(values, list) and values:
                    samples[key][slot] = _amps(values[0])
    return samples, closed


def _fresh_pack(p):
    # Match State.pack_fresh. Status includes age_s even for an unanswered pack.
    age = p.get("age_s")
    return age is not None and 0 <= age <= 10


def _expected_packs(st):
    # A restarted reader has no live record yet for a silent, previously counted pack.
    packs = {p["name"]: p for p in st.get("packs") or []}
    charge = (st.get("battery") or {}).get("charge") or {}
    for name in charge.get("packs") or {}:
        packs.setdefault(name, {"name": name})
    return sorted(packs.values(), key=_pack_number)


def _pack_rows(st, store):
    packs = _expected_packs(st)
    fields = tuple(p["name"] + ".a" for p in packs)
    samples = {}
    if store is not None and fields:
        try:
            now = datetime.now()
            samples, closed = _history(store, now.replace(second=0, microsecond=0), fields)
            # The five-second ticker can still be committing the last minute.
            # Retry on the next active frame, then cache a genuine gap.
            if not closed and now.second < 10:
                _history.cache_clear()
        except (sqlite3.Error, OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
            # A damaged history row must never prevent a new live frame.
            pass
    rows = []
    for p, key in zip(packs, fields):
        fresh = _fresh_pack(p) and st["links"]["rs485"].get("ok")
        amps = _amps(p.get("cur_a")) if fresh else None
        rows.append(dict(name=_pack_label(p), temp=max(p["temps_c"]) if fresh and p.get("temps_c") else None,
                         cells=(p.get("cells") or []) if fresh else [], amps=amps,
                         trend=samples.get(key, [None] * 60) + [amps]))
    return rows


def to_dash_state(st, cfg, *, store=None, layout=None):
    bat, pw, links = st["battery"], st["power"], st["links"]
    packs = [p for p in st["packs"] if p.get("cells")]
    bar = cfg.get("display", {})
    thr = st.get("thresholds", {})
    temps = [(max(p["temps_c"]), _pack_label(p)) for p in packs if p.get("temps_c")]
    if st["temps"].get("inverter") is not None:
        temps.append((st["temps"]["inverter"], "inverter"))
    hot = max(temps) if temps else (None, "")
    visible = _cell_packs(packs)
    # the header chip says "ONLINE · GRID", which only Bluetooth can tell: its age decides the stale chip
    # (Audit 2026-12-21: fresh RS485 alone kept claiming a live grid with Bluetooth gone)
    newest = links["ble"]["age_s"]
    if st["grid"].get("present") is None and newest is not None and newest < STALE_S:
        newest = None  # awaiting confirmation, use the existing no-data header
    last_out = _last_outage(st.get("last_outage"))
    out = st.get("outage")
    ble_host = bat.get("ble_host") or {}
    ble_rows = [("HOST", ble_host.get("host_packet_voltage", 0), ble_host.get("host_packet_current", 0),
                 ble_host.get("host_packet_temp", 0), ble_host.get("host_packet_electric_percentage", 0))]
    def ble_order(p):
        n = p.get("charging_pack_num")
        return n if type(n) is int else float("inf")

    for p in sorted(bat.get("ble_packs", []), key=ble_order):
        ble_rows.append((f"EB {p.get('charging_pack_num', '?')}", p["charging_pack_voltage"], p["charging_pack_current"],
                         p["charging_pack_temp"], p["charging_pack_battery"]))
    nut_txt, n_clients = _nut_footer(st)
    labels = {g["name"]: _stage_label(g) for g in _stages(st)}
    sd = st.get("shutdown") or {}
    told = sd.get("told") or {}
    out_state = {
        "nut": nut_txt,
        "mode": st["mode"] if st["mode"] in dash.SCREENS else "normal",
        "name": " · ".join(x for x in (st["site"].get("name"), (st.get("unit") or {}).get("name")) if x).upper(),
        "batt_v": bat["v"] if bat["v"] is not None else ble_host.get("host_packet_voltage"),
        "soc_pct": bat.get("soc_ble") if bat.get("soc_ble") is not None else "--",
        "est_pct": (bat.get("charge") or {}).get("total_pct"),
        "full_v": bar.get("full_v", 54.4), "empty_v": bar.get("empty_v", 48.0),
        "shutdown_v": thr.get("shutdown_v"), "shutdown_cell_v": thr.get("shutdown_cell_v"),
        # Wh-based stages (2026-12-15 thresholds): the first stage's point replaces the old volt threshold
        **({"first_label": _stage_label(g0 := st["plan"]["groups"][0]),
            "first_wh": g0.get("wh"), "first_cell_v": g0.get("backup_cell_v")}
           if ((st.get("plan") or {}).get("groups")) else {}),
        "cell_floor_v": thr.get("cell_floor_v", 2.80),
        "min_to_shutdown": round((st.get("plan") or {})["to_first_h"] * 60) if (st.get("plan") or {}).get("to_first_h") is not None else None,
        "load_w": pw.get("load_w"), "in_w": pw.get("in_w"),
        # every fresh pack, not just the first (Neon QA 2026-12-21)
        "batt_a": -st["pack_current_a"] if st.get("pack_current_a") is not None else 0,
        "ups_mode": st["grid"].get("ups_mode"),
        "max_temp_c": hot[0] if hot[0] is not None else "--", "max_temp_where": hot[1],
        "cells": [(_pack_label(p), [c / 1000 for c in p["cells"]]) for p in visible] or None,
        "pack_info": [f"{p['pack_mv'] / 1000:.1f} V  {-p['cur_a']:+.1f} A  {max(p['temps_c'])} °C" for p in visible],
        "packs": ble_rows[:4],
        "cell_min_v": (bat["cell_min"] or 0) / 1000,
        "hosts_up": None, "hosts_total": None,
        "links": [(label, _age_txt(links[k]["age_s"]), links[k]["ok"])
                  for k, label in (("rs485", "RS485"), ("ble", "Bluetooth"))
                  if st.get("capabilities", {}).get(k, True)],
        "last_outage": last_out, "pi_ip": st["pi"].get("ip", "?"),
        "updated": datetime.now().strftime("%H:%M:%S"),
        "stale_since": (datetime.fromtimestamp(time.time() - newest).strftime("%H:%M")
                        if newest is None or newest >= STALE_S else None) if newest is not None else "start",
        "grid_lost_at": out["since"][11:19] if out else "",
        "sec_on_battery": out["seconds"] if out else 0,
        "ac_off": _manual_off(st) or (sd.get("phase") == "ac_off" and not sd.get("would")),
        "manual_off": _manual_off(st), "grid": st["grid"].get("present"),
        "stages_told": [labels.get(name, "Stage") for name, info in told.items() if info.get("armed")],
        **_seq(st, n_clients),
    }
    # a routine frame: labeled with the minute it was taken instead of a running clock
    out_state["active"] = _active(st)
    out_state["snapshot"] = not out_state["active"] and not out_state["stale_since"]
    if (st.get("capabilities", {}).get("rs485", bool(st["packs"])) and
            out_state["mode"] in ("normal", "on_battery") and not out_state["ac_off"]):
        layout = layout or _layout(cfg)
        armed, safety = sd.get("armed") or {}, st.get("safety") or {}
        rows = _pack_rows(st, store if layout in ("current", "strips") else None)
        if out_state["stale_since"] or not links["ble"].get("ok"):
            out_state.update(load_w=None, in_w=None, soc_pct="--")
        points = _points(st)
        if out_state["stale_since"] or not links["ble"].get("ok") or not all(r["cells"] for r in rows) or not rows:
            for point in points:
                point["minutes"] = None
        out_state.update(layout=layout, pack_rows=rows, stages=points, nut_armed=armed.get("nut"),
                         ac_armed=armed.get("ac"), monitor_ok=safety.get("ok"),
                         nut_ok=safety.get("nut_ok", sd.get("nut_ok")), spread_limit_mv=thr.get("spread_warn_mv", 20))
    return out_state


def unit_state(st, cfg):
    """One unit's column and load-table values for the two-unit frame."""
    u = to_dash_state(st, cfg)
    meta = st.get("unit") or {}
    plan = st.get("plan") or {}
    groups = plan.get("groups") or []
    first = max(groups, key=lambda g: g["wh"]) if groups else None
    full = plan.get("full_wh")
    to_cut = None
    if plan.get("to_first_h") is not None and first and plan.get("net_cells_w"):
        to_cut = round(plan["to_first_h"] * 60 + (first["wh"] - plan["cut_wh"]) / plan["net_cells_w"] * 60)
    bat = st["battery"]
    low = bat.get("low") or {}
    low_pack = next((p for p in st["packs"] if p["name"] == low.get("pack")), {"name": low.get("pack")})
    a = u.get("batt_a") or 0
    partner = (st.get("charging") or {}).get("source") == "other"
    u.update(
        id=meta.get("id") or "?",
        label=" · ".join(x for x in (meta.get("short_code") or meta.get("id"), meta.get("name")) if x).upper(),
        tick=(first["wh"] / full) if first and full else None,
        first_label=_stage_label(first) if first else "Stage",
        min_to_cut=to_cut,
        low_at=f"{_pack_label(low_pack)} #{low['cell']}" if low.get("pack") else None,
        spread_mv=round(bat["cell_max"] - bat["cell_min"]) if bat.get("cell_max") is not None and bat.get("cell_min") is not None else None,
        batt_txt=(f"{'+' if a >= 0 else '−'}{abs(a):.1f} A " + ("from partner" if partner and a > 0.2 else
                  "charging" if a > 0.2 else "discharging" if a < -0.2 else "idle")),
        mode_txt="--" if u.get("ups_mode") is None else "UPS passthrough" if u["ups_mode"] else "Inverter",
    )
    if st.get("mode") == "on_battery":
        u["mode_txt"] = "Inverter"
    if u["manual_off"]:
        u["mode_txt"] = "AC off by hand"
    u["links"] = [(n, a_, ok) for n, a_, ok in u["links"]]
    return u


def multi_state(statuses, cfgs):
    us = [unit_state(st, c) for st, c in zip(statuses, cfgs)]
    first = statuses[0]
    on = [st for st in statuses if st.get("mode") == "on_battery"]
    outs = [st["outage"] for st in on if st.get("outage")]
    out = max(outs, key=lambda o: o.get("seconds") or 0) if outs else None
    pairs = [((st.get("unit") or {}).get("pair")) for st in statuses]
    lo = max((st.get("last_outage") for st in statuses if st.get("last_outage")), key=lambda x: x.get("ts", ""), default=None)
    last_out = _last_outage(lo)
    clients = sum(len(v) for st in statuses for v in (((st.get("links") or {}).get("nut") or {}).get("clients") or {}).values())
    nut_on = any(((st.get("links") or {}).get("nut") or {}).get("enabled") for st in statuses)
    stale = [(st["links"]["ble"]["age_s"], u["stale_since"])
             for st, u in zip(statuses, us) if u.get("stale_since")]
    stale_since = max(stale, key=lambda x: float("inf") if x[0] is None else x[0])[1] if stale else None
    active = any(u["active"] for u in us)
    return {
        "name": (first["site"].get("name") or "").upper(),
        "paired": any(p and pairs.count(p) > 1 for p in pairs),
        "mode": "on_battery" if on else "normal",
        "sec_on_battery": (out or {}).get("seconds") or 0,
        "grid_lost_at": (out or {}).get("since", "")[11:19],
        "stale_since": stale_since, "active": active, "snapshot": not active and not stale_since,
        "nut": f"NUT  {clients} client{'s' if clients != 1 else ''}" if nut_on else "NUT  not set up yet",
        "last_outage": last_out, "pi_ip": first["pi"].get("ip", "?"),
        "updated": datetime.now().strftime("%H:%M:%S"),
        "units": us,
    }


ROUTINE_S = 60


def _active(st):
    """Only real outages, sequences and in-progress manual actions need a running clock."""
    job = st.get("ac_job") or {}
    return (st["grid"].get("present") is False or st.get("mode") == "on_battery" or bool(st.get("outage"))
            or _sequence_mode(st) in ("shutting_down", "restore")
            or bool((st.get("shutdown") or {}).get("hold")) or bool(job and not job.get("ended")))


def _cadence(st):
    """Compare status transitions, never ages, timestamps or fluctuating meter values."""
    sd, links = st.get("shutdown") or {}, st["links"]
    switches, safety = st.get("switches") or {}, st.get("safety") or {}
    grid = st["grid"].get("present")
    ble, rs = links.get("ble") or {}, links.get("rs485") or {}
    age = ble.get("age_s")
    phase = sd.get("phase")
    manual_off = _manual_off(st)
    job = st.get("ac_job") or {}
    active = _active(st)
    key = (active, grid, st.get("mode"), phase, manual_off, sd.get("would"), (sd.get("armed") or {}).get("ac"),
           (sd.get("armed") or {}).get("nut"), (sd.get("skip") or {}).get("active"),
           tuple((p["name"], _fresh_pack(p) and bool(p.get("cells"))) for p in _expected_packs(st)),
           tuple(sorted((k, v.get("armed")) for k, v in (sd.get("told") or {}).items())),
           switches.get("ac"), switches.get("dc"), switches.get("ac_conflict"), switches.get("dc_conflict"),
           ble.get("ok"), age is None or age >= STALE_S, rs.get("ok"),
           (st.get("capabilities") or {}).get("rs485"), safety.get("ok"), safety.get("nut_ok"),
           (st.get("protection") or {}).get("state"), job.get("phase"),
           (links.get("nut") or {}).get("enabled"), sd.get("nut_ok"),
           bool((sd.get("restore") or {}).get("failed")), bool((sd.get("cut") or {}).get("failed")))
    return active, key


def _png(key, sample, render, max_age, layout=None):
    """Check every poll. Reuse only routine images, including their actual snapshot time."""
    with _lock:
        c = _cache.setdefault(key, {})
        now = time.monotonic()
        if c and c.get("layout") == layout and 0 <= now - c["checked"] <= max_age:
            return c["png"], c["frame_at"]
        statuses = sample()
        events = [_cadence(st) for st in statuses]
        if (max_age >= 0 and c and c.get("layout") == layout and not any(active for active, _ in events)
                and events == c["events"] and 0 <= now - c["t"] < ROUTINE_S):
            c["checked"] = now
            return c["png"], c["frame_at"]
        # Keep the last shared cell axis with its own successfully rendered
        # frame. Changing layouts or losing all readings resets the range.
        prior = c.get("cell_range") if c.get("layout") == layout else None
        img, cell_range = render(statuses, prior)
        buf = io.BytesIO()
        img.convert("L").save(buf, "PNG")
        c.update(t=now, checked=now, events=events, layout=layout, cell_range=cell_range, png=buf.getvalue(),
                 frame_at=datetime.now().isoformat(timespec="seconds"))
        return c["png"], c["frame_at"]


def png_multi(units, max_age=0.75):
    """A transition on any unit wakes the shared panel."""
    return _png("__multi__", lambda: [u.state.status() for u in units],
                lambda states, _: (dash.render_multi(multi_state(states, [u.cfg for u in units])), None), max_age)


def png(state_fn, cfg, max_age=0.75):
    # The web handler passes State.status. Reuse that unit's existing read interface.
    store = getattr(getattr(state_fn, "__self__", None), "store", None)
    layout = _layout(cfg)

    def render(states, prior):
        frame = to_dash_state(states[0], cfg, store=store, layout=layout)
        if frame.get("layout") in ("cells", "voltages"):
            frame["cell_range"] = dash.voltage_range(frame, prior)
        return dash.render(frame), frame.get("cell_range")

    return _png((cfg.get("unit") or {}).get("id"), lambda: [state_fn()], render, max_age, layout)
