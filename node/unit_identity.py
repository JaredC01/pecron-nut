"""Standalone display names and NUT aliases. Storage and routing always use the original IDs."""
import hashlib
import json
import re


def valid_monitor_password(value):
    return (isinstance(value, str) and re.fullmatch(r"[!-~]{16,128}", value) is not None
            and not set(value).intersection("\"'\\#"))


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
        if not isinstance(aliases, list) or len(aliases) > 256:
            raise ValueError("This unit cannot retain any more previous codes.")
        codes = [current, *map(code, aliases)]
        if uid not in codes or len(set(codes)) != len(codes):
            raise ValueError("Invalid previous unit codes.")
        for prefix in codes:
            if owners.setdefault(prefix.upper(), uid) != uid:
                raise ValueError("That code is in use or reserved by another unit's previous NUT connections.")
        clean = dict(id=uid, name=name(row.get("name")), short_code=current, aliases=aliases)
        retired = row.get("retired", [])
        known = legacy_ids(cfg, u, clean)
        if (not isinstance(retired, list) or not all(isinstance(n, str) for n in retired)
                or len(set(retired)) != len(retired) or not set(retired) <= set(known)):
            raise ValueError("Invalid retired NUT IDs.")
        if retired:
            clean["retired"] = sorted(retired)
        # Fully retired prefixes stay reserved to their original unit, but free a live slot.
        active = {n.split("-", 1)[0] for n in set(known) - set(retired)}
        if len(active if known else aliases) > 32:
            raise ValueError("This unit cannot retain any more previous codes.")
        result["units"].append(clean)
    return result


def legacy_ids(cfg, unit, row):
    groups = unit.get("thresholds", cfg["thresholds"])["groups"] if cfg["nut"]["enabled"] else []
    retired = set(row.get("retired", []))
    return [f"{c}-{g['name']}" for c in row["aliases"] for g in groups
            if f"{c}-{g['name']}" not in retired]


def retire(cfg, current, uid, nut_id):
    obj = validate(cfg, current)
    for unit, row in zip(cfg["units"], obj["units"]):
        if row["id"] == uid and nut_id in legacy_ids(cfg, unit, row):
            row.setdefault("retired", []).append(nut_id)
            return validate(cfg, obj)
    raise ValueError("Only previous NUT IDs can be removed.")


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


def reported_wh(value):
    """A reviewed page-03 energy weight, distinct from a manual Ah rating."""
    if isinstance(value, str) and re.fullmatch(r"bms:(?:[1-9][0-9]{3}|10000)", value):
        return int(value[4:])


def saved_ratings(unit):
    charge = unit.get("charge", {})
    ratings = dict(charge.get("capacity_ah", {}))
    for addr, wh in charge.get("reported_wh", {}).items():
        ratings[addr] = f"bms:{wh}"
    return ratings


def pack_settings(ratings):
    """Local setup uses fixed bus addresses as counter keys, independent of display labels."""
    if (not isinstance(ratings, dict) or "FF" not in ratings or
            any(not isinstance(k, str) or not re.fullmatch(r"FF|0[0-5]", k)
                or not (type(v) is int and v in (60, 75) or reported_wh(v))
                for k, v in ratings.items())):
        raise ValueError("Check the HOST and each expansion pack rating.")
    detected = {k: reported_wh(v) for k, v in ratings.items() if isinstance(v, str)}
    # Use the same nominal voltage as the manual 75/60 Ah options. This is
    # an equivalent for the charge counter, not a measured discharge capacity.
    ah = {k: detected[k] / 51.2 if k in detected else v for k, v in ratings.items()}
    return dict(capacity_ah=ah, packs=sorted(ah), **({"reported_wh": detected} if detected else {}))


def rating_revision(uid, adapter, saved):
    return revision([uid, adapter["port"], adapter.get("generation"), saved])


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
        retired = [n for n in old.get("retired", []) if n.split("-", 1)[0] != new["short_code"]]
        proposed["units"].append(dict(new, aliases=aliases, retired=retired))
    return validate(cfg, proposed)
