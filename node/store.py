"""Node storage: SQLite (1-minute history + events) and an optional raw JSONL log.

The minutes and events tables use increasing integer ids, so the central
dashboard can ask for "everything after id N" and fill any gap.
"""

import json
import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta


class Store:
    def __init__(self, data_dir, history_days=30, raw_log=False, raw_fsync=False):
        os.makedirs(data_dir, exist_ok=True)
        self.dir = data_dir
        self.db_path = os.path.join(data_dir, "node.db")
        self.history_days = history_days
        self.raw_log, self.raw_fsync = raw_log, raw_fsync
        self.lock = threading.Lock()
        self.db = sqlite3.connect(self.db_path, check_same_thread=False)
        from history_windows import BatteryHistory
        self.battery = BatteryHistory(self.db, self.lock)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("CREATE TABLE IF NOT EXISTS minutes (id INTEGER PRIMARY KEY, ts TEXT UNIQUE, data TEXT)")
        self.db.execute("CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, ts TEXT, type TEXT, detail TEXT)")
        self.db.execute("CREATE INDEX IF NOT EXISTS ev_ts ON events(ts)")
        self.db.commit()
        self._raw_day, self._raw_f = None, None

    # ---- raw log (every record; for tests)
    def raw(self, src, rec, ts):
        if not self.raw_log:
            return
        day = ts[:10].replace("-", "")
        with self.lock:
            if day != self._raw_day:
                if self._raw_f:
                    self._raw_f.close()
                os.makedirs(os.path.join(self.dir, "raw"), exist_ok=True)
                self._raw_f = open(os.path.join(self.dir, "raw", f"{day}.jsonl"), "a", buffering=1)
                self._raw_day = day
            self._raw_f.write(json.dumps({"src": src, "t": ts, **rec}, default=str) + "\n")
            if self.raw_fsync:
                self._raw_f.flush()
                os.fsync(self._raw_f.fileno())

    # ---- minutes
    def add_minute(self, ts, data):
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO minutes (ts, data) VALUES (?, ?)", (ts, json.dumps(data)))
            self.db.commit()

    def daily(self, days=30):
        """kWh in/out per day from the 1-minute averages (W avg / 60 = Wh)."""
        cut = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
        with self.lock:
            rows = self.db.execute("SELECT ts, data FROM minutes WHERE ts >= ? ORDER BY id", (cut,)).fetchall()
        out = {}
        for ts, d in rows:
            d = json.loads(d)
            day = out.setdefault(ts[:10], {"day": ts[:10], "in_kwh": 0.0, "out_kwh": 0.0, "minutes": 0})
            day["minutes"] += 1
            if "in_w" in d:
                day["in_kwh"] += d["in_w"][0] / 60000
            if "load_w" in d:
                day["out_kwh"] += d["load_w"][0] / 60000
        for v in out.values():
            v["in_kwh"], v["out_kwh"] = round(v["in_kwh"], 2), round(v["out_kwh"], 2)
        return list(out.values())

    def minutes(self, since_id=None, hours=None, limit=50000, fields=None, step=1, rollup=False):
        grouped = rollup and step > 1 and since_id is None
        rows = self._minutes(since_id, hours, limit, grouped)
        if grouped:
            from history_windows import compact
            return compact(rows, step, fields)
        if step > 1:
            rows = rows[::step]
        if fields:
            keep = set(fields) | {"id", "ts"}
            rows = [{k: v for k, v in r.items() if k in keep} for r in rows]
        return rows

    def _minutes(self, since_id=None, hours=None, limit=50000, grouped=False):
        q, args = "SELECT id, ts, data FROM minutes", []
        if since_id is not None:
            q += " WHERE id > ?"
            args.append(since_id)
        elif hours is not None:
            q += " WHERE ts >= ?"
            args.append((datetime.now() - timedelta(hours=hours)).isoformat(timespec="seconds"))
        # Chart windows follow wall time, even after clock corrections. Sync
        # cursors must always follow insertion order to avoid missing a row.
        q += " ORDER BY ts LIMIT ?" if since_id is None and hours is not None else " ORDER BY id LIMIT ?"
        args.append(limit)
        with self.lock:
            rows = self.db.execute(q, args).fetchall()
        decoded = ({"id": i, "ts": t, **json.loads(d)} for i, t, d in rows)
        return decoded if grouped else list(decoded)

    # ---- events
    def add_event(self, ts, etype, detail):
        with self.lock:
            cur = self.db.execute("INSERT INTO events (ts, type, detail) VALUES (?, ?, ?)",
                                  (ts, etype, json.dumps(detail, default=str)))
            self.db.commit()
            return cur.lastrowid

    def charge_events(self, hours):
        # A change must hold for a minute. 50k covers a full 31-day window.
        cut = (datetime.now() - timedelta(hours=hours)).isoformat(timespec="seconds")
        return self.events(types=("charge_start", "charge_end"), since_ts=cut, limit=50000)

    def events(self, since_id=None, limit=200, types=None, since_ts=None):
        q, args, where = "SELECT id, ts, type, detail FROM events", [], []
        if since_id is not None:
            where.append("id > ?")
            args.append(since_id)
        if since_ts is not None:
            where.append("ts >= ?")
            args.append(since_ts)
        if types:
            where.append("type IN (%s)" % ",".join("?" * len(types)))
            args += list(types)
        if where:
            q += " WHERE " + " AND ".join(where)
        q += " ORDER BY id DESC LIMIT ?" if since_id is None else " ORDER BY id LIMIT ?"
        args.append(limit)
        with self.lock:
            rows = self.db.execute(q, args).fetchall()
        return [{"id": i, "ts": t, "type": ty, **json.loads(d)} for i, t, ty, d in rows]

    EVENT_DAYS = 400   # events are small; keep more than a year (outage counts per year)

    def prune(self):
        """Hourly: minutes older than history_days, events older than EVENT_DAYS, raw logs older than history_days
        (Audit 2026-12-21: raw logs grew without limit)."""
        cut = (datetime.now() - timedelta(days=self.history_days)).isoformat(timespec="seconds")
        ecut = (datetime.now() - timedelta(days=self.EVENT_DAYS)).isoformat(timespec="seconds")
        with self.lock:
            self.db.execute("DELETE FROM minutes WHERE ts < ?", (cut,))
            self.db.execute("DELETE FROM events WHERE ts < ?", (ecut,))
            self.db.commit()
        rawdir = os.path.join(self.dir, "raw")
        day = (datetime.now() - timedelta(days=self.history_days)).strftime("%Y%m%d")
        try:
            for f in os.listdir(rawdir):
                if f.endswith(".jsonl") and f[:8].isdigit() and f[:8] < day:
                    os.remove(os.path.join(rawdir, f))
        except OSError:
            pass

    def size_mb(self):
        total = 0
        for root, _, files in os.walk(self.dir):
            for f in files:
                try:
                    total += os.path.getsize(os.path.join(root, f))
                except OSError:
                    pass
        return round(total / 1e6, 1)
