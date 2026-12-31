"""Link readers for the site node. Both are read-only.

RS485: passive Modbus tap on MJ32 pins 3 and 5 (never transmits).
BLE:   pecron-monitor's BLETransport. Reads, plus ONE write: the AC switch (ac_switch_hm), only when the
       shutdown logic asks for it (Shutdown, armed) via BLEReader.request_ac(). The write ack is unreliable on
       this firmware (encrypted 0x7036 reported as "rejected"), so success is judged by reading the switch back.
Each reader runs in its own thread and hands records to a callback.
"""

import os
import sys
import threading
import time
from time import monotonic

import yaml
import ble_switches

# ---------------------------------------------------------------- RS485


def crc16(data):
    c = 0xFFFF
    for b in data:
        c ^= b
        for _ in range(8):
            c = (c >> 1) ^ 0xA001 if c & 1 else c >> 1
    return c


def decode_reply(f, names):
    """f: full reply frame [addr 03 n data crc]. Field map from the 2026-12-14 capture."""
    d = f[3:-2]
    rec = {"addr": f"{f[0]:02X}", "name": names.get(f"{f[0]:02X}", f"{f[0]:02X}"), "raw": f.hex(" ")}
    if len(d) == 50:
        cells = [int.from_bytes(d[k:k + 2], "big") for k in range(0, 32, 2)]
        rec.update(
            cells=cells,
            pack_mv=int.from_bytes(d[32:34], "big"),
            temps_c=[b - 50 for b in d[34:37]],
            cur_raw=d[37:40].hex(" "),
            # byte 37 = direction (00 discharge, 01 charge), bytes 38-39 = size in 0.01 A
            # (seen charging 2026-12-14 16:58: 01 01 ff = 5.11 A). + = discharge, - = charge.
            cur_a=int.from_bytes(d[38:40], "big") / 100 * (-1 if d[37] == 1 else 1),
            cur_flag=d[37],
            soc=d[40],
            tail=d[41:].hex(" "),
        )
        if f[1] == 3:
            # Page 03 only. These payload offsets exclude the three framing bytes.
            # Keep the existing direction at offset 37 independent of the candidate flag.
            rec.update(bms_wh=int.from_bytes(d[42:44], "big"),
                       charging_flag=d[41] if d[41] in (0, 1) else None,
                       counter=int.from_bytes(d[48:50], "big"))
    rec["bad"] = check_reply(rec) if len(d) == 50 else "not a 50-byte pack reply"
    return rec


# Plausibility limits for one pack reply (Audit 2026-12-21): a CRC only proves the bytes weren't damaged on the
# wire, not that the BMS sent sane numbers. A reply outside these is dropped (counted as "rejected") and never
# reaches the charge count or the shutdown triggers.
CELL_MV = (2000, 3800)       # LFP cells: the unit itself cuts off about 2.83 V under load; full is about 3.55 V
PACK_SUM_MV = 300            # pack voltage must match the sum of its 16 cells within this
CUR_A_MAX = 150.0
TEMP_C = (-30, 90)


def check_reply(rec):
    """None when the decoded pack reply is plausible, else why not."""
    cells = rec.get("cells") or []
    if len(cells) != 16:
        return "cell count"
    if not all(CELL_MV[0] <= c <= CELL_MV[1] for c in cells):
        return "cell voltage out of range"
    if abs(rec["pack_mv"] - sum(cells)) > PACK_SUM_MV:
        return "pack voltage doesn't match its cells"
    if rec["soc"] > 100:
        return "SoC over 100"
    if abs(rec["cur_a"]) > CUR_A_MAX or rec["cur_flag"] not in (0, 1):
        return "current out of range"
    if not all(TEMP_C[0] <= x <= TEMP_C[1] for x in rec["temps_c"]):
        return "temperature out of range"
    return None


# The Bluetooth fields the grid / AC decisions rest on. A read without all of them (a partial or garbled
# session) is dropped instead of being taken as "no grid" (Audit 2026-12-21).
BLE_REQUIRED = {"device_status_hm": int, "total_input_power": (int, float), "ac_switch_hm": bool}


def ble_bad(kv, require_switch=True):
    """None when a Bluetooth read has every field the decisions need, with the right types, else why not."""
    for k, typ in BLE_REQUIRED.items():
        if not require_switch and k == ble_switches.AC:
            continue
        v = kv.get(k)
        if v is None or (typ is not bool and isinstance(v, bool)) or not isinstance(v, typ):
            return f"{k} missing or not {typ.__name__ if isinstance(typ, type) else 'a number'}"
    if kv["total_input_power"] < 0:
        return "negative input power"
    return None


class RS485Reader(threading.Thread):
    def __init__(self, cfg, on_record, on_event, stop):
        super().__init__(daemon=True, name="rs485")
        self.port = cfg["port"]
        self.managed = False
        self.opened_device = None
        self.names = {k.upper(): v for k, v in cfg.get("names", {}).items()}
        self.latency = cfg.get("latency_sysfs")
        self.on_record, self.on_event, self.stop = on_record, on_event, stop
        self.stats = {"replies": 0, "requests": 0, "crc_skipped": 0, "rejected": 0, "last_reject": None,
                      "opened": False, "polled": {}, "answered": {}}

    def run(self):
        import serial

        if self.latency:
            try:
                with open(self.latency, "w") as fh:
                    fh.write("1")
            except OSError:
                pass
        s, buf = None, bytearray()
        while not self.stop.is_set():
            try:
                if s is None:
                    s = serial.Serial(self.port, 115200, timeout=0.05,
                                      **({"exclusive": True} if self.managed else {}))
                    if self.managed:
                        info = os.fstat(s.fileno())
                        self.opened_device = (info.st_dev, info.st_rdev)
                    self.stats["opened"] = True
                    self.on_event("rs485_open", {})
                chunk = s.read(512)
            except (serial.SerialException, OSError) as e:
                if self.stats["opened"] or s is None:
                    self.on_event("rs485_error", {"err": str(e)})
                self.stats["opened"] = False
                if s is not None:
                    s.close()
                self.opened_device = None
                buf.clear()
                s = None
                self.stop.wait(5)
                continue
            if chunk:
                buf += chunk
            i = 0
            while len(buf) - i >= 8:
                if buf[i + 1] == 0x03 and buf[i + 2] == 0x80:
                    if crc16(buf[i:i + 6]) == int.from_bytes(buf[i + 6:i + 8], "little"):
                        a = f"{buf[i]:02X}"
                        self.stats["requests"] += 1
                        self.stats["polled"][a] = time.time()
                        i += 8
                        continue
                if buf[i + 1] == 0x03:
                    n = buf[i + 2]
                    end = i + 3 + n + 2
                    if end > len(buf):
                        break
                    f = bytes(buf[i:end])
                    if crc16(f[:-2]) == int.from_bytes(f[-2:], "little"):
                        rec = decode_reply(f, self.names)
                        bad = rec.pop("bad")
                        if bad:
                            self.stats["rejected"] += 1
                            self.stats["last_reject"] = f"{rec['name']}: {bad}"
                            if self.stats["rejected"] in (1, 10) or self.stats["rejected"] % 1000 == 0:
                                self.on_event("rs485_rejected", {"pack": rec["name"], "why": bad, "count": self.stats["rejected"]})
                        else:
                            self.stats["replies"] += 1
                            self.stats["answered"][rec["addr"]] = time.time()
                            self.on_record("rs485", rec)
                        i = end
                        continue
                i += 1
                self.stats["crc_skipped"] += 1
            del buf[:i]
            if len(buf) > 4096:
                buf.clear()
        if s:
            s.close()
        self.opened_device = None
        self.stats["opened"] = False


# ---------------------------------------------------------------- Bluetooth


class WriteAttempt:
    """A queue timestamp cannot distinguish the status read immediately before a send."""
    completed_m = None
    cancelled_m = None

    def cancelled_before(self, read_m):
        return self.cancelled_m is not None and read_m is not None and read_m > self.cancelled_m

    def verified_by(self, read_m):
        return self.completed_m is not None and read_m is not None and read_m > self.completed_m


class BLEReader(threading.Thread):
    def __init__(self, cfg, on_record, on_event, stop):
        super().__init__(daemon=True, name="ble")
        self.cfg, self.on_record, self.on_event, self.stop = cfg, on_record, on_event, stop
        self.stats = {"reads": 0, "connects": 0, "failures": 0, "connected": False,
                      "session_since": None, "name": None, "writes": 0, "partial": 0, "expired": 0}
        self.pending = None   # (want: bool, reason: str, deadline: monotonic) for the next pass of the loop
        self.lock = threading.Lock()

    def request_ac(self, want, reason, ttl=30.0, guard=None):
        """Queue an AC switch write; the reader thread sends it on its own connection (one BLE client only).
        The request expires after ttl seconds: a write that couldn't go out in time is dropped, never sent late
        (Audit 2026-12-21: a stale off-write could otherwise cut the AC long after its job had given up).
        It goes out only right after a good status read on the current connection, and only if guard() (when
        given) still says yes at that moment: the sender re-checks its own conditions against that fresh read
        (Astra Pass 2: a write queued before a Bluetooth gap must never go out blind on reconnect)."""
        with self.lock:
            self._discard_pending()
            ticket = WriteAttempt()
            self.pending = (bool(want), reason, monotonic() + ttl, guard, ticket)
            return ticket

    def _discard_pending(self):
        # Only a request still in the queue can be cancelled. Dispatch removes
        # it before touching the transport, including when the transport times out.
        if self.pending:
            self.pending[-1].cancelled_m = monotonic()
            self.pending = None

    def cancel_ac(self):
        """Drop a queued AC write that hasn't gone out yet."""
        with self.lock:
            self._discard_pending()

    def _write_ac(self, t, tsl, sample):
        with self.lock:
            req = self.pending
        if not req:
            return
        try:
            # Also covers requests queued between safety ticks or by a manual job.
            if self.cfg.get("monitor_only"):
                # Only the local safety controller can supply a write target.
                # Never use imported TSL, a read map alone or an unguarded request.
                authorize = getattr(self, "ac_authority", None)
                tsl = authorize(self.stats) if authorize and req[3] else None
            if not tsl or not sample or ble_switches.confirmed(sample) is None:
                self.stats["refused"] = self.stats.get("refused", 0) + 1
                self.on_event("ac_write_refused", {"want": req[0], "reason": req[1]})
            else:
                self._dispatch(req, t, tsl)
        finally:
            with self.lock:
                if self.pending is req:
                    self._discard_pending()

    def _dispatch(self, req, t, tsl):
        want, reason, deadline, guard, ticket = req
        if monotonic() > deadline:
            self.stats["expired"] += 1
            self.on_event("ac_write_expired", {"want": want, "reason": reason})
            return
        try:
            ok = guard() if guard else True
        except Exception as e:
            ok = False
            self.on_event("ac_write_error", {"err": f"check failed: {e!r}", "want": want})
        if not ok:
            self.stats["refused"] = self.stats.get("refused", 0) + 1
            self.on_event("ac_write_refused", {"want": want, "reason": reason})
            return
        sw = (tsl or {}).get("ac_switch_hm") or {}
        if sw.get("type") != "BOOL" or "W" not in str(sw.get("access", "")):
            self.on_event("ac_write_error", {"err": "ac_switch_hm not writable in the cached TSL", "want": want})
            return
        with self.lock:
            if self.pending is not req or self.stop.is_set() or monotonic() > deadline:
                return
            self.pending = None
        self.stats["writes"] += 1
        try:
            try:
                t.send_control(sw["id"], want, "BOOL", verify=False)
            finally:
                # Even a timeout may have operated the relay. The next read must follow it.
                ticket.completed_m = monotonic()
        except Exception as e:
            self.on_event("ac_write_error", {"err": repr(e), "want": want, "reason": reason})
            return
        self.on_event("ac_write", {"want": want, "reason": reason})

    def _read_status(self, transport):
        if not self.cfg.get("monitor_only"):
            return transport.read_status()
        # Apply between ordinary reads. Never give the new IDs to the write path.
        invalid = False
        try:
            ids = ble_switches.read(self.cfg["config"])
            transport.controls = ble_switches.controls(ids)
        except (ValueError, OSError, RecursionError):
            invalid = True
            ids = transport.controls = None
        kv = transport.read_status()
        if kv:
            for i in (38, 40):
                kv.pop(f"_unused_switch_{i}", None)
            # An unmapped model can reuse a generic switch ID for a number.
            # Isolate that value without accepting a truncated generic packet.
            error = invalid
            for key in (ble_switches.AC, ble_switches.DC):
                if invalid or ((ids or key in kv) and type(kv.get(key)) is not bool):
                    kv[key] = None
                    error = True
            if ble_switches.AC in kv and not ble_bad(kv, require_switch=False):
                self.stats["switch_map"] = ble_switches.revision(ids)
                self.stats["switch_error"] = error
        return kv

    def run(self):
        if self.cfg.get("pecron_monitor"):  # legacy checkout, otherwise use the installed package
            sys.path.insert(0, self.cfg["pecron_monitor"])
        from ble_transport import BLETransport  # noqa: E402

        with open(self.cfg["config"], encoding="utf-8") as config:
            pm = yaml.safe_load(config)
        dev = pm["devices"][0]
        self.stats["name"] = dev.get("ble_address")
        t = BLETransport(dev["auth_key"], device_address=dev["ble_address"],
                         device_key=dev["device_key"], controls=dev.get("tsl_cache"))
        fails = 0
        while not self.stop.is_set():
            try:
                if not t.connected:
                    self.stats["connected"] = False
                    if not t.connect():
                        fails += 1
                        self.stats["failures"] += 1
                        if fails in (1, 10) or fails % 60 == 0:
                            self.on_event("ble_connect_failed", {"count": fails})
                        t._cleanup()  # a stale gatttool blocks every later login
                        self.stop.wait(5)
                        continue
                    self.stats["connects"] += 1
                    self.stats["connected"] = True
                    self.stats["session_since"] = time.time()
                    self.on_event("ble_connected", {"after_failures": fails})
                    fails = 0
                kv = self._read_status(t)
                # Missing mapped switches must not discard independent NUT telemetry.
                optional = self.cfg.get("monitor_only") and kv and ble_switches.AC in kv and kv[ble_switches.AC] is None
                bad = ble_bad(kv, require_switch=not optional) if kv else None
                if kv and bad:
                    self.stats["partial"] += 1
                    if self.stats["partial"] in (1, 10) or self.stats["partial"] % 500 == 0:
                        self.on_event("ble_partial_read", {"why": bad, "count": self.stats["partial"]})
                elif kv:
                    self.stats["reads"] += 1
                    self.on_record("ble", kv)
                    if self.pending:   # only right after a good read: the guard sees what the unit says now
                        self._write_ac(t, dev.get("tsl_cache"), kv)
                else:
                    self.stats["empty"] = self.stats.get("empty", 0) + 1
                    if self.stats["empty"] in (1, 10) or self.stats["empty"] % 500 == 0:   # never floods the log
                        self.on_event("ble_empty_read", {"count": self.stats["empty"]})
                    t._cleanup()
                    self.stop.wait(2)   # no tight reconnect loop (Neon QA 2026-12-21)
            except Exception as e:  # keep the reader alive through anything
                self.on_event("ble_error", {"err": repr(e)})
                try:
                    t._cleanup()
                except Exception:
                    pass
                self.stop.wait(5)
        try:
            t.disconnect()
        except Exception:
            pass
