"""Shared shutdown plan calculation, validation and persistence for local monitoring."""
import json
import os
from contextlib import contextmanager
from pathlib import Path

import powerstate
import unit_identity


@contextmanager
def editing(folder):
    """Serialize point updates and capacity commits across the two Pi processes."""
    if os.name != "posix":  # Synthetic Windows fixtures
        yield
        return
    import fcntl
    with (Path(folder) / ".practice.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def usable_wh(unit):
    """The same usable Wh ceiling must apply to the editor, restore and monitor."""
    limit = unit["ble"]["capacity_wh"]
    if not unit.get("measured"):
        charge = unit.get("charge") or {}
        if charge.get("reported_wh") and unit.get("rs485", {}).get("enabled"):
            return min(limit, round(51.2 * sum(charge["capacity_ah"].values())))
        return limit
    packs = measured(unit["measured"])["packs"]
    nv = unit["thresholds"]["nominal_v"] if unit.get("calibrated") else 50.9
    return min(limit, round(sum(p["ah"] for p in packs.values()) * nv))


def plan(thr, load_w=None, *, fixed=False):
    """Compute the same group and AC thresholds for preview, live monitoring and NUT."""
    net_w = thr.get("network_load_w", 0) / thr.get("light_load_eff", 0.85)            # from the cells
    full_w = (load_w if load_w else thr.get("full_load_w", 0)) / thr.get("full_load_eff", 0.9)
    cut = thr["reserve_wh"]
    groups = thr.get("groups") or []
    points = []
    for g in groups:
        if fixed and "wh" in g:
            wh = g["wh"]
        elif g.get("before_cut_min") is not None:
            wh = cut + g["before_cut_min"] / 60 * net_w
        else:
            wh = cut + thr.get("network_hold_h", 0) * net_w + g.get("shutdown_min", 0) / 60 * full_w
        points.append({"name": g["name"], "label": g.get("label", g["name"]), "wh": round(wh),
                       "backup_cell_v": g.get("backup_cell_v"), "shutdown_min": g.get("shutdown_min")})
    out = {"cut_wh": round(cut), "cut_cell_v": thr.get("reserve_cell_v"), "groups": points,
           "net_cells_w": round(net_w), "full_cells_w": round(full_w), "restore_min": thr.get("restore_min"),
           "ac_on_min_pct": thr.get("ac_on_min_pct"), "cycle_ac": thr.get("cycle_ac_after_shutdown", True)}
    return out


def sized(plan):
    if not plan or not plan.get("groups") or not plan.get("cut_wh"):
        return False
    groups = plan["groups"]
    # Five seconds per safety tick. The existing automatic controller adds
    # its own margin. Check against configured load, never just an idle sample.
    for index, group in enumerate(groups):
        watts = plan["full_cells_w"] if not index else plan.get("net_cells_w") or plan["full_cells_w"]
        gap = group["wh"] - plan["cut_wh"]
        if not watts or not group.get("shutdown_min") or gap * 3600 < watts * (60 * group["shutdown_min"] + 60):
            return False
        if index and group["wh"] >= groups[index-1]["wh"]:
            return False
    return True


# Operating reserve is independent of the graph scale and the bench rundown endpoint.
MIN_CELL_V = 3.10


class Changed(ValueError):
    pass


def operating_min(t):
    floor = t.get("cell_floor_v")
    return MIN_CELL_V if floor is None else max(MIN_CELL_V, floor)


def operating_cells(t):
    v = t.get("reserve_cell_v")
    backups = (g.get("backup_cell_v") for g in t.get("groups", ()))
    return v is None or (type(v) in (int, float) and operating_min(t) <= v <= 3.60
                         and all(b is None or (type(b) in (int, float) and v <= b <= 3.65) for b in backups))


def dynamic_values(t):
    first, second = t["groups"]
    # Undo the minutes-to-hours conversion without introducing a fractional
    # minute from floating point arithmetic or rounding a migrated setting.
    hours = t["network_hold_h"]
    minutes = hours * 60
    if round(minutes) / 60 == hours:
        minutes = round(minutes)
    return dict(full_load_w=t["full_load_w"], network_load_w=t["network_load_w"],
                hold_min=minutes,
                first_min=first["shutdown_min"], second_min=second["shutdown_min"],
                lead_min=second["before_cut_min"], reserve_wh=t["reserve_wh"],
                reserve_cell_v=t.get("reserve_cell_v"), first_cell_v=first.get("backup_cell_v"),
                second_cell_v=second.get("backup_cell_v"), restore_min=t.get("restore_min", 15),
                margin_pct=t.get("soc_fallback_margin_pct", 10))


def dynamic_thresholds(groups, capacity, values, *, cells, base=None):
    """Only copy editor inputs. Preserve group identities and measured efficiencies."""
    t = dict(base or {})
    if len(groups) != 2 or not isinstance(values, dict):
        raise ValueError("Dynamic points require two shutdown groups.")
    limits = dict(full_load_w=3600, network_load_w=3600, hold_min=10080, first_min=120,
                  second_min=120, lead_min=1440, reserve_wh=capacity, restore_min=1440, margin_pct=50)
    cell_keys = ("reserve_cell_v", "first_cell_v", "second_cell_v")
    if set(values) != set(limits).union(cell_keys):
        raise ValueError("Check the dynamic shutdown fields.")
    # Preserve an unchanged fraction from a calibrated migration. New inputs
    # and all shared settings must still be whole numbers.
    original = dynamic_values(base) if base else {}
    for field, maximum in limits.items():
        value = values[field]
        unchanged = type(value) is float and value == original.get(field)
        if (type(value) is not int and not unchanged) or not 1 <= value <= maximum:
            raise ValueError("Check the limits and use whole numbers for watts, Wh, minutes and percentages.")
    v = values
    if v["network_load_w"] > v["full_load_w"]:
        raise ValueError("The remaining load cannot exceed the full load.")
    if not v["second_min"] + 1 <= v["lead_min"] < v["hold_min"]:
        raise ValueError("Allow at least one extra minute for the second shutdown and keep its lead below the hold time.")
    cut, first, second = (v[k] for k in cell_keys)
    if not cells and any(x is not None for x in (cut, first, second)):
        raise ValueError("Lowest-cell triggers require RS485 on every affected unit.")
    if cells:
        def volts(n, minimum, maximum):
            return type(n) in (float, int) and minimum <= n <= maximum and round(n, 3) == n
        if not volts(cut, operating_min(t), 3.6):
            raise ValueError(f"Set the lowest-cell reserve between {operating_min(t):.3f} and 3.60 V, to the nearest millivolt.")
        if any(x is not None and not volts(x, cut, 3.65) for x in (first, second)):
            raise ValueError("Each backup voltage must be at least the reserve and at most 3.65 V.")
        if first is not None and second is not None and first < second:
            raise ValueError("The first group's voltage must be at least the second group's voltage.")
        t["reserve_cell_v"] = cut
    rows = [dict(name=g["name"], label=g["label"], shutdown_min=minutes)
            for g, minutes in zip(groups, (v["first_min"], v["second_min"]))]
    rows[1]["before_cut_min"] = v["lead_min"]
    for row, trigger in zip(rows, (first, second)):
        if trigger is not None:
            row["backup_cell_v"] = trigger
    hours = t["network_hold_h"] if v["hold_min"] == original.get("hold_min") else v["hold_min"] / 60
    t.update(groups=rows, reserve_wh=v["reserve_wh"], full_load_w=v["full_load_w"],
             network_load_w=v["network_load_w"], network_hold_h=hours,
             restore_min=v["restore_min"], soc_fallback_margin_pct=v["margin_pct"])
    preview = plan(t)
    if not sized(preview):
        raise ValueError("Allow more time before the reserve for shutdown, including a minute of margin after rounding.")
    if preview["groups"][0]["wh"] * 100 >= capacity * (100 - v["margin_pct"]):
        raise ValueError("The first shutdown point must fit within usable capacity after the safety margin.")
    return t


def shared_dynamic(groups, capacity, values, *, cells):
    t = dynamic_thresholds(groups, capacity, values, cells=cells)
    # Do not store computed Wh as fixed thresholds. Older readers must fail closed.
    return dict(mode="dynamic", configured=True, capacity_wh=capacity, values=values,
                groups=t["groups"], reserve_wh=t["reserve_wh"], full_load_w=t["full_load_w"],
                margin_pct=t["soc_fallback_margin_pct"])


def stored_thresholds(groups, capacity, data, *, cells):
    # A shared plan can include a Bluetooth-only unit. Adding RS485 later
    # must not silently create voltage triggers or invalidate the existing plan.
    values = data["values"]
    return dynamic_thresholds(groups, capacity, values,
                              cells=cells and values.get("reserve_cell_v") is not None)


def saved_points(groups, capacity, data, *, cells):
    if data.get("mode") == "dynamic":
        if not isinstance(data.get("values"), dict) or type(data.get("capacity_wh")) is not int:
            raise ValueError("Missing dynamic settings or capacity.")
        result = shared_dynamic(groups, capacity, data["values"],
                                cells=cells and data["values"].get("reserve_cell_v") is not None)
        if dict(result, capacity_wh=data.get("capacity_wh")) != data:
            raise ValueError("The saved dynamic plan no longer matches the shutdown groups.")
        return result
    return validate(groups, capacity, data)


def editors(cfg, path):
    """The web preview and the monitor both recompute the edit revision from saved data."""
    if not unit_identity.eligible(cfg) or not cfg["nut"]["enabled"]:
        return []
    groups, units = cfg["thresholds"]["groups"], cfg["units"]
    if len(groups) != 2:
        return []
    shared = bool(cfg.get("practice_file"))
    current = json.loads(path.read_text(encoding="utf8")) if shared else None
    if shared and any("thresholds" in u for u in units):
        return []
    names = {u["id"]: u["name"] for u in unit_identity.read(cfg, path.with_name("identity.json"))["units"]}
    rows = []
    for affected in ([units] if shared else [[u] for u in units]):
        u = affected[0]
        if not shared and not u.get("calibrated"):
            continue
        uid = "*" if shared else u["id"]
        name = "All units" if len(affected) > 1 else names[u["id"]]
        cells = all(x["rs485"]["enabled"] for x in affected)
        capacity = min(usable_wh(x) for x in affected)
        t = u.get("thresholds", {})
        if not shared:
            values = dynamic_values(t)
        elif current.get("mode") == "dynamic":
            values = current["values"]
        else:
            first, second = current["groups"]
            values = dict(full_load_w=current.get("full_load_w"), network_load_w=None, hold_min=None,
                          first_min=first.get("shutdown_min"), second_min=second.get("shutdown_min"),
                          lead_min=second["shutdown_min"] + 2 if second.get("shutdown_min") else None,
                          reserve_wh=current.get("reserve_wh"), reserve_cell_v=MIN_CELL_V if cells else None,
                          first_cell_v=None, second_cell_v=None, restore_min=15, margin_pct=current["margin_pct"])
        rev = unit_identity.revision([groups, affected, current, names])
        rows.append(dict(id=uid, name=name, revision=rev, capacity_wh=capacity, min_cell_v=operating_min(t),
                         has_cells=cells, full_eff=t.get("full_load_eff", 0.9), light_eff=t.get("light_load_eff", 0.85),
                         labels=[g["label"] for g in groups], values=values,
                         mode="dynamic" if not shared or current.get("mode") == "dynamic" else "fixed"))
    return rows


def prepare_dynamic(cfg, path, uid, revision, values):
    row = next((e for e in editors(cfg, path) if e["id"] == uid), None)
    if not row or row["revision"] != revision:
        raise Changed("The plan or unit changed. Refresh and review the settings again.")
    unit = next((u for u in cfg["units"] if u["id"] == uid), None)
    t = dynamic_thresholds(cfg["thresholds"]["groups"], row["capacity_wh"], values,
                           cells=row["has_cells"], base=unit["thresholds"] if unit else None)
    if unit:
        edited = dict(unit, thresholds=t)
        calibration(edited, cfg)
        check_load_plan(edited)
    return t, row


def check_load_plan(unit):
    if not unit.get("calibrated") or not unit.get("measured"):
        return
    t = unit["thresholds"]
    initial = (t["reserve_wh"] + t["network_hold_h"] * t["network_load_w"] / t["light_load_eff"]
               + t["groups"][0]["shutdown_min"] / 60 * t["full_load_w"] / t["full_load_eff"])
    if round(initial) >= usable_wh(unit) * (1 - t.get("soc_fallback_margin_pct", 10) / 100):
        raise ValueError("The measured energy is too low for the load-based shutdown plan.")


def measured(result):
    if not isinstance(result, dict) or set(result) != {"packs"}:
        raise ValueError("Invalid rundown")
    packs = result["packs"]
    if not isinstance(packs, dict) or "FF" not in packs or set(packs) - {"FF", "00", "01", "02", "03", "04", "05"}:
        raise ValueError("Invalid measured packs")
    for p in packs.values():
        if (not isinstance(p, dict) or set(p) != {"ah", "wh"}
                or any(type(n) not in (float, int) for n in p.values())
                or not 1 <= p["ah"] <= 1000 or not 40 <= p["wh"] / p["ah"] <= 60):
            raise ValueError("Invalid measured energy")
    return result


def calibrated(profile, groups, capacity):
    """Allow only measured values and two ordered load-based groups. No runtime state."""
    def check(ok):
        if not ok:
            raise ValueError("Invalid measured capacity or load-based shutdown settings.")

    def fields(obj, required, optional=()):
        check(isinstance(obj, dict) and set(required) <= obj.keys() <= set(required) | set(optional))

    def number(value, low, high):
        check(type(value) in (int, float) and low <= value <= high)
        return value

    fields(profile, ("pack_ah", "thresholds", "full_cell_v", "rest_a", "hold_s", "min_off_s"), ("pack_names",))
    ah = profile["pack_ah"]
    check(isinstance(ah, dict) and "FF" in ah and set(ah) <= {"FF", "00", "01", "02", "03", "04", "05"})
    for value in ah.values():
        number(value, 1, 1000)
    if "pack_names" in profile:
        names = profile["pack_names"]
        check(isinstance(names, dict) and names.keys() == ah.keys())
        for addr, label in names.items():
            # Preserve exact history keys without accepting arbitrary labels or a swapped pack.
            canonical = "HOST" if addr == "FF" else f"EB {int(addr, 16)}"
            check(isinstance(label, str) and label.upper() in (addr, canonical))
    number(profile["full_cell_v"], 3.35, 3.65)
    number(profile["rest_a"], 0.01, 10)
    number(profile["hold_s"], 1, 86400)
    number(profile["min_off_s"], 1, 86400)
    t = profile["thresholds"]
    fields(t, ("nominal_v", "groups", "reserve_wh", "reserve_cell_v", "network_hold_h",
               "network_load_w", "light_load_eff", "full_load_w", "full_load_eff", "restore_min"),
           ("soc_fallback_margin_pct", "cycle_ac_after_shutdown", "ac_on_min_pct", "cell_floor_v",
            "spread_warn_mv"))
    check(t.get("cycle_ac_after_shutdown", True) is True and t.get("ac_on_min_pct") is None)
    number(t.get("spread_warn_mv", 20), 1, 1000)
    number(t["restore_min"], 1, 1440)
    floor = number(t.get("cell_floor_v", 2.85), 2, 3.5)
    cut = number(t["reserve_cell_v"], floor, 3.6)
    wh = sum(ah.values()) * number(t["nominal_v"], 40, 60)
    check(type(capacity) is int and capacity == round(wh))
    margin = number(t.get("soc_fallback_margin_pct", 10), 1, 50)
    reserve = number(t["reserve_wh"], 1, wh)
    hold = number(t["network_hold_h"], 0, 168)
    full = number(t["full_load_w"], 1, 100000)
    net = number(t["network_load_w"], 1, full) / number(t["light_load_eff"], 0.01, 1)
    full /= number(t["full_load_eff"], 0.01, 1)
    check(isinstance(t["groups"], list) and len(t["groups"]) == len(groups) == 2)
    first, second = t["groups"]
    for g, expected in zip(t["groups"], groups):
        fields(g, ("name", "label", "shutdown_min"), ("before_cut_min", "backup_cell_v"))
        check(g["name"] == expected["name"] and g["label"] == expected["label"])
        number(g["shutdown_min"], 1, 120)
        if "backup_cell_v" in g:
            number(g["backup_cell_v"], cut, 3.65)
    check("before_cut_min" not in first and "before_cut_min" in second)
    lead = number(second["before_cut_min"], second["shutdown_min"] + 1, 1440)
    check(lead < hold * 60 and reserve + hold * net + first["shutdown_min"] / 60 * full < wh * (1 - margin / 100))
    return dict(capacity_ah=dict(ah), packs=sorted(ah), full_cell_v=profile["full_cell_v"],
                rest_a=profile["rest_a"], hold_s=profile["hold_s"])


def calibration(unit, cfg):
    """Rebuild the portable profile from the actual settings used by the monitor."""
    charge = unit["charge"]
    profile = dict(pack_ah=charge["capacity_ah"], thresholds=unit["thresholds"],
                   full_cell_v=charge["full_cell_v"], rest_a=charge["rest_a"], hold_s=charge["hold_s"],
                   min_off_s=cfg["ac_control"]["min_off_s"])
    if "names" in unit["rs485"]:
        profile["pack_names"] = unit["rs485"]["names"]
    if (not unit["rs485"]["enabled"] or not unit["rs485"]["port"] or not cfg["nut"]["enabled"]
            or cfg.get("practice_file") or calibrated(profile, cfg["thresholds"]["groups"],
                                                      unit["ble"]["capacity_wh"]) != charge):
        raise ValueError("Inconsistent calibrated unit.")
    return profile


def validate(groups, capacity, values):
    def number(row, key, maximum):
        value = row.get(key)
        if type(value) is not int or not 1 <= value <= maximum:
            raise ValueError("Check the whole numbers and limits for all shutdown settings.")
        return value

    if "mode" in values or "values" in values:
        raise ValueError("Use the dynamic shutdown editor for a load-based plan.")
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
        groups = cfg["thresholds"]["groups"]
        cells = cfg.get("rs485", {}).get("enabled") is True
        saved = saved_points(groups, min(capacity, usable_wh(cfg)), data, cells=cells)
        # Preserve the approved snapshot for exact comparison after restart. The
        # lower live ceiling is checked above on every load, never written back.
        saved["capacity_wh"] = capacity
        if saved.get("mode") == "dynamic":
            plan = stored_thresholds(groups, min(capacity, usable_wh(cfg)), saved, cells=cells)
        else:
            plan = dict(groups=saved["groups"], reserve_wh=saved["reserve_wh"],
                        full_load_w=saved["full_load_w"], soc_fallback_margin_pct=saved["margin_pct"])
        # Effective thresholds can stay identical after a change of rated capacity.
        if not startup:
            powerstate.store(str(active), saved)
    except (OSError, AttributeError, KeyError, TypeError, ValueError, RecursionError):
        return  # retain the last valid plan
    cfg["thresholds"] = plan
    return True
