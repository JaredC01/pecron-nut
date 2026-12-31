"""800x480 e-paper dashboard for the Waveshare 3.97" e-Paper HAT+.

Pure black and white (mode "1"): partial refresh is 1-bit, so nothing here
depends on the 4 gray levels. render(st) returns the full frame; the bridge
will later send only the changed regions as partial refreshes.

Screens by st["mode"]: normal, on_battery, shutting_down, restore, manual_off.
st["snapshot"] marks a routine frame, drawn about once a minute: it shows the minute
it was taken. Event screens keep seconds.
st["pack_rows"] (RS485) turns normal and on_battery into the pack screen, unless the AC output is off.
st["layout"] picks what it shows per pack: "current" (trends, the default) or "cells" (16 cell bars), both for up
to four packs, or "strips" (trends) or "voltages" (cell bars), compact rows for up to seven. Nothing switches it.
Without it, st["cells"] is None until RS485 data exists; then the cell band shows a
per-pack table from Bluetooth instead.
st["cell_range"], optional, is the last voltage range from voltage_range(): it keeps the cell bars from jumping.
"""

import math
import statistics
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


def cell_v(v):
    """Lowest cell, or dashes on a unit without cell readings."""
    return f"{v:.3f} V" if v else "-.--- V"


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


def clip(d, s, size, maxw):
    """Shorten a name with an ellipsis; stage and pack names can be long."""
    if d.textlength(s, font=F(size)) <= maxw:
        return s
    while len(s) > 1 and d.textlength(s + "…", font=F(size)) > maxw:
        s = s[:-1].rstrip()
    return s + "…"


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
            else f"{st['soc_pct']} % reported")


def link_text(name, age, ok):
    """A working link only says so; its age would be out of date on a frame drawn once a minute."""
    return f"● {name} OK" if ok else f"✕ {name} {age}"


def time_text(st):
    if st.get("snapshot"):
        return f"Snapshot {st['updated'][:5]}"
    # seconds only while the frame is redrawn every few seconds; on a rarer one they would look frozen
    active = st.get("active", st["mode"] not in ("normal", "manual_off"))
    return f"updated {st['updated'] if active else st['updated'][:5]}"


def unit_links(d, u, maxw):
    """One unit's footer entry (text, size). Link states always stay: ages lose their extra words, then the ID shortens."""
    links = "   ".join(link_text(*link) for link in u["links"])
    full = f"{u['id']}  {links}"
    for size in (16, 15, 14):
        if d.textlength(full, font=F(size)) <= maxw:
            return full, size
    short = "   ".join(link_text(n, a.replace("last ", "").replace(" ago", "").replace(" yet", ""), ok) for n, a, ok in u["links"])
    room = maxw - d.textlength("  " + short, font=F(14))
    return f"{clip(d, u['id'], 14, room)}  {short}", 14


def load_title(st):
    """Watts are one reading, not an average: say when it was taken."""
    if st.get("snapshot"):
        return f"LOAD  ·  SNAPSHOT {st['updated'][:5]}"
    return "LOAD  ·  LAST READING" if st.get("stale_since") else "LOAD"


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
    T(d, M, ty, clip(d, nut, size, W - 2 * M - 24 - d.textlength(last, font=F(size))), size, bold=True)
    T(d, W - M, ty, last, size, anchor="ra")
    links = "   ".join(link_text(*link) for link in st["links"])
    right = f"{st['pi_ip']}  ·  {time_text(st)}"
    size = pair_size(d, links, right, 18, 12)
    ty = y + 40 + (18 - size) // 2
    T(d, M, ty, links, size)
    T(d, W - M, ty, right, size, anchor="ra")


# ---- normal ----------------------------------------------------------------

def threshold(st):
    """The first stage's point: energy left, a pack voltage, or both. None until one is set."""
    at = ([f"{st['first_wh']:,.0f} Wh"] if st.get("first_wh") else []) + \
        ([f"{st['shutdown_v']:.1f} V"] if st.get("shutdown_v") else [])
    return "at " + " or ".join(at) if at else None


def battery_panel(d, st, y=66):
    T(d, M, y + 2, "BATTERY", 18)
    bv = st.get("batt_v")
    w = T(d, M, y + 16, f"{bv:.2f}" if bv is not None else "--.--", 74, bold=True)
    T(d, M + w + 8, y + 50, "V", 36, bold=True)
    TF(d, M, y + 96, charge_text(st), 20, 388 - M)
    bar(d, M, y + 124, 388, y + 148, charge_frac(st))


def shutdown_strip(d, st, y=222):
    """Full-width line: whose shutdown, when, and at what point. Large, since it is read from a distance."""
    d.line((0, y, W, y), fill=BLACK, width=2)
    at = threshold(st)
    if not at:
        T(d, M, y + 13, "Shutdown threshold not set yet", 26)
        return
    label = clip(d, st.get("first_label") or "First stage", 22, 190)
    left = max(T(d, M, y + 3, label, 22), T(d, M, y + 27, "shutdown", 22))
    mts = st.get("min_to_shutdown")
    when = f"Est. {hm(mts)}" if mts is not None else "No estimate yet"
    size, room = 30, W - 2 * M - left - 24
    while size > 18 and d.textlength(when, font=F(size)) + d.textlength(at, font=F(size)) + 24 > room:
        size -= 1
    ty = y + 9 + (30 - size) // 2
    T(d, W - M, ty, at, size, anchor="ra")
    x0, x1 = M + left + 24, W - M - d.textlength(at, font=F(size)) - 24
    T(d, x0 + (x1 - x0 - d.textlength(when, font=F(size))) / 2, ty, when, size)


def power_panel(d, st, y=66):
    x0, x1 = 420, W - M
    T(d, x0, y + 2, load_title(st), 18)
    T(d, x0, y + 16, watts(st["load_w"]), 48, bold=True)
    a = st.get("batt_a") or 0
    sign = "+" if a >= 0 else "−"
    state = "charging" if a > 0.2 else "discharging" if a < -0.2 else "idle"
    kv_rows(d, x0, x1, y + 67, [
        ("Grid in", watts(st["in_w"])),
        ("Battery", f"{sign}{abs(a):.1f} A {state}"),
        ("Mode", "--" if st.get("ups_mode") is None else "UPS passthrough" if st["ups_mode"] else "Inverter"),
        ("Hottest", f"{st['max_temp_c']} °C ({st['max_temp_where']})"),
    ], size=20, pitch=22)


def cell_band(d, st, y=281):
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
    low = (f"Lowest {min(allv):.3f} V ({cells[low_pack][0]} #{low_idx + 1})  ·  "
           f"spread {round((max(allv) - min(allv)) * 1000)} mV")
    T(d, M, y, "CELLS", 20)
    TF(d, W - M, y, low, 20, W - 2 * M - 100, anchor="ra", min_size=18)
    n, gap = len(cells), 28
    gw, size = (W - 2 * M - (max(n, 3) - 1) * gap) / max(n, 3), 20 if n <= 3 else 18
    for p, (name, c) in enumerate(cells):
        x0 = M + p * (gw + gap)
        if p:
            d.line((x0 - gap / 2, y + 28, x0 - gap / 2, y + 109), fill=BLACK, width=1)
        # two lines per pack, so nothing shrinks: name and voltage, then current and temperature
        parts = st["pack_info"][p].split("  ")
        lines = [(name, parts[0]), (parts[1], parts[2])] if len(parts) == 3 else [(name, ""), (st["pack_info"][p], "")]
        for k, (a, b) in enumerate(lines):
            bw = T(d, x0 + gw, y + 25 + k * 22, b, size, anchor="ra") if b else 0
            T(d, x0, y + 25 + k * 22, clip(d, a, size, gw - bw - 8), size)
        pitch = gw / len(c)
        top, base = y + 73, y + 109
        for i, v in enumerate(c):
            bx = x0 + i * pitch
            h = 4 + (base - top - 4) * min(1, max(0, (v - lo) / (hi - lo)))
            d.rectangle((bx + 1, base - h, bx + pitch - 2, base), fill=BLACK)
            if (p, i) == (low_pack, low_idx):
                cx = bx + pitch / 2
                d.polygon([(cx - 6, base + 12), (cx + 6, base + 12), (cx, base + 4)], fill=BLACK)


def pack_table(d, st, y=281):
    cols = [M, 350, 490, 610, W - M]
    heads = ["PACKS  ·  BLUETOOTH", "Voltage", "Current", "Temp", "Reported"]
    for i, h in enumerate(heads):
        T(d, cols[i], y, h, 18, anchor="ra" if i else "la")
    d.line((M, y + 23, W - M, y + 23), fill=BLACK, width=1)
    rows = st["packs"][:4]
    size, pitch = (22, 32) if len(rows) <= 3 else (20, 24)
    for r, (name, v, a, t, soc) in enumerate(rows):
        yy = y + 27 + (3 if len(rows) <= 3 else 0) + r * pitch
        T(d, cols[0], yy, clip(d, name, size, 210), size, bold=True)
        sign = "+" if a >= 0 else "−"
        for i, s in enumerate([f"{v:.2f} V", f"{sign}{abs(a):.1f} A", f"{t} °C", f"{soc} %"], 1):
            T(d, cols[i], yy, s, size, anchor="ra")


def render_normal(d, st):
    header_normal(d, st)
    battery_panel(d, st)
    d.line((404, 70, 404, 216), fill=BLACK, width=1)
    power_panel(d, st)
    shutdown_strip(d, st)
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
    at, room = threshold(st), 388 - M
    if off:
        T(d, M, y, "AC OUTPUT", 18)
        TF(d, M, y + 20, "Off", 72, room)
        why = "Turned off by hand, stays off until turned on" if st.get("manual_off") else "Waiting for utility power"
        TF(d, M, y + 104, why, 22, room)
        bar(d, M, y + 136, 388, y + 162, charge_frac(st))
    else:
        tail = " shutdown in about"
        label = clip(d, st.get("first_label") or "First stage", 20, room - d.textlength(tail, font=F(20))) if at else ""
        T(d, M, y - 4, label + tail if at else "SHUTDOWN IN ABOUT", 20)
        mts = st.get("min_to_shutdown")
        TF(d, M, y + 20, hm(mts) if mts is not None else "--", 72, room)
        cell = st.get("first_cell_v") or st.get("shutdown_cell_v")
        lines = [at, f"or a cell at {cell:.2f} V" if cell else None] if at else ["Shutdown thresholds", "not set yet"]
        for k, line in enumerate(x for x in lines if x):
            TF(d, M, y + 108 + k * 36, line, 28, room, min_size=22)
        bar(d, M, y + 190, 388, y + 216, charge_frac(st))
    d.line((404, y, 404, 392), fill=BLACK, width=1)
    kv_rows(d, 420, W - M, y + 4, [
        ("Battery", fv(st.get('batt_v'))),
        ("Lowest cell", cell_v(st['cell_min_v'])),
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
    T(d, M, 354, f"Battery {fv(st.get('batt_v'))}   ·   lowest cell {cell_v(st['cell_min_v'])}   ·   "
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
        ("Lowest cell", cell_v(st['cell_min_v'])),
        ("Timer restarts", f"{st['flickers']}"),
        ("Reported", f"{st['soc_pct']} %"),
    ], size=24, pitch=40)


def render_manual_off(d, st):
    banner(d, "AC OFF BY HAND", "AC stays off until someone turns it on", st["ac_off_at"], "off since")
    y = 134
    T(d, M, y, "AC OUTPUT", 18)
    T(d, M, y + 20, "Off", 72)
    TF(d, M, y + 104, "Turn it on from the dashboard or the unit", 18, 388 - M)
    bar(d, M, y + 136, 388, y + 162, charge_frac(st))
    TF(d, M, y + 178, charge_text(st), 18, 388 - M)
    d.line((404, y, 404, 392), fill=BLACK, width=1)
    a = st.get("batt_a") or 0
    kv_rows(d, 420, W - M, y + 4, [
        ("Grid", {True: "Present", False: "Lost"}.get(st.get("grid"), "Unknown")),
        ("Grid in", watts(st["in_w"])),
        ("Battery", fv(st.get("batt_v"))),
        ("Current", f"{'+' if a >= 0 else '−'}{abs(a):.1f} A"),
        ("Lowest cell", cell_v(st["cell_min_v"])),
    ], size=24, pitch=40)


SCREENS = {
    "normal": render_normal,
    "on_battery": render_on_battery,
    "shutting_down": render_shutting_down,
    "restore": render_restore,
    "manual_off": render_manual_off,
}


# ---- pack screens, two layouts (approved 2026-12-29) ------------------------
# One unit with RS485, on utility or on battery: charge, load and shutdown times on top, last outage and links below.
# Between them, "current" draws a row per pack (current now, last 60 minutes, lowest cell, spread) and "cells" a
# column per pack (every cell as a bar on one shared scale). Every text is 18 px or larger, except
# a crowded fault line. Used only when st["pack_rows"] is there and the AC output is not off.

TREND_POINTS = 61           # one a minute, the last is now
PACK_LINES = 4


def shows_packs(st):
    return bool(st.get("pack_rows")) and st["mode"] in ("normal", "on_battery") and not st.get("ac_off")


def fit(d, x, y, s, size, room, lo=18, cut=True, **kw):
    """Shrink to lo, then shorten a name or sentence. Readings use cut=False: they shrink further, never lose a digit."""
    lo, full = lo if cut else min(lo, 12), size
    while size > lo and d.textlength(s, font=F(size)) > room:
        size -= 1
    return T(d, x, y if cut else y + (full - size) * 3 // 5, clip(d, s, size, room) if cut else s, size, **kw)


AMP_STEPS = (.25, .5, 1, 2, 3, 4, 5, 6, 8, 10, 12, 15, 20, 25, 30, 40, 50, 60, 80, 100, 120, 150, 200)


def amp_text(a):
    """The sensor reads 0.01 A, so a small draw keeps both decimals."""
    if a is None:
        return "--"
    s = f"{abs(a):.{2 if abs(a) < .995 else 1}f}"
    return s if float(s) == 0 else ("−" if a < 0 else "+") + s


def strip_scale(rows):
    """Largest charge and discharge of any pack. The full height is never under 0.25 A, and the smaller side keeps
    a fifth, so its direction stays visible."""
    every = [v for r in rows for v in [*(r.get("trend") or [])[-TREND_POINTS:], r.get("amps")] if v is not None] or [0]
    nice = lambda top: 0 if top <= 0 else next((s for s in AMP_STEPS if s >= top), None) or math.ceil(top / 50) * 50
    up, down = nice(max(every) * 1.03), nice(-min(every) * 1.03)
    if not up and not down:
        down = .25
    fifth = lambda v: v / 5 if v <= 5 else math.ceil(v / 5)
    return max(up, fifth(down)), max(down, fifth(up))


def scale_text(scale):
    return "+{} to −{} A".format(*(f"{v:.2f}".rstrip("0").rstrip(".") for v in scale))


def lowest_cell(rows):
    """(pack index, cell index) of the lowest cell of all packs, or None."""
    found = [(v, p, i) for p, r in enumerate(rows) for i, v in enumerate(r.get("cells") or [])]
    return min(found)[1:] if found else None


def pack_spread(row):
    c = row.get("cells")
    return round(max(c) - min(c)) if c else None


def temp_text(row):
    return "-- °C" if row.get("temp") is None else f"{row['temp']} °C".replace("-", "−")


def visible_packs(rows):
    """Indexes to draw. Past four packs: the lowest cell, then silent packs, then the widest spreads."""
    if len(rows) <= PACK_LINES:
        return list(range(len(rows)))
    low = lowest_cell(rows)
    order = sorted(range(len(rows)), key=lambda i: (not low or i != low[0], bool(rows[i].get("cells")), -(pack_spread(rows[i]) or 0), i))
    return sorted(order[:PACK_LINES])


def protection(st):
    """(chip text, filled). Filled only for armed and working: both switches on and nothing reported wrong."""
    nut, ac = st.get("nut_armed"), st.get("ac_armed")
    if nut is False and ac is False:
        return "PRACTICE · NO SHUTDOWN", False
    if nut is None or ac is None:
        return "PROTECTION UNKNOWN", False
    if not nut:
        return "SHUTDOWN NOT ARMED", False
    if not ac:
        return "AC CONTROL NOT ARMED", False
    if st.get("monitor_ok") is False:
        return "PROTECTION BLIND", False
    if st.get("nut_ok") is False:
        return "NUT NOT SERVING", False
    if st.get("monitor_ok") is None or st.get("nut_ok") is None:
        return "ARMED · NOT CONFIRMED", False
    return "PROTECTION ARMED", True


def pack_header(d, st):
    """Black for anything but a confirmed, fresh utility reading."""
    if st["mode"] == "on_battery":
        sec = st["sec_on_battery"]
        state = f"ON BATTERY  {mmss(sec) if sec < 3600 else hm(sec // 60)}"
    elif st.get("stale_since"):
        state = "WAITING FOR DATA" if st["stale_since"] == "start" else f"NO DATA SINCE {st['stale_since']}"
    else:
        state = {True: "ON UTILITY", False: "UTILITY LOST"}.get(st.get("grid"), "UTILITY UNKNOWN")
    dark = state != "ON UTILITY"
    if dark:
        d.rectangle((0, 0, W, 47), fill=BLACK)
    else:
        d.line((0, 47, W, 47), fill=BLACK, width=3)
    ink, paper = (WHITE, BLACK) if dark else (BLACK, WHITE)
    text, solid = protection(st)
    w = d.textlength(text, font=F(20)) + 24
    d.rounded_rectangle((W - M - w, 7, W - M, 39), radius=7, fill=ink if solid else paper, outline=ink, width=2)
    T(d, W - M - 12, 12, text, 20, fill=paper if solid else ink, anchor="ra")
    fit(d, M, 6, state, 30, W - 2 * M - w - 16, 20, fill=ink)


def figure(d, x, label, value, sub, size, room):
    fit(d, x, 54, label, 18, room)
    fit(d, x, 72 + (58 - size) // 6, value, size, room, 24, cut=False)
    if sub:
        fit(d, x, 130, sub, 18, room)


def stage_point(s):
    """Where a stage is told, without a time."""
    at = ([f"{s['wh']:,.0f} Wh"] if s.get("wh") is not None else []) + \
        ([f"a cell at {s['cell']:.2f} V"] if s.get("cell") is not None else [])
    return "at " + " or ".join(at) if at else "no shutdown point set"


def stage_time(s):
    return "<1 m" if s["minutes"] < 1 else hm(s["minutes"])


def stage_note(s, word):
    """One stage in a few words. Signaled means told, never finished."""
    if s.get("signaled"):
        return f"{s['label']} signaled"
    if s.get("deferred"):
        return f"{s['label']} deferred"
    return f"{s['label']} {word}~{stage_time(s)}" if s.get("minutes") is not None else f"{s['label']} no estimate"


def charge_figure(st):
    if st.get("est_pct") is not None:
        return f"{st['est_pct']:.0f} %", "estimated"
    return f"{st.get('soc_pct', '--')} %", "reported" if st.get("soc_pct") not in (None, "--") else "no reading"


def utility_top(d, st):
    stale, stages = st.get("stale_since"), st.get("stages") or []
    value, source = charge_figure(st)
    figure(d, M, "CHARGE", value, source, 58, 192)
    figure(d, 232, "AC LOAD", watts(st["load_w"]), "last reading" if stale else
           f"from utility {watts(st['in_w'])}" if st.get("in_w") is not None else "utility input unknown", 58, 264)
    for x in (216, 504):
        d.line((x, 58, x, 148), fill=BLACK)
    x, room = 520, W - M - 520
    if not stages:
        fit(d, x, 54, "SHUTDOWN", 18, room)
        fit(d, x, 73, "Not set", 26, room)
        fit(d, x, 130, "no shutdown points yet", 18, room)
        return
    fit(d, x, 54, "SHUTDOWN, MODELED", 18, room)
    shown = stages if len(stages) <= 3 else stages[:2]
    size, pitch = (26, 28) if len(shown) < 3 and len(stages) <= 3 else (18, 19)
    for k, s in enumerate(shown):
        w = T(d, x, 73 + k * pitch, s["label"], size)
        v = ("signaled" if s.get("signaled") else "deferred" if s.get("deferred") else "~" + stage_time(s) if s.get("minutes") is not None
             else f"{s['wh']:,.0f} Wh" if s.get("wh") is not None else f"cell {s['cell']:.2f} V" if s.get("cell") is not None else "not set")
        fit(d, W - M, 73 + k * pitch, v, size, room - w - 14, cut=False, anchor="ra")
    if len(stages) > 3:
        T(d, x, 73 + 2 * pitch, f"+{len(stages) - 2} more", 18)
    fit(d, x, 130, "after an outage starts" if any(s.get("minutes") is not None for s in stages) else "no time estimate", 18, room)


def battery_top(d, st):
    stages, armed = st.get("stages") or [], st.get("nut_armed")
    word = {True: "shutdown", False: "practice point"}.get(armed, "shutdown point")
    left = [s for s in stages if not s.get("signaled") and not s.get("deferred")]
    if not stages:
        big = ("SHUTDOWN POINTS", "Not set", "nothing is told to shut down")
    elif not left:
        # a deferred last stage has nothing to go with, so never claim it was sent
        sent = all(s.get("signaled") for s in stages)
        big = ("SHUTDOWN SIGNALS", "All sent" if sent else "Deferred", "machines may still be running" if sent else "no shutdown time to show")
    else:
        s = left[0]
        big = (f"{s['label']} {word} in about", stage_time(s) if s.get("minutes") is not None else "--", stage_point(s))
    figure(d, M, *big, 58, 392)
    d.line((422, 58, 422, 148), fill=BLACK)
    value, source = charge_figure(st)
    figure(d, 440, "CHARGE" if source == "estimated" else "REPORTED", value, None, 44, 134)
    figure(d, 590, "LAST AC LOAD" if st.get("stale_since") else "AC LOAD", watts(st["load_w"]), None, 44, 194)
    rest = [s for s in stages if not left or s is not left[0]]
    room = W - M - 440
    for w, n in (("practice " if armed is False else "shutdown ", len(rest)), *(("", n) for n in range(len(rest), 0, -1))):
        notes = [stage_note(s, w) for s in rest[:n]] + ([f"+{len(rest) - n} more"] if n < len(rest) else [])
        text = " · ".join(notes)
        if d.textlength(text, font=F(18)) <= room:
            break
    if rest:
        fit(d, 440, 128, text, 20, room)


def current_strip(d, x0, x1, top, base, amps, scale, fresh):
    """Up is charging, down is discharging, zero is dashed. A missing minute stays empty: nothing is joined across it.
    The dot marks a reading from now, so a silent pack or a stale screen has none."""
    a = ([None] * TREND_POINTS + list(amps or []))[-TREND_POINTS:]
    up, down = scale
    px = (base - top) / (up + down)
    mid = round(top + px * up)
    X = lambda i: x0 + (x1 - x0) * i / (TREND_POINTS - 1)
    Y = lambda v: mid - px * max(-down, min(up, v))
    for i in range(0, TREND_POINTS, 15):
        for y in range(top, base + 1, 5):
            d.point((X(i), y), fill=BLACK)
    for x in range(x0, x1, 9):
        d.line((x, mid, min(x + 4, x1), mid), fill=BLACK)
    if all(v is None for v in a):
        w, y = d.textlength("no history", font=F(18)), (top + base) // 2
        d.rectangle(((x0 + x1 - w) / 2 - 6, y - 12, (x0 + x1 + w) / 2 + 6, y + 12), fill=WHITE)
        T(d, (x0 + x1 - w) / 2, y - 11, "no history", 18)
        return
    dot = lambda x, y, r: d.ellipse((x - r, y - r, x + r, y + r), fill=BLACK)
    tall, run = base - top > 43, []      # rows for up to four packs
    for i, v in enumerate([*a, None]):
        if v is not None:
            run.append((X(i), Y(v)))
            continue
        if len(run) > 1:
            d.line(run, fill=BLACK, width=4 if tall else 3, joint="curve")
        elif run:
            dot(*run[0], 2)
        run = []
    if fresh and a[-1] is not None:
        dot(x1, Y(a[-1]), 6 if tall else 5)


def is_fresh(st, row):
    return bool(row.get("cells")) and row.get("amps") is not None and not st.get("stale_since")


def same_size(d, texts, size, room):
    """One size for a whole column, so packs compare at a glance."""
    while size > 12 and max(d.textlength(t, font=F(size)) for t in texts) > room:
        size -= 1
    return size


def scale_marks(d, x, y0, y1, scale, lo, hi):
    """Zero, then the larger side, then the smaller. A label that would touch another is left out."""
    up, down = scale
    ends = [(y1, scale_text(scale).split()[2]), (y0, scale_text(scale).split()[0])]
    taken = []
    for y, s in [(y0 + (y1 - y0) * up / (up + down), "0"), *(ends if down >= up else ends[::-1])]:
        y = min(hi - 10, max(lo + 11, y))
        if all(abs(y - t) >= 18 for t in taken):
            T(d, x, y - 9, s, 16, anchor="ra")
            taken.append(y)


def hour_axis(d, x0, x1, y):
    T(d, x0, y, "−60 min", 18)
    T(d, (x0 + x1) / 2, y, "−30", 18, anchor="ma")
    T(d, x1, y, "now", 18, anchor="ra")


def scale_label(d, y, text, scale, room):
    """White on black while the graphs are magnified for an idle battery, so it never reads as a heavy load."""
    tiny = sum(scale) < 1
    size = same_size(d, [text], 17, room - 10)
    if tiny:
        d.rectangle((M, y + 1, M + d.textlength(text, font=F(size)) + 9, y + 20), fill=BLACK)
    T(d, M + (5 if tiny else 0), y + 11, text, size, fill=WHITE if tiny else BLACK, anchor="lm")


NOWX, GX0, GX1, LOWX = 206, 266, 520, 538      # columns of the current graphs while at most four packs are drawn


def current_rows(d, st, top, step, shown, scale):
    """Current now, the last hour, lowest cell and spread, for up to four packs. Returns the bottom line."""
    rows, warn = st["pack_rows"], st.get("spread_limit_mv")
    low, picked, big, head = lowest_cell(rows), [rows[i] for i in shown], len(shown) <= 3, top - 21
    every = [v for r in rows for v in r.get("cells") or []]
    differ = bool(every) and max(every) > min(every)       # all equal: there is no lowest
    T(d, NOWX, head, "AMPS NOW", 18, anchor="ra")
    T(d, GX0, head, "↑ charge", 18)
    T(d, GX1, head, "↓ discharge", 18, anchor="ra")
    T(d, LOWX, head, "LOW CELL", 18)
    T(d, W - M, head, "SPREAD", 18, anchor="ra")
    size = same_size(d, [r["name"] for r in picked], 28 if big else 24, 88)
    nw = max(d.textlength(r["name"], font=F(size)) for r in picked)
    amps = [amp_text(r.get("amps")) for r in picked]
    amp_size = same_size(d, amps, 40 if big else 34, NOWX - M - nw - 10)
    cell_size, sub = (28, 19) if big else (24, 18)
    # the warning box starts 8 px left of its text and stays 4 px clear of the widest LOWEST box
    room = W - M - 8 - (LOWX + max(d.textlength(t, font=F(z)) for t, z in (("LOWEST #16", sub), ("3.000 V", cell_size))) + 5) - 6
    spread_size = same_size(d, [f"{pack_spread(r) or 0} mV" for r in picked], 28 if big else 24, room)
    for k, (r, now) in enumerate(zip(picked, amps)):
        y, c = top + k * step, r.get("cells") or []
        mid, y0, y1 = y + (step + 1) // 2, y + 8, y + step - 8      # room for the dot at full scale
        d.line((M, y, W - M, y), fill=BLACK)
        T(d, M, mid - 2, r["name"], size, anchor="ls")
        T(d, M, mid + 5, temp_text(r), sub)
        T(d, NOWX - d.textlength(now, font=F(amp_size)), mid, now, amp_size, anchor="lm")
        current_strip(d, GX0, GX1, y0, y1, r.get("trend"), scale, is_fresh(st, r))
        scale_marks(d, GX0 - 5, y0, y1, scale, y, y + step)
        if not c:
            d.rectangle((LOWX - 7, mid - 19, W - 8, mid + 19), outline=BLACK, width=2)
            T(d, LOWX, mid, "NO DATA" if st.get("layout") == "strips" else "no data", 26, anchor="lm")
            continue
        n, hot = c.index(min(c)) + 1, differ and low[0] == shown[k]
        volts = f"{min(c) / 1000:.3f} V"
        cell = "all equal" if max(c) == min(c) else f"{'LOWEST' if hot else 'cell'} #{n}"
        if hot:
            w = max(d.textlength(volts, font=F(cell_size)), d.textlength(cell, font=F(sub)))
            d.rectangle((LOWX - 7, mid - cell_size - 3, LOWX + w + 5, mid + sub + 9), fill=BLACK)
        ink = WHITE if hot else BLACK
        T(d, LOWX, mid - 2, volts, cell_size, fill=ink, anchor="ls")
        T(d, LOWX, mid + 3, cell, sub, fill=ink)
        mv = pack_spread(r)
        x = W - M - d.textlength(f"{mv} mV", font=F(spread_size))
        if warn is not None and mv >= warn:
            d.rectangle((x - 8, mid - 21, W - 8, mid + 21), outline=BLACK, width=3)
        T(d, x, mid, f"{mv} mV", spread_size, anchor="lm")
    y = top + len(shown) * step
    d.line((M, y, W - M, y), fill=BLACK)
    return y


def pack_lines(d, st):
    rows = st["pack_rows"]
    shown, scale = visible_packs(rows), strip_scale(rows)
    if len(shown) < len(rows):
        fit(d, M, 158, f"{len(shown)} of {len(rows)}", 18, 74)
    current_rows(d, st, 179, 243 // len(shown), shown, scale)
    scale_label(d, 424, scale_text(scale) + " scale", scale, 236)
    hour_axis(d, GX0, GX1, 424)


CELL_SPANS = (100, 150, 200, 250, 300, 400, 500, 600, 800, *range(1000, 10001, 500))      # mV


def cell_scale(rows, limit, prior=None):
    """One voltage range (low, high in mV) for every pack. The median cell sits at 65 to 75 % of the height. The range
    is at least 100 mV, so 1 mV never looks like much, and widens until every cell and the limit fit clear of the ends.

    prior is this display's last range. It stays while everything fits, the median is at 62 to 78 %, and no
    narrower range fits with room to spare. A prior that no longer fits is dropped at once, so nothing is clipped."""
    mv = [v for r in rows for v in r.get("cells") or []]
    mid, least, most, line = statistics.median(mv), min(mv), max(mv), None if limit is None else limit * 1000

    def fits(lo, span, spare=0):
        return (lo == 0 or least >= lo + (.1 + spare) * span) and most <= lo + (.95 - spare) * span and \
            (line is None or lo + (.15 + spare) * span <= line <= lo + (.85 - spare) * span)

    def pick(spare=0):
        for span in CELL_SPANS:
            grid = 10 if span < 500 else 50
            lo = max(0, round((mid - .7 * span) / grid) * grid)
            if fits(lo, span, spare):
                return lo, lo + span
        ends = mv if line is None else mv + [line]      # impossible readings: still show them all
        return math.floor(min(ends) / 50 - 1) * 50, math.ceil(max(ends) / 50 + 1) * 50

    if prior:
        lo, span = prior[0], prior[1] - prior[0]
        if span >= CELL_SPANS[0] and fits(lo, span) and .62 * span <= mid - lo <= .78 * span:
            tighter = pick(.05)
            return tighter if tighter[1] - tighter[0] < span else (lo, lo + span)
    return pick()


def voltage_range(st, prior=None):
    """The range render() will draw for this state, or None without cell readings. To keep it steady, the caller holds
    the last one for each display: st["cell_range"] = voltage_range(st, last)."""
    rows = st.get("pack_rows") or []
    return cell_scale(rows, next_cell_limit(st), prior) if lowest_cell(rows) else None


def cell_bars(d, x0, x1, top, base, cells, limit, scale):
    """Every cell as a bar. The pack's lowest is hollow with a pointer under it."""
    lo, hi = scale
    Y = lambda mv: base - (base - top) * (min(hi, max(lo, mv)) - lo) / (hi - lo)
    pitch, low = (x1 - x0) / len(cells), cells.index(min(cells))
    d.line((x0, base + 1, x1, base + 1), fill=BLACK, width=2)
    d.line((x0, top, x1, top), fill=BLACK)
    for i, mv in enumerate(cells):
        a, b = round(x0 + i * pitch) + 1, round(x0 + (i + 1) * pitch) - 2
        if i == low:
            d.rectangle((a, min(Y(mv), base - 3), b, base), fill=WHITE, outline=BLACK, width=2)
            c = (a + b) / 2
            d.polygon([(c - 7, base + 15), (c + 7, base + 15), (c, base + 5)], fill=BLACK)
        else:
            d.rectangle((a, Y(mv), b, base), fill=BLACK)
    if limit is not None:       # dashes that show on black bars and on white
        y = round(Y(limit * 1000))
        d.rectangle((x0, y - 2, x1, y + 2), fill=WHITE)
        for x in range(round(x0), round(x1) - 6, 12):
            d.line((x, y, x + 7, y), fill=BLACK, width=2)


def next_cell_limit(st):
    """The cell voltage that would send the next signal, while on battery."""
    if st["mode"] != "on_battery":
        return None
    return next((s.get("cell") for s in st.get("stages") or [] if not s.get("signaled") and not s.get("deferred")), None)


def pack_columns(d, st):
    rows, warn, limit = st["pack_rows"], st.get("spread_limit_mv"), next_cell_limit(st)
    shown, low = visible_packs(rows), lowest_cell(rows)
    n, gap, gx, top, base = len(shown), 20, M + 56, 220, 378
    gw = (W - M - gx - (n - 1) * gap) / n
    if n < len(rows):
        T(d, M, 160, f"{n} of", 18)
        T(d, M, 182, f"{len(rows)}", 18)
    scale = voltage_range(st, st.get("cell_range"))
    if scale:
        taken = []
        for v in (limit * 1000 if limit is not None else None, *reversed(scale)):
            y = base - (base - top) * (v - scale[0]) / (scale[1] - scale[0]) - 11 if v is not None else None
            if y is not None and all(abs(y - t) >= 20 for t in taken):      # the limit wins over a label it would touch
                T(d, M, y, f"{v / 1000:.2f}", 18)
                taken.append(y)
    T(d, M, base + 18, "Low", 20)
    T(d, M, base + 42, "Diff", 20)
    for k, i in enumerate(shown):
        r = rows[i]
        c, amps, x0 = r.get("cells") or [], r.get("amps"), gx + k * (gw + gap)
        x1 = x0 + gw
        if k:
            d.line((x0 - gap / 2, 162, x0 - gap / 2, 438), fill=BLACK)
        volts = f"{sum(c) / 1000:.2f} V" if c else "--"
        w = T(d, x1, 159, volts, 20, anchor="ra")
        fit(d, x0, 158, r["name"], 22, gw - w - 8)
        temp = temp_text(r)
        now, size = "-- A" if amps is None else f"{'−' if round(amps, 1) < 0 else '+'}{abs(amps):.1f} A", 20
        while size > 12 and d.textlength(now, font=F(size)) + d.textlength(temp, font=F(size)) + 8 > gw:
            size -= 1
        T(d, x0, 186, now, size)
        T(d, x1, 186, temp, size, anchor="ra")
        if not c:
            d.rectangle((x0, top, x1, base), outline=BLACK, width=2)
            w = d.textlength("no data", font=F(24))
            T(d, (x0 + x1 - w) / 2, (top + base) / 2 - 14, "no data", 24)
            continue
        cell_bars(d, x0, x1, top, base, c, limit, scale)
        text, hot, mv = f"{min(c) / 1000:.3f} V", low[0] == i, pack_spread(r)
        if hot:
            d.rectangle((x0, base + 17, x0 + d.textlength(text, font=F(20)) + 10, base + 40), fill=BLACK)
        T(d, x0 + 5, base + 18, text, 20, fill=WHITE if hot else BLACK)
        text = f"{mv} mV"
        if warn is not None and mv >= warn:
            d.rectangle((x0, base + 42, x0 + d.textlength(text, font=F(20)) + 10, base + 65), outline=BLACK, width=2)
        T(d, x0 + 5, base + 42, text, 20)


def link_notes(st):
    """Everything that is not healthy, worst first. Empty means the links and NUT all work."""
    notes = [f"✕ {name} {age}" for name, age, ok in st["links"] if not ok]
    if st.get("nut_ok") is False:
        notes.append("✕ NUT not serving")
    if st.get("monitor_ok") is False and protection(st)[0] != "PROTECTION BLIND":
        notes.append("✕ Monitoring fault")
    silent = sum(1 for r in st["pack_rows"] if not r.get("cells"))
    if silent and all(ok for name, _, ok in st["links"] if name == "RS485"):
        notes.append(f"✕ {len(st['pack_rows']) - silent} of {len(st['pack_rows'])} packs")
    if st.get("nut_ok") is None:
        notes.append("NUT not set up" if "not set up" in (st.get("nut") or "") else "NUT unknown")
    return notes


def pack_footer(d, st):
    """Last outage, links, time. A fault keeps its full text first; the last outage gives way when both don't fit."""
    d.line((0, 446, W, 446), fill=BLACK, width=2)
    right, y = time_text(st), 451 if st.get("stale_since") else 454      # up, clear of the stale border
    end = W - M - T(d, W - M, y, right, 18, anchor="ra")
    notes = link_notes(st)
    last, middle = f"Last outage  {st['last_outage']}", " · ".join(notes) or "Links OK"
    lw, mw = d.textlength(last, font=F(20)), d.textlength(middle, font=F(18))
    if M + lw + mw + 32 <= end:
        T(d, M, y - 1, last, 20)
        T(d, (M + lw + end - mw) / 2, y, middle, 18)
    elif not notes:
        fit(d, M, y - 1, last, 20, end - M - 16)
    else:
        room = end - M - 16
        if mw > room:       # several faults: keep each one, drop the extra words
            middle = middle.replace("last ", "").replace(" ago", "").replace("no data yet", "no data")
        fit(d, M, y, middle, 18, room, 13)


# ---- compact pack rows, two more layouts (approved 2026-12-29) ---------------
# One row per pack for up to seven, chosen explicitly: "strips" draws the last hour of current, "voltages" every
# cell as a bar. Both use one scale for all packs. The last outage always stays in the footer.

ROW_LINES = 7
RX0, RX1, RLOW = 206, 482, 500      # the graph's left and right edge, the low cell column


def stage_figure(st, k):
    """Label and value of one shutdown stage. An estimate is only shown when there is one."""
    stages, bat = st.get("stages") or [], st["mode"] == "on_battery"
    word = {True: "shutdown", False: "practice"}.get(st.get("nut_armed"), "point")
    if k >= len(stages):
        return f"{('1st', '2nd')[k]} {word}", "Not set"
    if len(stages) > 2:         # two fit: the next ones to be told
        k += min(next((i for i, s in enumerate(stages) if not s.get("signaled") and not s.get("deferred")), len(stages)), len(stages) - 2)
    s = stages[k]
    name = s["label"] + (f" of {len(stages)}" if len(stages) > 2 else "")
    if s.get("signaled") or s.get("deferred"):
        return f"{name} {word}", "Signaled" if s.get("signaled") else "Deferred"
    if s.get("minutes") is None:
        return f"{name} {word}", "Not set" if s.get("wh") is None and s.get("cell") is None else "No estimate"
    if bat:
        return f"{name} {word} in", "~" + stage_time(s)
    return f"{name}, if power fails" if word == "shutdown" and st.get("grid") is not False else f"{name} {word}", "~" + stage_time(s)


def row_top(d, st):
    """The same four figures in the same places on utility and on battery."""
    value, source = charge_figure(st)
    for x, room, (label, text) in ((M, 204, stage_figure(st, 0)), (236, 204, stage_figure(st, 1)),
                                   (456, 126, ("CHARGE" if source == "estimated" else "REPORTED", value)),
                                   (598, 186, ("LAST LOAD" if st.get("stale_since") else "AC LOAD", watts(st["load_w"])))):
        fit(d, x, 51, label, 18, room, 15)
        fit(d, x, 69, text, 34, room, 24, cut=False)
    for x in (228, 448, 590):
        d.line((x, 54, x, 106), fill=BLACK)
    d.line((0, 111, W, 111), fill=BLACK, width=2)


def voltage_strip(d, x0, x1, top, base, cells, limit, scale):
    """Every cell as a bar on the shared range. The pack's lowest is hollow. Dashes mark the next shutdown voltage."""
    lo, hi = scale
    Y = lambda mv: base - 2 - (base - 2 - top) * (min(hi, max(lo, mv)) - lo) / (hi - lo)
    pitch, low = (x1 - x0) / len(cells), cells.index(min(cells))
    for i, mv in enumerate(cells):
        a, b = round(x0 + i * pitch) + 1, round(x0 + (i + 1) * pitch) - 2
        if i == low:
            d.rectangle((a, min(Y(mv), base - 5), b, base), fill=WHITE, outline=BLACK, width=2)
        else:
            d.rectangle((a, Y(mv), b, base), fill=BLACK)
    d.line((x0, base, x1, base), fill=BLACK, width=2)
    if limit is not None:
        y = round(Y(limit * 1000))
        d.rectangle((x0, y - 2, x1, y + 2), fill=WHITE)
        for x in range(x0, x1 - 6, 12):
            d.line((x, y, x + 7, y), fill=BLACK, width=2)


def row_packs(rows):
    """Indexes to draw. Past seven: the lowest cell, then silent packs, then the widest spreads."""
    low = lowest_cell(rows)
    order = sorted(range(len(rows)), key=lambda i: (not low or i != low[0], bool(rows[i].get("cells")), -(pack_spread(rows[i]) or 0), i))
    return sorted(order[:ROW_LINES])


def wide_currents(st):
    """Up to four packs leave the current graphs room for larger figures."""
    return st["layout"] == "strips" and len(st["pack_rows"]) <= PACK_LINES


def row_legend(d, st, y):
    if wide_currents(st):       # the black box already says LOWEST there
        if st.get("spread_limit_mv") is not None:
            d.rectangle((LOWX, y + 4, LOWX + 14, y + 18), outline=BLACK, width=3)
            fit(d, LOWX + 21, y, f"spread {st['spread_limit_mv']} mV or more", 18, W - M - LOWX - 21, 14)
        return
    d.rectangle((RLOW, y + 4, RLOW + 14, y + 18), fill=BLACK)
    x = RLOW + 21 + T(d, RLOW + 21, y, "lowest", 18) + 22
    if st.get("spread_limit_mv") is not None:
        d.rectangle((x, y + 4, x + 14, y + 18), outline=BLACK, width=3)
        fit(d, x + 21, y, f"{st['spread_limit_mv']} mV or more", 18, W - M - x - 21, 14)


def pack_strips(d, st):
    rows, warn, volts = st["pack_rows"], st.get("spread_limit_mv"), st["layout"] == "voltages"
    shown, low, limit = row_packs(rows), lowest_cell(rows), next_cell_limit(st) if volts else None
    scale = voltage_range(st, st.get("cell_range")) if volts else strip_scale(rows)
    top, step = 135, 287 // len(shown)
    if wide_currents(st):
        current_rows(d, st, top, step, shown, scale)
        row_footer(d, st, 423, shown, scale)
        return
    T(d, 186, 114, "AMPS NOW", 18, anchor="ra")
    if volts:
        w = T(d, RX0, 114, "EVERY CELL", 18)
        if limit is not None and low:
            text = f"{next(s['label'] for s in st['stages'] if s.get('cell') == limit and not s.get('signaled') and not s.get('deferred'))} {limit:.2f} V"
            x = RX1 - T(d, RX1, 114, text, 18, anchor="ra") - 26
            if x > RX0 + w + 6:
                for a in (x, x + 12):
                    d.line((a, 125, a + 7, 125), fill=BLACK, width=2)
    else:
        T(d, RX0, 114, "↑ charging", 18)
        T(d, RX1, 114, "↓ discharging", 18, anchor="ra")
    T(d, RLOW, 114, "LOW CELL", 18)
    T(d, W - M, 114, "SPREAD", 18, anchor="ra")
    for k, i in enumerate(shown):
        r, y = rows[i], top + k * step
        mid, c, amps, x1 = y + (step + 1) // 2, r.get("cells") or [], r.get("amps"), W - 8
        d.line((M, y, W - M, y), fill=BLACK)
        w = fit(d, M, mid - 14, r["name"], 24, 80)
        if step >= 71:      # up to four packs leave room for the temperature
            T(d, M, mid + 13, temp_text(r), 18)
        now = "--" if amps is None else f"{'−' if round(amps, 1) < 0 else '+'}{abs(amps):.1f}"
        if not volts:
            now = amp_text(amps)
        fit(d, 186, mid - 18, now, 30, 186 - M - w - 8, 24, cut=False, anchor="ra")
        if not volts:
            current_strip(d, RX0, RX1, y + 7, y + step - 7, r.get("trend"), scale, is_fresh(st, r))
        if not c:
            if volts:       # one box, clear of the pack's name and current
                d.line((RX0, y + step - 4, RX1, y + step - 4), fill=BLACK)
            d.rectangle((RLOW - 7, mid - 17, x1, mid + 16), outline=BLACK, width=2)
            T(d, RLOW, mid - 14, "NO DATA", 24)
            continue
        if volts:
            voltage_strip(d, RX0, RX1, y + 5, y + step - 4, c, limit, scale)
        hot = low[0] == i
        if hot:
            d.rectangle((RLOW - 7, mid - 18, 654, mid + 18), fill=BLACK)
        ink = WHITE if hot else BLACK
        w = T(d, RLOW, mid - 14, f"{min(c) / 1000:.3f} V", 24, fill=ink)
        T(d, RLOW + w + 6, mid - 9, f"#{c.index(min(c)) + 1}", 18, fill=ink)
        mv = pack_spread(r)
        if warn is not None and mv >= warn:
            d.rectangle((662, mid - 17, x1, mid + 16), outline=BLACK, width=3)
        fit(d, W - M, mid - 14, f"{mv} mV", 24, 108, cut=False, anchor="ra")
    y = top + len(shown) * step
    d.line((M, y, W - M, y), fill=BLACK)
    row_footer(d, st, 423, shown, scale)


def row_axis(d, st, y, shown, scale):
    """What the graphs' height and width mean."""
    count = len(st["pack_rows"])
    part = f"{len(shown)} of {count} · " if len(shown) < count else ""
    if st["layout"] == "voltages":
        text = f"{scale[0] / 1000:.2f} to {scale[1] / 1000:.2f} V" if scale else "no cell data"
        fit(d, M, y, part + text, 18, 180, 13)
        n = max((len(r.get("cells") or []) for r in st["pack_rows"]), default=0)
        if n:
            T(d, RX0, y, "cell 1", 18)
            T(d, RX1, y, f"{n}", 18, anchor="ra")
        return
    wide = wide_currents(st)
    scale_label(d, y, part + scale_text(scale) + (" scale" if wide else ""), scale, 236 if wide else 184)
    hour_axis(d, *((GX0, GX1) if wide else (RX0, RX1)), y)


def row_footer(d, st, y, shown, scale):
    """The last outage always stays. A fault too long to stand beside it takes the line above, white on black."""
    notes = link_notes(st)
    text, last, when = " · ".join(notes), f"Last outage  {st['last_outage']}", time_text(st)
    long = lambda s: d.textlength(s, font=F(18))
    beside = M + d.textlength(last, font=F(20)) + long(text) + 32 <= W - M - long(when)
    x = LOWX if wide_currents(st) else RLOW
    room = W - 8 - x
    if not notes or beside:
        row_axis(d, st, y, shown, scale)
        row_legend(d, st, y)
        pack_footer(d, st)
        return
    if long(text) > room - 8:       # several faults: keep each one, drop the extra words
        text = text.replace("last ", "").replace(" ago", "").replace("no data yet", "no data")
    if long(text) > room - 8:       # still too long: the whole line, over the axis labels
        d.rectangle((0, y, W, 445), fill=BLACK)
        fit(d, M, y, text, 18, W - 2 * M, 13, fill=WHITE)
    else:
        row_axis(d, st, y, shown, scale)
        d.rectangle((x - 7, y, W, 445), fill=BLACK)
        fit(d, x, y, text, 18, room, 14, fill=WHITE)
    d.line((0, 446, W, 446), fill=BLACK, width=2)
    up = 3 if st.get("stale_since") else 0      # clear of the stale border
    w = T(d, W - M, 454 - up, when, 18, anchor="ra")
    fit(d, M, 453 - up, last, 20, W - 2 * M - w - 16)


def render_packs(d, st):
    pack_header(d, st)
    if st.get("layout") in ("strips", "voltages"):
        row_top(d, st)
        pack_strips(d, st)
        return
    (battery_top if st["mode"] == "on_battery" else utility_top)(d, st)
    d.line((0, 154, W, 154), fill=BLACK, width=2)
    (pack_columns if st.get("layout") == "cells" else pack_lines)(d, st)
    pack_footer(d, st)


# ---- two or more units on one Pi (user, 2026-12-16) -------------------------
# Top: a battery column per unit; middle: one LOAD table with a column per unit; footer: NUT, last outage,
# each unit's link ages, IP and update time. No cell bars. A one-unit Pi keeps the frames above.

def _bat_col(d, u, x0, x1, y, on_batt):
    w = T(d, x1, y + 10, "BATTERY", 15, anchor="ra")
    T(d, x0, y + 8, clip(d, u["label"], 18, x1 - x0 - w - 12), 18, bold=True)
    bv = u.get("batt_v")
    w = T(d, x0, y + 26, f"{bv:.2f}" if bv is not None else "--.--", 50, bold=True)
    T(d, x0 + w + 6, y + 50, "V", 26, bold=True)
    room = x1 - x0
    TF(d, x0, y + 80, charge_text(u), 18, room)
    bar(d, x0, y + 104, x1, y + 120, charge_frac(u), u.get("tick"))
    t1, tc, at, off = u.get("min_to_shutdown"), u.get("min_to_cut"), threshold(u), u.get("manual_off")
    more = None
    if off:
        msg = "AC off by hand, stays off until turned on"
    elif not at and t1 is None:
        msg = "Shutdown thresholds not set yet"
    else:
        tail = " shutdown · no est." if t1 is None else f" shutdown ~{hm(t1)}"
        msg = clip(d, u.get("first_label") or "First stage", 18, room - d.textlength(tail, font=F(18))) + tail
        more = "  ·  ".join(x for x in (at, f"AC cut {hm(tc)}" if tc is not None and not on_batt else None) if x)
    size = 20
    while size > 14 and d.textlength(msg, font=F(size)) > room:
        size -= 1
    if off or (on_batt and at):
        d.rectangle((x0 - 3, y + 131, x0 + d.textlength(msg, font=F(size)) + 5, y + 154), fill=BLACK)
        T(d, x0 + 1, y + 131 + (20 - size) // 2, msg, size, fill=WHITE)
    else:
        T(d, x0, y + 131 + (20 - size) // 2, msg, size)
    if more:
        TF(d, x0, y + 157, more, 18, room)
    low = f"Lowest {u['cell_min_v']:.3f} V" + (f" ({u['low_at']})" if u.get("low_at") else "") + \
        (f"  ·  spread {u['spread_mv']} mV" if u.get("spread_mv") is not None else "")
    TF(d, x0, y + 181, low if u.get("cell_min_v") else "No cell data yet", 16, room)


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
    T(d, M, y, load_title(st), 15)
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
        text, size = unit_links(d, u, W // 2 - M - 10)
        T(d, W - M if i else M, y + 29 + (16 - size) // 2, text, size, anchor="ra" if i else "la")
    T(d, M, y + 52, st["pi_ip"], 16)
    T(d, W - M, y + 52, time_text(st), 16, anchor="ra")
    if st.get("stale_since"):
        d.rectangle((0, 0, W - 1, H - 1), outline=BLACK, width=6)
    return img


def render(st):
    img = Image.new("1", (W, H), WHITE)
    d = ImageDraw.Draw(img)
    if shows_packs(st):
        render_packs(d, st)
    else:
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
    "links": [("RS485", "", True), ("Bluetooth", "", True)], "snapshot": True,
    "last_outage": "11/28 00:42  ·  3 m 12 s", "pi_ip": "192.0.2.10", "updated": "14:32:05",
    # events
    "grid_lost_at": "14:19:25", "sec_on_battery": 760,
    "fsd_at": "15:24:10", "hosts_off": 3, "sec_to_ac_cut": 45,
    "ac_off_at": "15:26", "sec_stable": 754, "sec_required": 900, "ac_on_at": "16:14",
    "flickers": 2,
}

MULTI_SAMPLE = {
    "name": "DEMO", "paired": True, "mode": "normal", "snapshot": True, "sec_on_battery": 0, "stale_since": None,
    "nut": "NUT  3 clients  ·  DEMO1-hosts  ·  DEMO2-hosts", "last_outage": "12/12 03:10  ·  4 m 02 s",
    "grid_lost_at": "14:26:01", "pi_ip": "192.0.2.11", "updated": "14:32:07",
    "units": [
        {"id": "DEMO1", "label": "DEMO1 · PRIMARY", "batt_v": 54.10, "est_pct": 94, "soc_pct": 95, "full_v": 54.4, "empty_v": 48.0,
         "tick": 0.38, "min_to_shutdown": 840, "min_to_cut": 1260, "first_label": "Hosts", "cell_min_v": 3.392, "low_at": "EB 0 #7",
         "spread_mv": 6, "load_w": 212, "in_w": 226, "batt_txt": "−0.1 A idle", "mode_txt": "UPS passthrough",
         "max_temp_c": 38, "max_temp_where": "inverter", "links": [("RS485", "", True), ("Bluetooth", "", True)]},
        {"id": "DEMO2", "label": "DEMO2 · BACKUP", "batt_v": 53.90, "est_pct": 91, "soc_pct": 92, "full_v": 54.4, "empty_v": 48.0,
         "tick": 0.38, "min_to_shutdown": 780, "min_to_cut": 1200, "first_label": "Hosts", "cell_min_v": 3.381, "low_at": "HOST #3",
         "spread_mv": 8, "load_w": 198, "in_w": 0, "batt_txt": "+3.8 A from DEMO1", "mode_txt": "UPS passthrough",
         "max_temp_c": 36, "max_temp_where": "eb 0", "links": [("RS485", "", True), ("Bluetooth", "", True)]},
    ],
}

PREVIEWS = [
    ("Normal (with RS485 cells)", {}),
    ("Normal (Bluetooth only, before RS485)", {"cells": None}),
    ("On battery", {"mode": "on_battery", "snapshot": False, "batt_v": 52.48, "batt_a": -28.6, "in_w": 0,
                    "soc_pct": 71, "est_pct": 68.0, "cell_min_v": 3.180, "load_w": 1480, "min_to_shutdown": 65,
                    "updated": "14:32:05"}),
    ("Shutting down", {"mode": "shutting_down", "snapshot": False, "batt_v": 51.18, "cell_min_v": 3.050,
                       "load_w": 620, "hosts_up": 2, "updated": "15:24:25"}),
    ("Grid back, waiting to restore AC", {"mode": "restore", "snapshot": False, "batt_v": 51.92, "in_w": 828,
                                          "cell_min_v": 3.240, "soc_pct": 22, "est_pct": 19.0, "load_w": 0,
                                          "hosts_up": 0, "updated": "16:11:31"}),
    ("AC turned off by hand", {"mode": "manual_off", "grid": True, "in_w": 24, "load_w": 0, "batt_a": 0.0}),
    ("Stale data (bridge running, no fresh reads)", {"stale_since": "14:20", "snapshot": False,
                                                     "links": [("RS485", "last 12 m ago", False),
                                                               ("Bluetooth", "last 12 m ago", False)],
                                                     "updated": "14:20:02"}),
]
