"""Supervise the unchanged panel daemon on a fresh standalone installation.

systemd starts this process only while a display request exists. No hardware
imports in the supervisor. Rotation changes wait for the old driver to close.
"""
import json
from pathlib import Path
import signal
import subprocess
import sys
import threading


REQUEST = Path("/var/lib/pecron-nut/configured/display.json")
STATUS = Path("/run/pecron-epaper/status.json")
SPI = Path("/dev/spidev0.0")
PREPARED = Path("/run/pecron-spi-ready")
DAEMON = Path(__file__).with_name("epaperd.py")


def rotation():
    try:
        data = json.loads(REQUEST.read_text(encoding="utf-8"))
        value = data["rotate"]
        if data["enabled"] is True and type(value) is int and value in (0, 180):
            return value
    except FileNotFoundError:
        return None
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        pass
    raise ValueError("Invalid display request")


def waiting(state):
    temp = STATUS.with_suffix(".waiting")
    temp.write_text(json.dumps({"installed": False, "state": state, "note": {
        "restart": "Restart the Pi to finish enabling SPI.",
        "error": "Check SPI and the display connection.",
        "starting": "Waiting for the first display refresh.",
    }[state]}), encoding="utf-8")
    temp.replace(STATUS)


def supervise(stop):
    failed = None
    while not stop.is_set():
        desired = rotation()
        if desired is None:
            return
        if not SPI.exists():
            waiting("restart" if PREPARED.exists() else "error")
            stop.wait(5)
            continue
        if desired != failed:
            waiting("starting")
        failed = None
        child = subprocess.Popen([sys.executable, "-I", "-B", str(DAEMON), "--rotate", str(desired)])
        try:
            while not stop.wait(2) and desired == rotation():
                if child.poll() is not None:
                    failed = desired
                    waiting("error")
                    stop.wait(15)
                    break
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=60)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()


if __name__ == "__main__":
    done = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: done.set())
    signal.signal(signal.SIGINT, lambda *_: done.set())
    supervise(done)
