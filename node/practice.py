"""Shared validation of fixed, display-only shutdown points for standalone installs."""
import json
from pathlib import Path

import powerstate


def validate(groups, capacity, values):
    def number(row, key, maximum):
        value = row.get(key)
        if type(value) is not int or not 1 <= value <= maximum:
            raise ValueError("Check the whole numbers and limits for all shutdown settings.")
        return value

    submitted = values.get("groups")
    if not groups or not isinstance(submitted, list) or len(submitted) != len(groups):
        raise ValueError("Include every enabled shutdown group in setup order.")
    margin = number(values, "margin_pct", 50)
    upper = capacity * (100 - margin) / 100
    reserve = values.get("reserve_wh")
    if type(reserve) is not int or not 0 < reserve < upper:
        raise ValueError("Reserve must be a positive whole Wh value below capacity after the safety margin.")
    points = []
    for group, row in zip(groups, submitted):
        if not isinstance(row, dict) or row.get("name") != group["name"]:
            raise ValueError("The shutdown groups changed. Reload Admin and try again.")
        wh = number(row, "wh", capacity)
        if not reserve < wh < upper:
            raise ValueError("Points must decrease in order, below usable capacity after margin and above reserve.")
        points.append(dict(name=group["name"], label=group["label"], wh=wh,
                           shutdown_min=number(row, "shutdown_min", 120)))
        upper = wh
    return dict(configured=True, capacity_wh=capacity, groups=points, margin_pct=margin,
                reserve_wh=reserve, full_load_w=number(values, "full_load_w", 3600))


def revision(cfg):
    try:
        stat = Path(cfg["practice_file"]).stat()
        return stat.st_ino, stat.st_mtime_ns, stat.st_size
    except OSError:
        return None


def refresh(cfg, *, startup=False):
    """Never take control settings or group identities from the editable file."""
    if (not cfg.get("practice_file") or cfg.get("monitor_only") is not True
            or cfg.get("nut", {}).get("enabled") is not True
            or any(cfg.get(k, {}).get("armed") is not False for k in ("shutdown", "ac_control"))):
        return
    try:
        # A save during an outage is pending even across a process restart.
        # Each unit may return to idle at a different time.
        active = Path(cfg["data_dir"]) / "practice-active.json"
        path = active if startup else Path(cfg["practice_file"])
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("configured") is False:
            return True
        if data.get("configured") is not True:
            return
        capacity = data["capacity_wh"]
        if type(capacity) is not int or not 0 < capacity <= cfg["ble"]["capacity_wh"]:
            return
        saved = validate(cfg["thresholds"]["groups"], capacity, data)
        plan = dict(groups=saved["groups"], reserve_wh=saved["reserve_wh"],
                    full_load_w=saved["full_load_w"], soc_fallback_margin_pct=saved["margin_pct"])
        if plan == cfg["thresholds"]:
            return True
        if not startup:
            powerstate.store(str(active), saved)
    except (OSError, AttributeError, KeyError, TypeError, ValueError, RecursionError):
        return  # retain the last valid plan
    cfg["thresholds"] = plan
    return True
