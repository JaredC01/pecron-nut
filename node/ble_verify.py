"""One standalone setup read. No pairing, monitoring loop or control commands."""
import json
import math
import os
from pathlib import Path
import signal
import sys


def number(value, maximum=1_000_000):
    return value if type(value) in (float, int) and 0 <= value <= maximum and math.isfinite(value) else None


def public_status(row):
    """Allow only display readings and an explicit conflict across the worker boundary."""
    if not isinstance(row, dict) or number(row.get("input_w")) is None:
        raise ValueError("Incomplete reading")
    if row.get("ac_conflict") is True:
        if "ac_on" not in row or row["ac_on"] is not None:
            raise ValueError("Conflicting switch reading")
        return dict(ac_on=None, ac_conflict=True, input_w=row["input_w"],
                    battery_pct=number(row.get("battery_pct"), 100), load_w=number(row.get("load_w")))
    if type(row.get("ac_on")) is not bool or type(row.get("ac_conflict", False)) is not bool:
        raise ValueError("Incomplete reading")
    return dict(ac_on=row["ac_on"], input_w=row["input_w"], battery_pct=number(row.get("battery_pct"), 100),
                load_w=number(row.get("load_w")))


def read_once(device):
    from ble_transport import BLETransport
    from readers import ble_bad
    import ble_switches

    link = BLETransport(device["auth_key"], device_address=device["ble_address"],
                        device_key=device["device_key"], controls=ble_switches.controls(device.get("switch_ids")))
    try:
        if not link.connect():
            raise ValueError("Connection failed")
        sample = link.read_status()
        if not isinstance(sample, dict) or ble_bad(sample):
            raise ValueError("Incomplete reading")
        ac = sample.get("ac_data_output_hm")
        return public_status(dict(ac_on=ble_switches.confirmed(sample), ac_conflict=ble_switches.conflict(sample),
                                  input_w=sample["total_input_power"],
                                  battery_pct=sample.get("battery_percentage"),
                                  load_w=ac.get("ac_output_power") if isinstance(ac, dict) else None))
    finally:
        try:
            link.disconnect()
        finally:
            link._cleanup()  # also release a partially opened gatttool session


def stop(*_):
    raise SystemExit(1)


if __name__ == "__main__":
    # The parent starts an isolated interpreter. Keep transport chatter off the result pipe.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    signal.signal(signal.SIGTERM, stop)
    with os.fdopen(os.dup(1), "w", encoding="ascii") as result:
        os.dup2(2, 1)  # stderr is DEVNULL
        try:
            sample = read_once(json.load(sys.stdin))
        except Exception:
            sys.exit(1)
        json.dump(sample, result, allow_nan=False)
