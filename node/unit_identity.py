"""Standalone display names and NUT aliases. Storage and routing always use the original IDs."""
import hashlib
import json
import re


def code(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,16}", value) or value.upper() == "ALL":
        raise ValueError("Use 1–16 letters, digits or underscores for each code. ALL is reserved.")
    return value


def name(value):
    if not isinstance(value, str) or not re.fullmatch(r"[\w .()+/-]{1,64}", value) or not value.strip():
        raise ValueError("Use 1–64 letters, digits or simple punctuation for each name.")
    return value.strip()


def location(value):
    if not isinstance(value, dict):
        raise ValueError("Enter the location name and code.")
    return dict(name=name(value.get("name")), code=code(value.get("code")))


def eligible(cfg):
    return (cfg.get("monitor_only") is True and cfg.get("site", {}).get("id") == "local" and bool(cfg.get("units"))
            and all(cfg.get(k, {}).get("armed") is False for k in ("shutdown", "ac_control"))
            and all(not ({"shutdown", "ac_control", "monitor_only"} & u.keys()) for u in cfg["units"]))


def validate(cfg, obj):
    if not eligible(cfg):
        raise ValueError("Only disarmed standalone installations support changes.")
    rows = obj.get("units") if isinstance(obj, dict) else None
    if not isinstance(rows, list) or len(rows) != len(cfg["units"]):
        raise ValueError("Refresh the unit list and try again.")
    result = dict(location=location(obj.get("location")), units=[])
    owners = {}
    for u, row in zip(cfg["units"], rows):
        uid = u["id"]
        if not isinstance(row, dict) or row.get("id") != uid:
            raise ValueError("Refresh the unit list and try again.")
        current = code(row.get("short_code"))
        aliases = row.get("aliases")
        if not isinstance(aliases, list) or len(aliases) > 32:
            raise ValueError("This unit cannot retain any more previous codes.")
        codes = [current, *map(code, aliases)]
        if uid not in codes or len(set(codes)) != len(codes):
            raise ValueError("Invalid previous unit codes.")
        for prefix in codes:
            if owners.setdefault(prefix.upper(), uid) != uid:
                raise ValueError("That code is in use or reserved by another unit's previous NUT connections.")
        result["units"].append(dict(id=uid, name=name(row.get("name")), short_code=current, aliases=aliases))
    return result


def read(cfg, path):
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        obj = dict(location=dict(name=cfg["site"]["name"], code=cfg["site"].get("code", "local")),
                   units=[dict(id=u["id"], name=u["name"], short_code=u["id"], aliases=[])
                          for u in cfg["units"]])
    return validate(cfg, obj)


def revision(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def propose(cfg, current, body):
    rows = body.get("units")
    if not isinstance(rows, list) or len(rows) != len(current["units"]):
        raise ValueError("Refresh the unit list and try again.")
    proposed = dict(location=body.get("location"), units=[])
    for old, new in zip(current["units"], rows):
        if not isinstance(new, dict) or set(new) != {"id", "name", "short_code"}:
            raise ValueError("Only names and codes can change here.")
        # Never allow a former public ID to be assigned to another physical unit.
        aliases = [c for c in [old["short_code"], *old["aliases"]] if c != new["short_code"]]
        proposed["units"].append(dict(new, aliases=aliases))
    return validate(cfg, proposed)
