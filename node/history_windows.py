"""Time-based chart windows, shared by the node and the dashboard.

Keep synchronization and ordinary API reads lossless and backward compatible.
Only chart requests opt in. Each stored minute has equal weight in the mean.
"""

import json
import threading
from datetime import datetime, timedelta
from itertools import chain, groupby
from math import isfinite


def _cell(value):
    return type(value) in (int, float) and 0 < value < 10000


def _cell_series(rows, start):
    # A missing cell_min with samples means the node repeated a cached frame.
    # Keep those frames for continuity, never for extrema or fresh averages.
    packs = {}
    for ts, row in rows:
        carried = bool(row.get("n") and not row.get("cell_min"))
        for name, frame in (row.get("cells") or {}).items():
            if not isinstance(frame, list) or not frame:
                continue
            fresh, held = packs.setdefault(name, ([], []))
            (held if carried else fresh).append((int((ts - start).total_seconds() // 60), frame))
    cells, details = {}, {}
    for name, (fresh, held) in packs.items():
        means, lows, highs, offsets = [], [], [], []
        for i in range(16):
            values = [(frame[i], offset) for offset, frame in fresh
                      if i < len(frame) and _cell(frame[i])]
            if values:
                lo, at = min(values)
                hi = max(values)[0]
                mean = round(sum(v for v, _ in values) / len(values), 1)
            else:
                lo = hi = at = mean = None
            means.append(mean)
            lows.append(lo)
            highs.append(hi)
            offsets.append(at)
        cells[name] = means if fresh else [v if _cell(v) else None for v in held[-1][1][:16]]
        details[name] = dict(lo=lows, hi=highs, at=offsets, fresh=len(fresh), reused=len(held))
    return cells, details


def _metric(triple):
    return isinstance(triple, list) and len(triple) == 3 and all(
        type(v) in (int, float) and isfinite(v) for v in triple)


def _window(rows, start, step, fields):
    out = dict(ts=start.isoformat(timespec="seconds"), minutes=len(rows), step=step, off=[])
    metrics = {}
    for ts, row in rows:
        # Cross-pack hottest sensor for each minute, before averaging over time.
        temperatures = [v for k, v in row.items() if k.endswith(".t") and (not fields or k in fields)
                        and _metric(v)]
        if temperatures:
            row = {**row, "hot_c": [max(values) for values in zip(*temperatures)]}
        for key, triple in row.items():
            if key in ("cells", "n") or (fields and key not in fields and key != "hot_c"):
                continue
            if not _metric(triple):
                continue
            avg, lo, hi = triple
            prev = metrics.get(key)
            # Keep each power peak's actual minute. Equal highs retain the first occurrence.
            if key in ("load_w", "in_w") and (prev is None or hi > prev[2]):
                out["peak_ts" if key == "load_w" else "grid_peak_ts"] = row["ts"]
            if key == "grid" and lo == 0:
                m = int((ts - start).total_seconds() // 60)
                if out["off"] and out["off"][-1][1] >= m:
                    out["off"][-1][1] = max(out["off"][-1][1], m + 1)
                else:
                    out["off"].append([m, m + 1])
            metrics[key] = ((prev[0] + avg, min(prev[1], lo), max(prev[2], hi), prev[3] + 1)
                            if prev else (avg, lo, hi, 1))
    for name, (total, lo, hi, count) in metrics.items():
        out[name] = [round(total / count, 4), lo, hi]
    if not fields or "n" in fields:
        out["n"] = sum(row.get("n") or 0 for _, row in rows)
    if not fields or "cells" in fields:
        out["cells"], out["cell_stats"] = _cell_series(rows, start)
    return out


def compact(minutes, step, fields):
    """Input ordered by node-local timestamp. No interpolation across gaps."""
    dated = ((datetime.fromisoformat(r["ts"]), r) for r in minutes)
    width = timedelta(minutes=step)
    # Anchor at the first stored minute, so a partial last window is retained.
    first = next(dated, None)
    if first is None:
        return []
    origin = first[0]
    keep = set(fields or ())
    groups = groupby(chain([first], dated), lambda item: (item[0] - origin) // width)
    return [_window(list(rows), origin + k * width, step, keep) for k, rows in groups]


class BatteryHistory:
    """Read-only, unit-scoped battery history. Shared wire format on both servers.

    The overview needs only voltage extrema and one source flag per minute.
    Cache those by calendar day and invalidate on new or replaced minute IDs.
    Never hold the monitoring database lock while decoding JSON.
    """

    def __init__(self, connection, lock):
        self.db, self.lock = connection, lock
        self.days = {}
        self.summary_lock = threading.Lock()

    def _query(self, sql, args):
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    def _minutes(self, site, day, summary):
        start = day.isoformat()
        end = (day + timedelta(days=1)).isoformat()
        key = (site, start)
        field = "id" if site is None else "node_id"
        where = " FROM minutes WHERE ts >= ? AND ts < ?"
        args = [start, end]
        if site is not None:
            where += " AND site = ?"
            args.append(site)
        if summary:
            version = tuple(self._query("SELECT count(*), max(" + field + ")" + where, args)[0])
            cached = self.days.get(key)
            if cached and cached[0] == version:
                return cached[1]
        # Keep only the newest copy of each repeated wall minute.
        rows = self._query("SELECT ts, data" + where + " ORDER BY ts, " + field, args)
        result = []
        for ts, data in dict(rows).items():
            r = json.loads(data)
            cells = r.get("cells") or {}
            source = 2 if not cells else (1 if r.get("n") and not r.get("cell_min") else 0)
            volts = r.get("batt_v")
            volts = volts if _metric(volts) else None
            if summary:
                result.append((ts, source, volts))
            else:
                # Only send metric triples needed by the six history views.
                values = {k: v for k, v in r.items() if
                          (k in ("load_w", "grid", "in_w", "est_pct") or k.endswith((".a", ".t")))
                          and _metric(v)}
                result.append([ts, source, volts, cells, values])
        if summary:
            self.days[key] = version, result
        return result

    def _events(self, site, start, end):
        sql = "SELECT e.id, e.ts, e.type, e.detail, 0 FROM events e WHERE "
        args = []
        if site is not None:
            sql = ("SELECT e.node_id, e.ts, e.type, e.detail, f.manual FROM events e "
                   "LEFT JOIN outage_flags f ON f.site=e.site AND f.node_id=e.node_id WHERE e.site=? AND ")
            args.append(site)
        sql += ("e.ts >= ? AND e.ts < ? AND e.type IN ('grid_back','charge_start','charge_end') "
                "ORDER BY e.ts, 1 LIMIT 50001")
        rows = self._query(sql, [*args, start.isoformat(), end.isoformat()])
        if len(rows) > 50000:
            raise ValueError("Too many battery events")
        fields = ("since", "seconds", "min_v", "min_cell", "first_est", "est", "kind", "source", "grid")
        out = []
        for i, ts, kind, raw, manual in rows:
            e = json.loads(raw)
            out.append(dict(id=i, ts=ts, type=kind, manual=bool(manual),
                            **{k: e[k] for k in fields if k in e}))
        return out

    def read(self, query, site=None):
        # Only completed minutes. Pages are calendar days so a tab can reuse
        # unchanged days across refreshes without transferring all 30 days.
        end = datetime.now().replace(second=0, microsecond=0)
        start = end - timedelta(days=30)
        day = query.get("day")
        if day is not None:
            try:
                date = datetime.strptime(day, "%Y-%m-%d").date()
            except (ValueError, TypeError):
                return 400, {"error": "invalid day"}
            # A page requested from a just-expired index can cross midnight.
            # The day has left retention. Never return any data outside it.
            if date == start.date() - timedelta(days=1):
                return 200, []
            if date < start.date() or date > end.date():
                return 400, {"error": "day outside history"}
            return 200, [r for r in self._minutes(site, date, False)
                         if start.isoformat() <= r[0] < end.isoformat()]
        if query.get("events") == "1":
            return 200, self._events(site, start, end)
        with self.summary_lock:
            self.days = {k: v for k, v in self.days.items() if k[1] >= start.date().isoformat()}
            days, flags, low, high = {}, bytearray(b"2" * 43200), None, None
            for offset in range(31):
                day = start.date() + timedelta(days=offset)
                rows = self._minutes(site, day, True)
                if not rows:
                    continue
                first = last = None
                count = 0
                for ts, source, volts in rows:
                    i = int((datetime.fromisoformat(ts) - start).total_seconds() // 60)
                    if 0 <= i < len(flags):
                        first = first or ts
                        last = ts
                        count += 1
                        flags[i] = 48 + source
                        if volts:
                            if low is None or volts[1] < low["v"]:
                                low = dict(v=volts[1], ts=ts)
                            if high is None or volts[2] > high["v"]:
                                high = dict(v=volts[2], ts=ts)
                if count:
                    days[day.isoformat()] = (count, self.days[site, day.isoformat()][0][1], first, last)
            return 200, dict(start=start.isoformat(), days=days, sources=flags.decode(),
                             kept=dict(lo=low, hi=high))
