"""Read-only switch field selection and metering consistency checks."""
import hashlib
import json
from pathlib import Path


AC = "ac_switch_hm"
DC = "dc_switch_hm"


def validate(ids):
    # Never let a product map rename grid, power, charge, temperature or pack data.
    if (not isinstance(ids, dict) or set(ids) != {AC, DC}
            or any(type(i) is not int or not 1 <= i <= 65535 or i in range(1, 6)
                   or i in range(27, 38) or i in (47, 48, 49) for i in ids.values())
            or ids[AC] == ids[DC]):
        raise ValueError("Invalid switch field IDs")
    return {AC: ids[AC], DC: ids[DC]}


def product_ids(properties):
    """Only two unambiguous Boolean properties. Drop permissions and all other metadata."""
    if not isinstance(properties, dict):
        raise ValueError
    ids = {}
    for code in (AC, DC):
        entry = properties.get(code)
        if not isinstance(entry, dict) or entry.get("type") != "BOOL":
            raise ValueError
        ids[code] = entry.get("id")
    ids = validate(ids)
    for code, entry in properties.items():
        if code not in ids and isinstance(entry, dict) and entry.get("id") in ids.values():
            raise ValueError
    return ids


def controls(ids):
    if not ids:
        return None
    result = {name: {"id": i, "type": "BOOL", "access": "R"} for name, i in validate(ids).items()}
    # The pinned parser falls back per ID. A later generic 38/40 would otherwise
    # overwrite the real switch if that ID has a different meaning on this model.
    for i in (38, 40):
        if i not in ids.values():
            result[f"_unused_switch_{i}"] = {"id": i, "access": "R"}
    return result


def read(config):
    path = Path(config).with_suffix(".switches.json")
    try:
        return validate(json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return None


def revision(ids):
    return hashlib.sha256(json.dumps(validate(ids), sort_keys=True).encode()).hexdigest() if ids else None


def conflict(sample, output="ac"):
    """An unloaded outlet can be ON. Only positive output contradicts OFF."""
    if sample.get(output + "_switch_hm") is not False:
        return False
    data = sample.get(output + "_data_output_hm")
    if not isinstance(data, dict):
        return False
    for key in ("power", "voltage"):
        value = data.get(output + "_output_" + key)
        if type(value) in (int, float) and value > 0:
            return True
    return False


def confirmed(sample, output="ac"):
    flag = sample.get(output + "_switch_hm")
    return flag if type(flag) is bool and not conflict(sample, output) else None
