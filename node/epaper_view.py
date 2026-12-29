"""Build the e-paper frame from live status: the exact image the panel should show.

The web page shows this same PNG, so a frozen, blank or unpowered panel can be
spotted by comparing it with the page.
"""

import io
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "epaper"))
import dash  # noqa: E402

STALE_S = 60
_cache = {}   # unit id -> {"t", "png", "frame_at"}
_lock = threading.Lock()


def _age_txt(s):
    if s is None:
        return "never"
    return f"{int(s)} s" if s < 90 else f"{int(s // 60)} m"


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


def _seq(st, n_clients):
    """Which sequence screen the panel shows (Neon M12, preview E approved 2026-12-21), from shutdown.phase. Only
    real steps switch the screen: an unarmed "would" stays on the normal screens."""
    sd = st.get("shutdown") or {}
    ph, uid = sd.get("phase"), (st.get("unit") or {}).get("id") or "?"
    if ph != "shutting_down" or sd.get("would"):
        _told_clients.pop(uid, None)
    if sd.get("would") or ph not in ("shutting_down", "grid_wait", "restore_failed"):
        return {}
    now = time.time()
    def ts(iso):
        try:
            return datetime.fromisoformat(iso).timestamp() if iso else None
        except ValueError:
            return None
    if ph == "shutting_down":
        told = {g: i for g, i in (sd.get("told") or {}).items() if i.get("armed")}
        if not told:
            return {}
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
    if (sd.get("armed") or {}).get("ac") is False:
        return {}  # the automatic restore screen would promise a switch that cannot occur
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


def to_dash_state(st, cfg):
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
    lo = st.get("last_outage")
    last_out = "none recorded"
    if lo:
        secs = lo.get("seconds", 0)
        last_out = f"{lo['ts'][5:10].replace('-', '/')} {lo['ts'][11:16]}  ·  {secs // 60} m {secs % 60:02d} s"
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
    return {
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
        "packs": ble_rows[:3],  # a fourth Bluetooth row would overwrite the footer
        "cell_min_v": (bat["cell_min"] or 0) / 1000,
        "hosts_up": None, "hosts_total": None,
        "links": [(label, _age_txt(links[k]["age_s"]), links[k]["ok"])
                  for k, label in (("rs485", "RS485"), ("ble", "BLE"))
                  if st.get("capabilities", {}).get(k, True)],
        "last_outage": last_out, "pi_ip": st["pi"].get("ip", "?"),
        "updated": datetime.now().strftime("%H:%M:%S"),
        "stale_since": (datetime.fromtimestamp(time.time() - newest).strftime("%H:%M")
                        if newest is None or newest >= STALE_S else None) if newest is not None else "start",
        "grid_lost_at": out["since"][11:19] if out else "",
        "sec_on_battery": out["seconds"] if out else 0,
        "ac_off": sd.get("phase") == "ac_off" and not sd.get("would"),
        "stages_told": [labels.get(name, "Stage") for name, info in told.items() if info.get("armed")],
        **_seq(st, n_clients),
    }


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
    last_out = "none recorded"
    if lo:
        secs = lo.get("seconds", 0)
        last_out = f"{lo['ts'][5:10].replace('-', '/')} {lo['ts'][11:16]}  ·  {secs // 60} m {secs % 60:02d} s"
    clients = sum(len(v) for st in statuses for v in (((st.get("links") or {}).get("nut") or {}).get("clients") or {}).values())
    nut_on = any(((st.get("links") or {}).get("nut") or {}).get("enabled") for st in statuses)
    stale = [(st["links"]["ble"]["age_s"], u["stale_since"])
             for st, u in zip(statuses, us) if u.get("stale_since")]
    return {
        "name": (first["site"].get("name") or "").upper(),
        "paired": any(p and pairs.count(p) > 1 for p in pairs),
        "mode": "on_battery" if on else "normal",
        "sec_on_battery": (out or {}).get("seconds") or 0,
        "grid_lost_at": (out or {}).get("since", "")[11:19],
        "stale_since": max(stale, key=lambda x: float("inf") if x[0] is None else x[0])[1] if stale else None,
        "nut": f"NUT  {clients} client{'s' if clients != 1 else ''}" if nut_on else "NUT  not set up yet",
        "last_outage": last_out, "pi_ip": first["pi"].get("ip", "?"),
        "updated": datetime.now().strftime("%H:%M:%S"),
        "units": us,
    }


def png_multi(units, max_age=5):
    """The one frame a Pi with several units shows (its panel is shared)."""
    with _lock:
        c = _cache.setdefault("__multi__", {"t": 0, "png": None, "frame_at": None})
        if c["png"] is None or time.time() - c["t"] > max_age:
            st = multi_state([u.state.status() for u in units], [u.cfg for u in units])
            img = dash.render_multi(st)
            buf = io.BytesIO()
            img.convert("L").save(buf, "PNG")
            c.update(t=time.time(), png=buf.getvalue(), frame_at=datetime.now().isoformat(timespec="seconds"))
        return c["png"], c["frame_at"]


def png(state_fn, cfg, max_age=5):
    with _lock:
        c = _cache.setdefault((cfg.get("unit") or {}).get("id"), {"t": 0, "png": None, "frame_at": None})
        if c["png"] is None or time.time() - c["t"] > max_age:
            st = state_fn()
            img = dash.render(to_dash_state(st, cfg))
            buf = io.BytesIO()
            img.convert("L").save(buf, "PNG")
            c.update(t=time.time(), png=buf.getvalue(), frame_at=datetime.now().isoformat(timespec="seconds"))
        return c["png"], c["frame_at"]
