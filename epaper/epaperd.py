"""pecron-epaper: shows the node's e-paper frame on the Waveshare 3.97" panel.

A separate service on purpose (user, 2026-12-21): it only reads the frame the node already draws
(GET /api/v1/epaper.png), so a panel hang or crash can never stall the node's safety logic. Runs as the
`pecron` user (spi + gpio groups), system Python (python3-pil, python3-spidev, python3-lgpio).

Refresh rules:
- poll every POLL_S for routine snapshots and urgent updates from the node;
- partial refresh (about 1 s, no flash) for small changes;
- full refresh (about 3 s, flashes) on a large change once FULL_MIN_S has elapsed since the last full,
  after MAX_PARTIALS on the next change, or after FULL_MAX_S even on a static frame;
- the panel stays awake while the service runs (deep sleep only on stop);
- node unreachable for NODE_DOWN_S: the last frame stays, with the stale border and a black
  "NODE NOT RUNNING" band over the footer (cleared when the node answers again).
Status for the node page: /run/pecron-epaper/status.json.
Usage: python3 epaperd.py [--url http://127.0.0.1:8080] [--rotate 0|180] [--once]
"""
import argparse
import http.client
import io
import json
import os
import signal
import socket
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parent))
import panel  # noqa: E402

POLL_S = 1
MIN_GAP_S = 2
# Routine snapshots hit the wall-clock limit first. Even at the fastest
# allowed cadence the count alone cannot cause a flash within five minutes.
MAX_PARTIALS = 150
FULL_MAX_S = 20 * 60
FULL_MIN_S = 5 * 60      # avoid two flashes when a short outage clears
BIG_CHANGE = 0.20        # share of pixels changed that counts as a new screen
NODE_DOWN_S = 60
STATUS = Path("/run/pecron-epaper/status.json")
FONT = Path(__file__).resolve().parent / "fonts" / "DejaVuSans-Bold.ttf"
W, H = panel.W, panel.H


def log(*a):
    print(datetime.now().strftime("%H:%M:%S"), *a, flush=True)


def fetch(url):
    with urllib.request.urlopen(url + "/api/v1/epaper.png", timeout=8) as r:
        return Image.open(io.BytesIO(r.read())).convert("1")


def ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("192.0.2.1", 9))
        a = s.getsockname()[0]
        s.close()
        return a
    except OSError:
        return "no network"


def node_down(last, since):
    """Last frame + the approved stale border + a black band over the footer."""
    img = last.copy() if last is not None else Image.new("1", (W, H), 1)
    d = ImageDraw.Draw(img)
    f1, f2 = ImageFont.truetype(str(FONT), 28), ImageFont.truetype(str(FONT), 16)
    d.rectangle((0, 400, W, H), fill=0)
    d.text((24, 410), f"NODE NOT RUNNING SINCE {since}", font=f1, fill=1)
    d.text((24, 448), f"Monitoring, NUT and AC restore are stopped until it is back · {ip()}", font=f2, fill=1)
    chip = f"NO DATA SINCE {since}"                # the approved stale chip, over whatever the header said
    f4 = ImageFont.truetype(str(FONT), 24)
    tw = d.textlength(chip, font=f4)
    d.rounded_rectangle((W - 16 - tw - 34, 8, W - 14, 54), radius=9, fill=1)   # same box as dash.py's chip (M = 16)
    d.rounded_rectangle((W - 16 - tw - 32, 10, W - 16, 52), radius=8, fill=0)
    d.text((W - 16 - 16, 18), chip, font=f4, fill=1, anchor="ra")
    d.rectangle((0, 0, W - 1, H - 1), outline=0, width=6)
    if last is None:
        f3 = ImageFont.truetype(str(FONT), 36)
        d.text((W // 2, 190), "Waiting for the node", font=f3, fill=0, anchor="mm")
    return img


class ObservedPanel(panel.Panel):
    """Observe BUSY only around the actual update, never count reset as a reply.

    Keep the driver commands, wait and timeout intact. An idle pin alone
    (including an unplugged panel) cannot confirm a refresh.
    """
    updating = False
    responded = False

    def _busy(self):
        level = panel.lgpio.gpio_read(self.h, panel.BUSY)
        if level not in (0, 1):
            raise OSError("Could not read panel BUSY")
        return level

    def _update(self, mode):
        self.responded = False
        self.updating = self._busy() == 0
        try:
            super()._update(mode)
        finally:
            self.updating = False

    def wait(self):
        if not self.updating:
            return super().wait()
        # Sample during the update, after the controller has had time to assert BUSY.
        time.sleep(0.05)
        asserted = self._busy()
        super().wait()
        self.responded = asserted == 1 and self._busy() == 0


class Display:
    def __init__(self, rotate):
        self.p = ObservedPanel()
        self.rotate = rotate
        self.shown = None
        self.partials = 0
        self.last_full = 0.0
        self.last_t = 0.0
        self.count = {"full": 0, "partial": 0, "errors": 0, "unconfirmed": 0}
        self.error = None
        self.state = "starting"
        self.last_attempt = None
        self.last_refresh = None

    def failed(self, error):
        self.count["errors"] += 1
        self.state = "error"
        self.error = f"{datetime.now():%H:%M:%S} {error}"
        self.shown = None  # Recover with a full frame.
        log("panel error:", error)

    def show(self, img, force_full=False):
        now = time.monotonic()
        if self.state == "not_detected" and now - self.last_t < 60:
            return None
        if self.shown is not None and not force_full:
            if now - self.last_t < MIN_GAP_S:
                return None
            if now - self.last_full >= FULL_MAX_S:
                force_full = True
            elif img.tobytes() == self.shown.tobytes():
                return None
            elif self.partials >= MAX_PARTIALS:
                force_full = True
        changed = 1.0 if self.shown is None else \
            sum(ImageChops.difference(img.convert("L"), self.shown.convert("L")).histogram()[1:]) / (W * H)
        full = force_full or self.shown is None or (changed >= BIG_CHANGE and now - self.last_full >= FULL_MIN_S)
        buf = panel.to_buf(img, self.rotate)
        kind = "full" if full else "partial"
        self.last_attempt = f"{kind} {datetime.now():%H:%M:%S}"
        try:
            if full:
                self.p.full(buf)
            else:
                self.p.partial(buf)
            # no deep sleep between refreshes: waking needs a hardware reset, and a partial after a reset
            # runs without changing the paper (tested 2026-12-21). Sleep only on stop.
        except (panel.BusyTimeout, OSError, panel.lgpio.error) as e:
            self.failed(e)
            return None
        self.last_t = now  # start-to-start, writes remain serialized
        self.error = None
        if not self.p.responded:
            self.count["unconfirmed"] += 1
            self.state = "not_detected"
            self.shown = None
            return None
        self.state = "active"
        self.shown = img
        self.last_refresh = f"{kind} {datetime.now():%H:%M:%S}"
        if full:
            self.partials, self.last_full = 0, now
        else:
            self.partials += 1
        self.count[kind] += 1
        return kind


def write_status(d, node_ok, down_since):
    try:
        STATUS.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATUS.with_suffix(".tmp")
        tmp.write_text(json.dumps({
            "installed": d.state == "active", "model": "Waveshare 3.97in e-Paper HAT+ (800x480)",
            "state": d.state, "response_verified": d.state == "active", "last_attempt": d.last_attempt,
            "updated": datetime.now().isoformat(timespec="seconds"), "last_refresh": d.last_refresh,
            "frame_shown": d.shown is not None, "rotate": d.rotate,
            "counts": d.count, "partials_since_full": d.partials, "node_ok": node_ok,
            "node_down_since": down_since, "last_error": d.error, "pid": os.getpid()}))
        tmp.replace(STATUS)
    except OSError:
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8080")
    ap.add_argument("--rotate", type=int, default=0, choices=(0, 180))
    ap.add_argument("--once", action="store_true", help="show one frame (full refresh) and exit")
    a = ap.parse_args()
    d = Display(a.rotate)
    stop = []
    signal.signal(signal.SIGTERM, lambda *_: stop.append(1))
    signal.signal(signal.SIGINT, lambda *_: stop.append(1))
    last_ok, last_frame, down_since = time.monotonic(), None, None
    down_shown = False   # Neon QA 2026-12-21: the node-down screen is retried until it really reached the paper
    log("started, rotate", a.rotate)
    try:
        while not stop:
            started = time.monotonic()
            try:
                frame = fetch(a.url)
            except (OSError, ValueError, http.client.HTTPException) as e:   # a node restart can cut a reply short
                frame = None
                if time.monotonic() - last_ok >= NODE_DOWN_S and not down_since:
                    down_since = datetime.now().strftime("%H:%M")
                    log("node not answering:", e)
            try:   # panel errors are kept apart from node errors: never "node not running" for an SPI fault
                if frame is not None:
                    last_ok, last_frame = time.monotonic(), frame
                    if down_since:
                        log("node back")
                        down_since, down_shown = None, False
                        d.show(frame, force_full=True)
                    else:
                        d.show(frame, force_full=a.once)
                elif down_since and not down_shown:
                    down_shown = bool(d.show(node_down(last_frame, down_since), force_full=True))
            except OSError as e:
                d.failed(e)
            write_status(d, down_since is None, down_since)
            if a.once:
                break
            deadline = time.monotonic() + 10 if d.state == "error" else started + POLL_S
            while not stop and time.monotonic() < deadline:
                time.sleep(0.1)
    finally:
        d.p.close(power_off=True)   # the image stays on the paper with the panel unpowered
        log("stopped")


if __name__ == "__main__":
    main()
