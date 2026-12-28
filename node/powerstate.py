"""Persistence boundary for power state. Only complete, validated records reach the controllers."""
import json
import logging
import os
import time


def number(v):
    return type(v) in (int, float) and -1e12 < v < 1e12


def timestamp(v):
    return number(v) and 0 < v < 4.1e9


def _object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate field")
    return obj


def load(path, validate, lost):
    try:
        with open(path, encoding="utf8") as f:
            data = json.load(f, object_pairs_hook=_object)
        why = validate(data)
        if not why:
            return data
    except FileNotFoundError:
        return None
    except (OSError, ValueError, OverflowError, RecursionError, TypeError) as e:
        why = type(e).__name__
    bad = f"{path}.bad-{time.time_ns()}"
    try:
        os.replace(path, bad)
    except OSError:
        bad = None
    logging.error("%s rejected (%s), quarantine %s", os.path.basename(path), why, bad or "failed")
    lost({"why": why, "kept_as": bad})
    return None


def store(path, data):
    """Single writer per path. Persist the rename too on the Pi."""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf8") as f:
        json.dump(data, f, allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    if hasattr(os, "O_DIRECTORY"):
        fd = os.open(os.path.dirname(path) or ".", os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
