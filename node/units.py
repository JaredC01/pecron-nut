"""The node's units: one config per Pecron unit this Pi reads.

A site can have several units (user, 2026-12-16). Each unit runs on its own: its own readers, history,
charge count, thresholds, shutdown and AC control, with its data in data_dir/units/<id>/. Unit IDs are short
codes. A NUT entry combines the unit ID and shutdown group ID (DEMO1-hosts).

Config, new form:
    units:
      - id: DEMO1
        name: Server Rack UPS
        model: E3800
        pair: null            # units with the same pair name power the same gear ("Both units together")
        rs485: {...}
        ble: {...}
        thresholds: {...}     # optional: overrides the site-wide block, key by key
Everything outside `units:` is the site-wide default for every unit.

The old single-unit form (`unit:` + `rs485:` + `ble:` at the top) still works as a list of one; its id
comes from unit.id.
"""

import copy
import os
import re
import shutil

ID_RE = re.compile(r"^[A-Za-z0-9_]{1,16}$")
UNIT_META = ("id", "name", "model", "pair")
MOVE_FILES = ("node.db", "node.db-wal", "node.db-shm", "charge.json", "shutdown.json", "raw")


def merge(base, over):
    """Deep merge: dicts merge key by key, anything else (lists too) is replaced."""
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else copy.deepcopy(v)
    return out


def expand(cfg):
    """-> [unit config]: each is a full node config for one unit, with cfg["unit"] = {id, name, model, pair}
    and cfg["data_dir"] = that unit's own folder. cfg["site_data_dir"] keeps the shared folder (NUT users)."""
    root = cfg["data_dir"]
    if "units" in cfg:
        base = {k: v for k, v in cfg.items() if k not in ("units", "unit")}
        raw = cfg["units"] or []
        out = []
        for u in raw:
            meta = {k: u.get(k) for k in UNIT_META}
            uc = merge(base, {k: v for k, v in u.items() if k not in UNIT_META})
            uc["unit"] = meta
            out.append(uc)
    else:
        uc = copy.deepcopy(cfg)
        meta = dict(uc.get("unit") or {})
        meta.setdefault("pair", None)
        uc["unit"] = {k: meta.get(k) for k in UNIT_META}
        out = [uc]
    if not out:
        raise ValueError("config: no units")
    seen = set()
    for uc in out:
        uid = uc["unit"].get("id")
        if not uid or not ID_RE.match(str(uid)):
            raise ValueError(f"config: unit id {uid!r} must be 1-16 letters, digits or _ (e.g. DEMO1)")
        if uid.upper() in seen:
            raise ValueError(f"config: unit id {uid} used twice")
        seen.add(uid.upper())
        uc["site_data_dir"] = root
        uc["data_dir"] = os.path.join(root, "units", uid)
    return out


def paired(units, uid):
    """Ids of the other units that power the same gear as uid (same pair name)."""
    me = next((u for u in units if u["unit"]["id"] == uid), None)
    p = me and me["unit"].get("pair")
    return [u["unit"]["id"] for u in units if p and u["unit"]["id"] != uid and u["unit"].get("pair") == p]


def migrate(units, log=print):
    """One-time move of a single-unit node's data (node.db, charge.json, shutdown.json, raw/) from the shared
    folder into the first unit's folder. Only when that folder has no node.db yet. Returns what moved."""
    first = units[0]
    src, dst = first["site_data_dir"], first["data_dir"]
    if os.path.exists(os.path.join(dst, "node.db")) or not os.path.exists(os.path.join(src, "node.db")):
        return []
    os.makedirs(dst, exist_ok=True)
    moved = []
    for name in MOVE_FILES:
        p = os.path.join(src, name)
        if os.path.exists(p):
            shutil.move(p, os.path.join(dst, name))
            moved.append(name)
    log(f"moved {', '.join(moved)} from {src} to {dst} (unit {first['unit']['id']})")
    return moved
