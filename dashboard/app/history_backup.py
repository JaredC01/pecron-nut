"""Stream a consistent, unit-scoped dashboard snapshot. Never import node runtime state."""
from array import array
from bisect import bisect_left
from contextlib import closing, contextmanager
from datetime import date, datetime
import gzip
import io
import json
import math
import shutil
import sqlite3

import nodehttp

LIMIT = 32 * 1024 * 1024  # encrypted file, including envelope
MAX_RAW = 512 * 1024 * 1024
MAX_LINE = 256 * 1024
# Fixed projection, never SQL, filenames or database images from an archive.
TABLES = {
    "minutes": "node_id,ts,data",
    "events": "node_id,ts,type,detail",
    "daily": "day,in_kwh,out_kwh,minutes,outages,outages_manual,outage_s",
    "outage_flags": "node_id,manual,username,ts",
}


class TooLarge(ValueError):
    pass


@contextmanager
def snapshot_reader(db):
    """A separate WAL reader leaves alert delivery, polling and the UI free to write."""
    path = db.q("PRAGMA database_list", one=True)["file"]
    if not path:
        raise ValueError
    with closing(sqlite3.connect(path)) as reader:
        reader.execute("PRAGMA query_only=ON")
        reader.execute("BEGIN")
        yield reader


def capture(db, units):
    output = io.BytesIO()
    total = 0
    with snapshot_reader(db) as reader, gzip.GzipFile(
            fileobj=output, mode="wb", compresslevel=3, mtime=0) as stream:
        for unit in units:
            uid = unit["id"]
            for table, fields in TABLES.items():
                sql = f"SELECT {fields} FROM {table} WHERE site=? ORDER BY 1"
                if table == "outage_flags":
                    # Ignore orphan flags so they cannot attach to a future outage.
                    sql = """SELECT f.node_id,f.manual,f.username,f.ts FROM outage_flags f JOIN events e
                             ON e.site=f.site AND e.node_id=f.node_id
                             WHERE f.site=? AND e.type='grid_back' ORDER BY 1"""
                for row in reader.execute(sql, ("local/" + uid,)):
                    line = (json.dumps([uid, table, *row], separators=(",", ":"), allow_nan=False) + "\n").encode()
                    total += len(line)
                    if len(line) > MAX_LINE or total > MAX_RAW or output.tell() > LIMIT:
                        raise TooLarge
                    stream.write(line)
    return output.getvalue()


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is not None or stamp.isoformat() != value:
        raise ValueError


def checked_payload(raw, table):
    if not isinstance(raw, str):
        raise ValueError
    obj = json.loads(raw)
    if not isinstance(obj, dict) or {"id", "ts", "type"} & obj.keys():
        raise ValueError
    if table == "minutes":
        for k, v in obj.items():
            if k == "cells":
                if not isinstance(v, dict) or any(not isinstance(frame, list) or
                        any(x is not None and type(x) not in (int, float) for x in frame)
                        for frame in v.values()):
                    raise ValueError
            elif k == "n":
                if type(v) is not int or v < 0:
                    raise ValueError
            elif not isinstance(v, list) or len(v) != 3 or any(type(x) not in (int, float, bool) for x in v):
                raise ValueError
    elif "seconds" in obj and type(obj["seconds"]) not in (int, float):
        raise ValueError
    return json.dumps(nodehttp.clean(obj), allow_nan=False, separators=(",", ":"))


class LowSpace(ValueError):
    pass


def unpack(compressed, units, conn=None, destination=None):
    """Validate on review. On apply, repeat checks inside the preference transaction."""
    ids = {u["id"] for u in units}
    # Capture emits each unit's events in ID order before its manual flags.
    outages = {uid: array("Q") for uid in ids}
    last = {}
    counts = dict.fromkeys(TABLES, 0)
    first = latest = None
    total = 0
    if not compressed.startswith(b"\x1f\x8b"):
        raise ValueError
    with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as stream:
        while line := stream.readline(MAX_LINE + 1):
            total += len(line)
            if len(line) > MAX_LINE or total > MAX_RAW:
                raise TooLarge
            uid, table, *row = json.loads(line)
            if uid not in ids or table not in TABLES or len(row) != len(TABLES[table].split(",")):
                raise ValueError
            key = "local/" + uid
            index = row[0]
            if table == "daily":
                if (not isinstance(index, str) or date.fromisoformat(index).isoformat() != index or
                        not all(type(n) in (float, int) and math.isfinite(n) for n in row[1:3]) or
                        not all(type(n) is int and abs(n) < 2**53 for n in row[3:])):
                    raise ValueError
            elif type(index) is not int or not 0 < index < 2**52:
                raise ValueError
            if (uid, table) in last and index <= last[uid, table]:
                raise ValueError
            last[uid, table] = index
            if table == "outage_flags":
                pos = bisect_left(outages[uid], index)
                if pos == len(outages[uid]) or outages[uid][pos] != index:
                    raise ValueError
                if type(row[1]) is not int or row[1] not in (0, 1) or not isinstance(row[2], str):
                    raise ValueError
                timestamp(row[3])
                row[2] = nodehttp.clean(row[2])
            elif table != "daily":
                timestamp(row[1])
                if table == "events":
                    if not isinstance(row[2], str):
                        raise ValueError
                    row[2] = nodehttp.clean(row[2])
                    if row[2] == "grid_back":
                        outages[uid].append(index)
                else:
                    first = min(first or row[1], row[1])
                    latest = max(latest or row[1], row[1])
                row[-1] = checked_payload(row[-1], table)
            counts[table] += 1
            if conn is not None:
                placeholders = ",".join("?" for _ in row)
                conn.execute(f"INSERT INTO {table}(site,{TABLES[table]}) VALUES(?,{placeholders})", [key, *row])
    if destination is not None:
        # Allow for indexes, WAL, checkpoint and the temporary retry marker.
        if shutil.disk_usage(destination).free < 4 * total + 2 * len(compressed) + 32 * 1024**2:
            raise LowSpace
    if conn is not None:
        for uid in ids:
            # The replacement node has an empty store. Keep its fetch cursors at zero
            # and translate incoming IDs into the next free dashboard range.
            offsets = {t + "_id": last.get((uid, t), 0) for t in ("minutes", "events")}
            conn.execute("INSERT INTO meta(k,v) VALUES(?,?)", ("history_base:local/" + uid, json.dumps(offsets)))
    return dict(minutes=counts["minutes"], events=counts["events"], daily=counts["daily"],
                flags=counts["outage_flags"], first=first, last=latest)
