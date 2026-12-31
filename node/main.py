"""pecron-node: one site's readers, history, shutdown logic, NUT server and read-only web page.

The standalone installation starts this service after setup.
A Pi can read several units (units.py); each runs on its own: readers, history, charge count, shutdown
and AC control. One web server and one NUT server cover them all.
Never transmits on RS485. Automatic AC and FSD require their respective arming flags.
Explicit manual jobs separately authorize AC control and graceful FSD, including across a restart.
"""

import os
import signal
import socket
import sys
import threading
from pathlib import Path

import yaml

import acjob
import standalone_admin
import protection
import nutd
import unit_identity
import units as unitcfg
from charge import ChargeCounter
from shutdown import Shutdown
from readers import BLEReader, RS485Reader
from state import State, now_iso, validate_hardware
from store import Store
from web import LOOPBACK, ensure_cert, serve, serve_https


class Unit:
    """Everything the node runs for one Pecron unit."""

    def __init__(self, ucfg, stop, nut_ok=None):
        self.cfg, self.id = ucfg, ucfg["unit"]["id"]
        self.store = Store(ucfg["data_dir"], ucfg.get("history_days", 30),
                           raw_log=ucfg.get("raw_log", False), raw_fsync=ucfg.get("raw_fsync", False))
        self.state = State(ucfg, self.store)
        self.state.on_event("node_start", {"version": "0.1"})
        self.readers = []
        if self.state.rs_enabled:
            self.state.charge = ChargeCounter(ucfg, ucfg["data_dir"])
            # Raw records predate the current adapter and cannot establish a new anchor.
            if not self.state.charge.load() and not ucfg["rs485"].get("generation"):
                n = self.state.charge.replay(tick=lambda: sd_notify("WATCHDOG=1"))
                self.state.charge.save()
                print(f"{now_iso()} {self.id}: charge estimate rebuilt from {n} raw RS485 records", flush=True)
            if ucfg.get("monitor_only") is True:
                self.readers.append(standalone_admin.reader(self.state, ucfg["rs485"]))
            else:
                self.readers.append(RS485Reader(ucfg["rs485"], self.state.on_record, self.state.on_event, stop))
        if ucfg.get("ble", {}).get("enabled", True):
            ble_cfg = dict(ucfg["ble"], monitor_only=ucfg.get("monitor_only") is True)
            self.readers.append(BLEReader(ble_cfg, self.state.on_record, self.state.on_event, stop))
        for r in self.readers:
            self.state.readers[r.name] = r
        ble = self.state.readers.get("ble")
        self.state.shutdown = Shutdown(ucfg, ucfg["data_dir"], self.state.on_event, ble.request_ac if ble else None,
                                       ble.cancel_ac if ble else None, nut_ok)
        self.state.shutdown.grid_sample = self.state.latest_grid
        self.state.shutdown.grid_live = self.state.grid_live   # checked right before each automatic AC write

    def start(self):
        for r in self.readers:
            r.start()


class StandaloneNames:
    """Refresh names and the shared display opt-in. Never reload readers or power settings."""

    def __init__(self, path, cfg, units):
        self.path = Path(path).with_name("identity.json")
        self.display = Path(path).with_name("display.json") if cfg.get("epaper", {}).get("managed") is True else None
        self.cfg, self.units = cfg, units
        self.revision = None
        self.failed = False

    def refresh(self):
        with nutd.admission:
            self._refresh()

    def _refresh(self):
        if self.display is not None:
            try:
                enabled = self.display.is_file()
            except OSError:
                enabled = False
            for u in self.units:
                with u.state.lock:
                    u.cfg["epaper"]["enabled"] = enabled
        try:
            data = unit_identity.read(self.cfg, self.path)
            revision = unit_identity.revision(data)
            if revision != self.revision:
                for u, row in zip(self.units, data["units"]):
                    old = u.cfg["unit"]
                    if not {old.get("short_code", u.id), *old.get("nut_aliases", [])}.issubset(
                            {row["short_code"], *row["aliases"]}):
                        raise ValueError("Cannot drop existing NUT connections")
                for u, row in zip(self.units, data["units"]):
                    with u.state.lock:
                        u.cfg["site"] = dict(self.cfg["site"], **data["location"])
                        u.cfg["unit"] = dict(u.cfg["unit"], name=row["name"], short_code=row["short_code"],
                                             nut_aliases=row["aliases"], retired_nut_ids=row.get("retired", []),
                                             identity_revision=revision)
                self.revision = revision
            self.failed = False
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            if not self.failed:
                print("Unit names unavailable. Keeping the last valid NUT connection IDs.", flush=True)
            self.failed = True


def nut_provider(units):
    """An active alias serves exactly the same stage as its replacement."""
    def provide():
        out = {}
        for u in units:
            meta = u.state.cfg["unit"]
            for name, entry in u.state.nut_view().items():
                out[f"{meta.get('short_code', u.id)}-{name}"] = entry
                for alias in meta.get("nut_aliases", []):
                    key = f"{alias}-{name}"
                    if key not in meta.get("retired_nut_ids", ()):
                        out[key] = dict(entry, alias=True)
        return out
    return provide


def sd_notify(msg):
    """systemd notify (WATCHDOG=1, READY=1) over $NOTIFY_SOCKET; nothing when not run by systemd."""
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sk:
            sk.sendto(msg.encode(), addr)
    except OSError:
        pass


def start_nut(units, cfg, availability, stop):
    """Start the NUT server; if the port can't be opened, keep trying every 30 s (Audit 2026-12-21: a failed
    start used to leave NUT off for good while the shutdown sequence carried on as if clients could hear it)."""
    if not cfg.get("nut", {}).get("enabled", False):
        return
    tries = 0
    while not stop.is_set():
        try:
            # Publish a replacement listener with the latest saved credentials.
            with nutd.admission:
                availability.server = nutd.serve(nut_provider(units), cfg, cfg["data_dir"], units[0].state.on_event)
                for u in units:
                    u.state.nut = availability.server
            if tries:
                units[0].state.on_event("nut_started", {"after_tries": tries})
            while not stop.wait(1):
                if not availability.server.worker.is_alive():
                    dead, availability.server = availability.server, None
                    for u in units:
                        u.state.nut = None
                    dead.server_close()
                    raise OSError("NUT listener stopped")
            return
        except OSError as e:
            tries += 1
            if tries in (1, 10) or tries % 120 == 0:
                units[0].state.on_event("nut_error", {"err": repr(e), "tries": tries})
            stop.wait(30)


def main(path):
    cfg = yaml.safe_load(open(path))
    ucfgs = unitcfg.expand(cfg)
    for uc in ucfgs:
        validate_hardware(uc)
    unitcfg.migrate(ucfgs, log=lambda m: print(f"{now_iso()} {m}", flush=True))
    stop = threading.Event()
    nut_ok = nutd.Availability(stop)
    units = [Unit(uc, stop, nut_ok) for uc in ucfgs]
    names = StandaloneNames(path, cfg, units) if unit_identity.eligible(cfg) else None
    if names:
        names.refresh()
    if names:
        # Never pick up a legacy controller's job during a migration.
        job_dir = Path(cfg["data_dir"]) / "local-actions"
        job_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        local_jobs = acjob.Jobs(units, job_dir, nut_ok)
        for u in units:
            protection.Protection(u, Path(path).parent, local_jobs)
        local_jobs.resume()
    for u in units:
        u.start()
    if names:
        standalone_admin.start(path, names, stop)
    threading.Thread(target=start_nut, args=(units, cfg, nut_ok, stop), daemon=True, name="nut-start").start()
    jobs = verifier = None
    if cfg.get("monitor_only") is not True:
        jobs = acjob.Jobs(units, cfg["data_dir"], nut_ok)
        verifier = acjob.Verifier(acjob.load_key(cfg["data_dir"]), cfg["data_dir"])
        for u in units:
            u.state.acjobs = jobs
        jobs.resume()

    def ticker():
        # systemd watchdog (WatchdogSec in pecron-node.service): pinged only after every unit's safety tick
        # finished, so a hung or dead ticker gets the node restarted (Audit 2026-12-21)
        while not stop.wait(5):
            if names:
                names.refresh()
            ok = True
            for u in units:
                try:
                    with u.state.reader_lock:
                        u.state.tick()
                except Exception as e:
                    ok = False
                    print(f"{now_iso()} {u.id}: tick error {e!r}", flush=True)
            if ok:
                sd_notify("WATCHDOG=1")

    threading.Thread(target=ticker, daemon=True, name="tick").start()

    http = cfg.get("http", {})
    host = http.get("host", "127.0.0.1")
    if host not in LOOPBACK:   # plain HTTP stays on the Pi itself (user, 2026-12-21); the LAN uses HTTPS
        units[0].state.on_event("config_ignored", {"key": "http.host", "why": "plain HTTP listens on 127.0.0.1 only; the LAN page is on HTTPS"})
        host = "127.0.0.1"
    srv = serve(units, cfg, host, http.get("port", 8080), jobs, verifier)
    servers = [srv]
    hport = http.get("https_port", 8443)
    if hport:
        try:
            cert, key = ensure_cert(cfg.get("data_dir", "/var/lib/pecron-node"))
            hsrv = serve_https(srv, cert, key, http.get("https_host", "0.0.0.0"), hport)
            servers.append(hsrv)
            threading.Thread(target=hsrv.serve_forever, daemon=True, name="https").start()
        except Exception as e:
            units[0].state.on_event("https_error", {"err": repr(e)})
            print(f"{now_iso()} HTTPS not started: {e!r}", flush=True)
    sd_notify("READY=1")

    def shutdown(*_):
        stop.set()
        for x in servers:
            threading.Thread(target=x.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    print(f"{now_iso()} pecron-node serving on {host}:{http.get('port', 8080)}"
          f"{f' + https :{hport}' if len(servers) > 1 else ''} · units {', '.join(u.id for u in units)}", flush=True)
    srv.serve_forever()
    stop.set()
    for u in units:
        with u.state.reader_lock:
            if "rs485" in u.state.readers:
                u.state.readers["rs485"].stop.set()
        u.state.on_event("node_stop", {})
    for u in units:
        for r in u.readers:
            r.join(timeout=15)
    for u in units:   # keep the last minute of charge counting across a restart (Neon QA 2026-12-21)
        if u.state.charge:
            try:
                with u.state.lock:
                    u.state.charge.save()
            except Exception as e:
                print(f"{now_iso()} {u.id}: charge save on stop failed {e!r}", flush=True)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "config.yaml")
