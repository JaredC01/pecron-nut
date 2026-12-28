"""800x480 e-paper dashboard for the Waveshare 3.97" e-Paper HAT+.

Pure black and white (mode "1"): partial refresh is 1-bit, so nothing here
depends on the 4 gray levels. render(st) returns the full frame; the bridge
will later send only the changed regions as partial refreshes.

Screens by st["mode"]: normal, on_battery, shutting_down, restore.
st["cells"] is None until RS485 data exists; then the cell band shows a
per-pack table from Bluetooth instead.
"""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

W, H = 800, 480
BLACK, WHITE = 0, 1
M = 16                      # outer margin
FONT_DIR = Path(__file__).resolve().parent / "fonts"
_fonts = {}


def fv(v):
    """Battery volts, or dashes when no reading (Neon QA 2026-12-21: None crashed the on-battery screens)."""
    return f"{v:.2f} V" if isinstance(v, (int, float)) else "--.-- V"


def F(size, bold=False):
    key = (size, bold)
    if key not in _fonts:
        # all text uses the bold face: thin strokes are hard to read on the real panel
        name = "DejaVuSans-Bold.ttf"
        _fonts[key] = ImageFont.truetype(str(FONT_DIR / name), size)
    return _fonts[key]


def T(d, x, y, s, size=20, bold=False, fill=BLACK, anchor="la"):
    d.text((x, y), s, font=F(size, bold), fill=fill, anchor=anchor)
    return d.textlength(s, font=F(size, bold))


def TF(d, x, y, s, size, maxw, anchor="la", min_size=13):
    """Like T, but shrinks the font until the text fits in maxw pixels."""
    while size > min_size and d.textlength(s, font=F(size)) > maxw:
        size -= 1
    return T(d, x, y + (18 - size) // 2 if size < 18 else y, s, size, anchor=anchor)


def pair_size(d, left, right, size, min_size):
    """Largest size at which left and right share one line with a gap between them."""
    while size > min_size and d.textlength(left, font=F(size)) + d.textlength(right, font=F(size)) + 24 > W - 2 * M:
        size -= 1
    return size


def watts(w):
    return f"{w:,} W" if w is not None else "-- W"


def hm(minutes):
    h, m = divmod(int(minutes), 60)
    return f"{h} h {m:02d} m" if h else f"{m} m"


def mmss(seconds):
    m, s = divmod(int(seconds), 60)
    return f"{m}:{s:02d}"


def bar(d, x0, y0, x1, y1, frac, tick=None):
    """Outlined bar filled to frac; optional tick (0-1) for a threshold."""
    d.rectangle((x0, y0, x1, y1), outline=BLACK, width=2)
    frac = max(0.0, min(1.0, frac))
    if frac > 0:
        d.rectangle((x0 + 4, y0 + 4, x0 + 4 + (x1 - x0 - 8) * frac, y1 - 4), fill=BLACK)
    if tick is not None:
        tx = x0 + (x1 - x0) * tick
        d.polygon([(tx - 7, y1 + 9), (tx + 7, y1 + 9), (tx, y1 + 1)], fill=BLACK)


def charge_frac(st):
    """Battery bar fill: our estimated charge (counted current since the last full
    charge); the old voltage scale only until the estimate exists."""
    if st.get("est_pct") is not None:
        return st["est_pct"] / 100
    bv = st.get("batt_v") or st["empty_v"]
    return (bv - st["empty_v"]) / (st["full_v"] - st["empty_v"])


def charge_text(st):
    e = st.get("est_pct")
    return (f"{e:.0f} % estimated  ·  {st['soc_pct']} % reported" if e is not None
            else f"{st['soc_pct']} % reported (not used for shutdown)")


def kv_rows(d, x0, x1, y, rows, size=20, pitch=29):
    for k, v in rows:
        T(d, x0, y, k, size)
        T(d, x1, y, v, size, bold=True, anchor="ra")
        y += pitch
    return y


def checkbox(d, x, y, state, s=26):
    """state: done (filled), active (half), todo (empty)."""
    d.rectangle((x, y, x + s, y + s), outline=BLACK, width=3)
    if state == "done":
        d.rectangle((x + 6, y + 6, x + s - 6, y + s - 6), fill=BLACK)
    elif state == "active":
        d.polygon([(x + 6, y + s - 6), (x + s - 6, y + 6), (x + s - 6, y + s - 6)], fill=BLACK)


# ---- header / banner -------------------------------------------------------

def header_normal(d, st):
    chip = "ONLINE  ·  GRID" if not st.get("stale_since") else f"NO DATA SINCE {st['stale_since']}"
    tw = d.textlength(chip, font=F(24, True))
    # site · unit name: shrink to fit beside the chip, then shorten with an ellipsis
    room, name, size = W - M - tw - 32 - 14 - M, st["name"], 30
    while size > 20 and d.textlength(name, font=F(size, True)) > room:
        size -= 1
    while len(name) > 4 and d.textlength(name, font=F(size, True)) > room:
        name = name[:-2].rstrip() + "…"
    T(d, M, 14 + (30 - size) // 2, name, size, bold=True)
    d.rounded_rectangle((W - M - tw - 32, 10, W - M, 52), radius=8, fill=BLACK)
    T(d, W - M - 16, 18, chip, 24, bold=True, fill=WHITE, anchor="ra")
    d.line((0, 62, W, 62), fill=BLACK, width=3)


def banner(d, title, sub, right_big, right_small):
    d.rectangle((0, 0, W, 118), fill=BLACK)
    big = pair_size(d, title, right_big, 56, 36)
    y = 12 + (56 - big) // 2
    T(d, M, y, title, big, bold=True, fill=WHITE)
    T(d, W - M, y, right_big, big, bold=True, fill=WHITE, anchor="ra")
    small = pair_size(d, sub, right_small, 20, 13)
    y = 82 + (20 - small) // 2
    T(d, M, y, sub, small, fill=WHITE)
    T(d, W - M, y, right_small, small, fill=WHITE, anchor="ra")


# ---- footer (all screens) --------------------------------------------------

def footer(d, st):
    y = 408
    d.line((0, y, W, y), fill=BLACK, width=2)
    nut = st.get("nut") or (f"NUT  {st['hosts_up']} of {st['hosts_total']} clients" if st.get("hosts_total") is not None
                            else "NUT  not set up yet")
    last = f"Last outage {st['last_outage']}"
    size = pair_size(d, nut, last, 20, 13)
    ty = y + 10 + (20 - size) // 2
    T(d, M, ty, nut, size, bold=True)
    T(d, W - M, ty, last, size, anchor="ra")
    x = M
    for name, age, ok in st["links"]:
        mark = "●" if ok else "✕"
        x += T(d, x, y + 40, f"{mark} {name} {age}", 18) + 22
    T(d, W - M, y + 40, f"{st['pi_ip']}  ·  updated {st['updated']}", 18, anchor="ra")


# ---- normal ----------------------------------------------------------------

def battery_panel(d, st, y=72):
    T(d, M, y + 4, "BATTERY", 18)
    bv = st.get("batt_v")
    w = T(d, M, y + 22, f"{bv:.2f}" if bv is not None else "--.--", 80, bold=True)
    T(d, M + w + 8, y + 58, "V", 40, bold=True)
    TF(d, M, y + 112, charge_text(st), 18, 388 - M)
    sv = st.get("shutdown_v")
    bar(d, M, y + 142, 388, y + 166, charge_frac(st))
    if sv and st.get("min_to_shutdown") is not None:
        msg = f"Shutdown at {sv:.1f} V  ·  about {hm(st['min_to_shutdown'])}"
    elif sv:
        msg = f"Shutdown at {sv:.1f} V"
    elif st.get("first_wh"):
        label = st.get("first_label") or "Shutdown"
        msg = f"{label} shutdown at {st['first_wh']:,.0f} Wh"
        if st.get("min_to_shutdown") is not None:
            duration = hm(st["min_to_shutdown"])
            msg += f"  ·  about {duration}"
            if d.textlength(msg, font=F(14)) > 388 - M:
                msg = f"{label} shutdown {st['first_wh']:,.0f} Wh · ~{duration}"
    else:
        msg = "Shutdown threshold not set yet"
    TF(d, M, y + 180, msg, 18, 388 - M)


def power_panel(d, st, y=72):
    x0, x1 = 420, W - M
    T(d, x0, y + 4, "LOAD", 18)
    T(d, x0, y + 22, watts(st["load_w"]), 64, bold=True)
    a = st.get("batt_a") or 0
    sign = "+" if a >= 0 else "−"
    state = "charging" if a > 0.2 else "discharging" if a < -0.2 else "idle"
    kv_rows(d, x0, x1, y + 96, [
        ("Grid in", watts(st["in_w"])),
        ("Battery", f"{sign}{abs(a):.1f} A {state}"),
        ("Mode", "--" if st.get("ups_mode") is None else "UPS passthrough" if st["ups_mode"] else "Inverter"),
        ("Hottest", f"{st['max_temp_c']} °C ({st['max_temp_where']})"),
    ], size=20, pitch=26)


def cell_band(d, st, y=286):
    cells = st["cells"]
    if cells is None:
        return pack_table(d, st, y)
    allv = [v for _, c in cells for v in c]
    # real LFP scale, the same as the web page (CELL_FLOOR / CELL_TOP in app.js): equal
    # cells draw at equal height in every pack. 2.80 V is a placeholder until the
    # rundown test finds the unit's own cutoff.
    lo, hi = st.get("cell_floor_v", 2.80), st.get("cell_top_v", 3.65)
    low_pack, low_idx = min(((p, i) for p, (_, c) in enumerate(cells) for i in range(len(c))),
                            key=lambda pi: cells[pi[0]][1][pi[1]])
    T(d, M, y, "CELLS  ·  RS485", 18)
    T(d, W - M, y, f"Lowest {min(allv):.3f} V ({cells[low_pack][0]} #{low_idx + 1})  ·  "
                   f"spread {round((max(allv) - min(allv)) * 1000)} mV", 18, bold=True, anchor="ra")
    gw, gap = 248, 12
    for p, (name, c) in enumerate(cells):
        x0 = M + p * (gw + gap)
        nw = T(d, x0, y + 28, name, 16, bold=True)
        TF(d, x0 + gw, y + 28, st["pack_info"][p], 16, gw - nw - 10, anchor="ra")
        pitch = gw / len(c)
        top, base = y + 52, y + 104
        for i, v in enumerate(c):
            bx = x0 + i * pitch
            h = 4 + (base - top - 4) * min(1, max(0, (v - lo) / (hi - lo)))
            d.rectangle((bx + 1, base - h, bx + pitch - 2, base), fill=BLACK)
            if (p, i) == (low_pack, low_idx):
                cx = bx + pitch / 2
                d.polygon([(cx - 6, base + 12), (cx + 6, base + 12), (cx, base + 4)], fill=BLACK)


def pack_table(d, st, y=286):
    T(d, M, y, "PACKS  ·  BLUETOOTH", 18)
    T(d, W - M, y, "Cell data starts once RS485 is connected", 18, anchor="ra")
    cols = [M, 230, 390, 540, W - M]
    heads = ["", "Voltage", "Current", "Temp", "Reported"]
    for i, h in enumerate(heads):
        T(d, cols[i], y + 26, h, 16, anchor="ra" if i else "la")
    d.line((M, y + 46, W - M, y + 46), fill=BLACK, width=1)
    for r, (name, v, a, t, soc) in enumerate(st["packs"]):
        yy = y + 52 + r * 25
        T(d, cols[0], yy, name, 19, bold=True)
        sign = "+" if a >= 0 else "−"
        for i, s in enumerate([f"{v:.2f} V", f"{sign}{abs(a):.1f} A", f"{t} °C", f"{soc} %"], 1):
            T(d, cols[i], yy, s, 19, anchor="ra")


def render_normal(d, st):
    header_normal(d, st)
    battery_panel(d, st)
    d.line((404, 76, 404, 268), fill=BLACK, width=1)
    power_panel(d, st)
    d.line((0, 276, W, 276), fill=BLACK, width=2)
    cell_band(d, st)


# ---- events ----------------------------------------------------------------

def render_on_battery(d, st):
    told = [g for g in st.get("stages_told") or [] if g]
    banner(d, "ON BATTERY", f"Grid lost {st['grid_lost_at'][:5]}  ·  told: {', '.join(told)}" if told
           else f"Grid lost at {st['grid_lost_at']}  ·  NUT clients see: on battery",
           mmss(st["sec_on_battery"]), "on battery for")
    y = 134
    off = st.get("ac_off")
    T(d, M, y, "AC OUTPUT" if off else "SHUTDOWN IN ABOUT", 18)
    mts = st.get("min_to_shutdown")
    estimate = hm(mts) if mts is not None else "--"
    TF(d, M, y + 20, "Off" if off else estimate, 72, 388 - M)
    sv, sc = st.get("shutdown_v"), st.get("shutdown_cell_v")
    if off:
        why = "Waiting for utility power"
    elif sv and sc:
        why = f"at {sv:.1f} V or a cell at {sc:.2f} V"
    elif st.get("first_wh"):
        why = (f"{st.get('first_label') or 'Shutdown'} at {st['first_wh']:,.0f} Wh"
               + (f" or a cell at {st['first_cell_v']:.2f} V" if st.get("first_cell_v") else ""))
    else:
        why = "Shutdown thresholds not set yet"
    TF(d, M, y + 104, why, 18, 388 - M)
    bar(d, M, y + 136, 388, y + 162, charge_frac(st))
    d.line((404, y, 404, 392), fill=BLACK, width=1)
    kv_rows(d, 420, W - M, y + 4, [
        ("Battery", fv(st.get('batt_v'))),
        ("Lowest cell", f"{st['cell_min_v']:.3f} V"),
        ("Load", watts(st["load_w"])),
        ("Current", f"−{abs(st['batt_a']):.1f} A"),
        ("Grid in", watts(st["in_w"])),
        ("Est. charge", f"{st['est_pct']:.0f} %" if st.get("est_pct") is not None else f"{st['soc_pct']} % rep."),
    ], size=24, pitch=40)


def render_shutting_down(d, st):
    # preview E (approved 2026-12-21): the node can't know how many machines a stage has, only how many NUT
    # clients are still logged in; "of Y" = the count when the shutdown screen first showed
    who = st.get("told_who", "Server Rack")
    right, right_s = st.get("ac_cut_txt") or (mmss(st.get("sec_to_ac_cut") or 0), "until AC output off")
    title = "All stages" if who == "every stage" else who[:1].upper() + who[1:]
    banner(d, "SHUTTING DOWN", f"{title} told at {st['fsd_at']}", right, right_s)
    y = 140
    steps = [
        ("done", f"Shutdown signal sent to {who} ({st['fsd_at']})"),
        ("active", f"NUT clients still connected: {st.get('nut_now', 0)} of {st.get('nut_told', 0)}"),
        ("todo", f"AC output off, battery kept in reserve"),
        ("todo", f"AC back on after {st['sec_required'] // 60} min of stable grid"),
    ]
    for state, s in steps:
        checkbox(d, M, y + 2, state)
        TF(d, M + 44, y, s, 26, W - 2 * M - 44)
        y += 48
    d.line((0, 340, W, 340), fill=BLACK, width=1)
    T(d, M, 354, f"Battery {fv(st.get('batt_v'))}   ·   lowest cell {st['cell_min_v']:.3f} V   ·   "
                 f"load {watts(st['load_w'])}", 22)


def render_restore(d, st):
    banner(d, "GRID BACK", f"AC output off since {st['ac_off_at']}  ·  waiting for stable grid",
           st["ac_on_at"], "AC on at")
    y = 134
    T(d, M, y, "AC ON IN", 18)
    T(d, M, y + 18, mmss(st["sec_required"] - st["sec_stable"]), 96, bold=True)
    bar(d, M, y + 140, 388, y + 166, st["sec_stable"] / st["sec_required"])
    TF(d, M, y + 178, f"Stable {mmss(st['sec_stable'])} of {mmss(st['sec_required'])}  ·  dropout restarts", 18, 388 - M)
    d.line((404, y, 404, 392), fill=BLACK, width=1)
    kv_rows(d, 420, W - M, y + 4, [
        ("Grid in", f"{watts(st['in_w'])}"),
        ("Battery", fv(st.get('batt_v'))),
        ("Lowest cell", f"{st['cell_min_v']:.3f} V"),
        ("Timer restarts", f"{st['flickers']}"),
        ("Reported", f"{st['soc_pct']} %"),
    ], size=24, pitch=40)


SCREENS = {
    "normal": render_normal,
    "on_battery": render_on_battery,
    "shutting_down": render_shutting_down,
    "restore": render_restore,
}


# ---- two or more units on one Pi (user, 2026-12-16) -------------------------
# Top: a battery column per unit; middle: one LOAD table with a column per unit; footer: NUT, last outage,
# each unit's link ages, IP and update time. No cell bars. A one-unit Pi keeps the frames above.

def _bat_col(d, u, x0, x1, y, on_batt):
    T(d, x0, y + 8, u["label"], 18, bold=True)
    T(d, x1, y + 10, "BATTERY", 15, anchor="ra")
    bv = u.get("batt_v")
    w = T(d, x0, y + 30, f"{bv:.2f}" if bv is not None else "--.--", 56, bold=True)
    T(d, x0 + w + 6, y + 56, "V", 28, bold=True)
    TF(d, x0, y + 94, charge_text(u), 16, x1 - x0)
    bar(d, x0, y + 118, x1, y + 136, charge_frac(u), u.get("tick"))
    t1, tc = u.get("min_to_shutdown"), u.get("min_to_cut")
    if t1 is None:
        msg = "Shutdown thresholds not set yet"
    else:
        msg = f"{u.get('first_label', 'Hosts')} shut down in {hm(t1) if t1 > 0 else 'now'}" + (f"  ·  AC cut {hm(tc)}" if tc is not None and not on_batt else "")
    if on_batt and t1 is not None:
        tw = min(d.textlength(msg, font=F(16)), x1 - x0)
        d.rectangle((x0 - 3, y + 148, x0 + tw + 5, y + 170), fill=BLACK)
        T(d, x0 + 1, y + 150, msg, 16, fill=WHITE)
    else:
        TF(d, x0, y + 150, msg, 16, x1 - x0)
    low = f"Lowest {u['cell_min_v']:.3f} V" + (f" ({u['low_at']})" if u.get("low_at") else "") + \
        (f"  ·  spread {u['spread_mv']} mV" if u.get("spread_mv") is not None else "")
    TF(d, x0, y + 174, low if u.get("cell_min_v") else "No cell data yet", 16, x1 - x0)


def render_multi(st):
    """st = {"name", "paired", "mode", "sec_on_battery", "stale_since", "units": [unit dicts], "nut", "last_outage",
    "grid_lost_at", "pi_ip", "updated"}; each unit dict is like a one-unit state plus id, label, tick, min_to_cut,
    first_label, low_at, spread_mv, mode_txt."""
    img = Image.new("1", (W, H), WHITE)
    d = ImageDraw.Draw(img)
    us = st["units"]
    on_batt = st["mode"] == "on_battery"
    chip = (f"ON BATTERY {mmss(st['sec_on_battery'])}" if on_batt else
            f"NO DATA SINCE {st['stale_since']}" if st.get("stale_since") else "ONLINE  ·  GRID")
    tw = d.textlength(chip, font=F(22, True))
    name = st["name"] + (f"  ·  {len(us)} UNITS" + (", PAIRED" if st.get("paired") else ""))
    room, size = W - M - tw - 28 - 14 - M, 26
    while size > 16 and d.textlength(name, font=F(size, True)) > room:
        size -= 1
    T(d, M, 14 + (26 - size) // 2, name, size, bold=True)
    d.rounded_rectangle((W - M - tw - 28, 10, W - M, 48), radius=8, fill=BLACK)
    T(d, W - M - 14, 17, chip, 22, bold=True, fill=WHITE, anchor="ra")
    d.line((0, 58, W, 58), fill=BLACK, width=3)
    # battery columns (two shown; a third or later unit is left to the web page)
    shown = us[:2]
    cw = W // len(shown)
    for i, u in enumerate(shown):
        x0 = i * cw + M
        _bat_col(d, u, x0, (i + 1) * cw - M, 58, on_batt)
        if i:
            d.line((i * cw, 60, i * cw, 262), fill=BLACK, width=2)
    d.line((0, 264, W, 264), fill=BLACK, width=2)
    # load table
    y = 270
    cols = [W - M - (len(shown) - 1 - i) * 236 for i in range(len(shown))]
    T(d, M, y, "LOAD", 15)
    for c, u in zip(cols, shown):
        T(d, c, y, u["id"], 15, anchor="ra")
    rows = [("Load", lambda u: watts(u["load_w"])),
            ("Grid in", lambda u: watts(u["in_w"])),
            ("Battery", lambda u: u["batt_txt"]),
            ("Mode", lambda u: u["mode_txt"]),
            ("Hottest", lambda u: f"{u['max_temp_c']} °C ({u['max_temp_where']})")]
    for r, (k, fn) in enumerate(rows):
        yy = y + 20 + r * 23
        T(d, M, yy, k, 18)
        for c, u in zip(cols, shown):
            TF(d, c, yy, fn(u), 18, 226, anchor="ra")
    # footer
    y = 404
    d.line((0, y, W, y), fill=BLACK, width=2)
    T(d, M, y + 6, st["nut"], 16, bold=True)
    T(d, W - M, y + 6, (f"Grid lost {st['grid_lost_at']}" if on_batt else f"Last outage {st['last_outage']}"), 16, bold=True, anchor="ra")
    for i, u in enumerate(shown):
        x = M if i == 0 else None
        parts = "   ".join(f"{'●' if ok else '✕'} {n} {a}" for n, a, ok in u["links"])
        if i == 0:
            T(d, x, y + 29, f"{u['id']}  {parts}", 16)
        else:
            T(d, W - M, y + 29, f"{u['id']}  {parts}", 16, anchor="ra")
    T(d, M, y + 52, st["pi_ip"], 16)
    T(d, W - M, y + 52, f"updated {st['updated']}", 16, anchor="ra")
    if st.get("stale_since"):
        d.rectangle((0, 0, W - 1, H - 1), outline=BLACK, width=6)
    return img


def render(st):
    img = Image.new("1", (W, H), WHITE)
    d = ImageDraw.Draw(img)
    SCREENS[st["mode"]](d, st)
    footer(d, st)
    if st.get("stale_since"):
        d.rectangle((0, 0, W - 1, H - 1), outline=BLACK, width=6)
    return img


# ---- sample data (placeholders: thresholds are not decided yet) -------------

def _cells(base, low_at=None):
    offs = [9, 11, 7, 12, 10, 8, 11, 9, 10, 12, 8, 11, 9, 10, 7, 11]
    c = [round(base + o / 1000, 3) for o in offs]
    if low_at is not None:
        c[low_at] = round(base, 3)
    return c


SAMPLE = {
    "mode": "normal", "name": "SERVER RACK UPS",
    "batt_v": 53.21, "soc_pct": 97, "est_pct": 98.3, "full_v": 54.4, "empty_v": 48.0,
    "shutdown_v": 51.2, "shutdown_cell_v": 3.00, "min_to_shutdown": 400,
    "load_w": 1500, "in_w": 1620, "batt_a": 4.7, "ups_mode": True,
    "max_temp_c": 35, "max_temp_where": "inverter",
    "cells": [("HOST", _cells(3.293)), ("EB 1", _cells(3.294)), ("EB 2", _cells(3.291, low_at=6))],
    "pack_info": ["53.2 V  +4.7 A  31 °C", "53.3 V  +4.0 A  29 °C", "53.3 V  +3.0 A  28 °C"],
    "packs": [("Host", 53.21, 4.7, 31, 97), ("EB 1", 53.26, 4.0, 29, 98), ("EB 2", 53.26, 3.0, 28, 98)],
    "cell_min_v": 3.291,
    "hosts_up": 5, "hosts_total": 5,
    "links": [("RS485", "1 s", True), ("BLE", "24 s", True), ("NUT", "ok", True)],
    "last_outage": "11/28 00:42  ·  3 m 12 s", "pi_ip": "192.0.2.10", "updated": "14:32:05",
    # events
    "grid_lost_at": "14:19:25", "sec_on_battery": 760,
    "fsd_at": "15:24:10", "hosts_off": 3, "sec_to_ac_cut": 45,
    "ac_off_at": "15:26", "sec_stable": 754, "sec_required": 900, "ac_on_at": "16:14",
    "flickers": 2,
}

MULTI_SAMPLE = {
    "name": "DEMO", "paired": True, "mode": "normal", "sec_on_battery": 0, "stale_since": None,
    "nut": "NUT  3 clients  ·  DEMO1-hosts  ·  DEMO2-hosts", "last_outage": "12/12 03:10  ·  4 m 02 s",
    "grid_lost_at": "14:26:01", "pi_ip": "192.0.2.11", "updated": "14:32:07",
    "units": [
        {"id": "DEMO1", "label": "DEMO1 · PRIMARY", "batt_v": 54.10, "est_pct": 94, "soc_pct": 95, "full_v": 54.4, "empty_v": 48.0,
         "tick": 0.38, "min_to_shutdown": 840, "min_to_cut": 1260, "first_label": "Hosts", "cell_min_v": 3.392, "low_at": "EB 0 #7",
         "spread_mv": 6, "load_w": 212, "in_w": 226, "batt_txt": "−0.1 A idle", "mode_txt": "UPS passthrough",
         "max_temp_c": 38, "max_temp_where": "inverter", "links": [("RS485", "0 s", True), ("BLE", "6 s", True)]},
        {"id": "DEMO2", "label": "DEMO2 · BACKUP", "batt_v": 53.90, "est_pct": 91, "soc_pct": 92, "full_v": 54.4, "empty_v": 48.0,
         "tick": 0.38, "min_to_shutdown": 780, "min_to_cut": 1200, "first_label": "Hosts", "cell_min_v": 3.381, "low_at": "HOST #3",
         "spread_mv": 8, "load_w": 198, "in_w": 0, "batt_txt": "+3.8 A from DEMO1", "mode_txt": "UPS passthrough",
         "max_temp_c": 36, "max_temp_where": "eb 0", "links": [("RS485", "1 s", True), ("BLE", "4 s", True)]},
    ],
}

PREVIEWS = [
    ("Normal (with RS485 cells)", {}),
    ("Normal (Bluetooth only, before RS485)", {"cells": None}),
    ("On battery", {"mode": "on_battery", "batt_v": 52.48, "batt_a": -28.6, "in_w": 0,
                    "soc_pct": 71, "est_pct": 68.0, "cell_min_v": 3.180, "load_w": 1480, "min_to_shutdown": 65,
                    "updated": "14:32:05"}),
    ("Shutting down", {"mode": "shutting_down", "batt_v": 51.18, "cell_min_v": 3.050,
                       "load_w": 620, "hosts_up": 2, "updated": "15:24:25"}),
    ("Grid back, waiting to restore AC", {"mode": "restore", "batt_v": 51.92, "in_w": 828,
                                          "cell_min_v": 3.240, "soc_pct": 22, "est_pct": 19.0, "load_w": 0,
                                          "hosts_up": 0, "updated": "16:11:31"}),
    ("Stale data (bridge running, no fresh reads)", {"stale_since": "14:20",
                                                     "links": [("RS485", "12 m", False),
                                                               ("BLE", "12 m", False),
                                                               ("NUT", "ok", True)],
                                                     "updated": "14:20:02"}),
]
