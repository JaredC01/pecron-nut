"""Cell spread that means something, per pack per day.

Spread under load includes each cell's internal resistance, so it grows with current
and settles afterwards. The real balance of a pack shows at rest: grid present for the
whole minute and the pack current near zero.

LFP spread also depends on the charge level. In the flat middle of the curve
(average cell about 3.37 V or below) a few mV of spread is the whole story; near full
(3.50 V and up) cell voltages climb steeply and small differences show as tens of mV.
So two numbers per day, measured at fixed points on the curve:
  rest = median resting spread while the average cell is in the flat zone
  top  = median resting spread while the average cell is at the top of a full charge
         (the most sensitive sign of imbalance, since it shows first at the top)
Shared by the node (web.py) and the central dashboard (copied into its image).
"""

from statistics import median

CELLS = 16


def resting_daily(rows, packs, rest_max_a=1.0, flat_max_v=3.37, top_min_v=3.50):
    days = {}
    for r in rows:
        g = r.get("grid")
        if not g or g[1] != 1:          # grid must be present for the whole minute
            continue
        d = days.setdefault(r["ts"][:10], {"rest": {}, "top": {}})
        for n in packs:
            sp, a, v = r.get(f"{n}.spread"), r.get(f"{n}.a"), r.get(f"{n}.v")
            if not sp or not a or not v or max(abs(a[1]), abs(a[2])) >= rest_max_a:
                continue
            cell = v[0] / CELLS
            if cell <= flat_max_v:
                d["rest"].setdefault(n, []).append(sp[0])
            elif cell >= top_min_v:
                d["top"].setdefault(n, []).append(sp[0])
    out = []
    for day in sorted(days):
        v = days[day]
        if not v["rest"] and not v["top"]:
            continue
        out.append({"day": day,
                    "rest": {n: round(median(x), 1) for n, x in v["rest"].items()},
                    "minutes": {n: len(x) for n, x in v["rest"].items()},
                    "top": {n: round(median(x), 1) for n, x in v["top"].items()},
                    "top_minutes": {n: len(x) for n, x in v["top"].items()}})
    return out


def fields_for(packs):
    return ["grid"] + [f"{n}.{k}" for n in packs for k in ("spread", "a", "v")]
