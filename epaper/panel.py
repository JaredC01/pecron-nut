"""Waveshare 3.97" e-Paper HAT+ (800x480, black/white) on a Raspberry Pi.

Command sequences follow Waveshare's own driver epd3in97.py (MIT license, Waveshare team, V1.0 2024-08-07,
repo waveshareteam/e-Paper, E-paper_Separate_Program/3in97_e-Paper). Written here against spidev + lgpio
so it runs on the Pi's system Python without Waveshare's support files.

Pins (BCM): RST 17, DC 25, BUSY 24 (1 = busy), PWR 18 (panel power, high = on); SPI0 CE0, mode 0, 4 MHz.
Buffer: 1 bit per pixel, 100 bytes per row, top-left first, MSB = leftmost pixel, 1 = white.
"""
import time

import lgpio
import spidev

W, H = 800, 480
RST, DC, BUSY, PWR = 17, 25, 24, 18
ROW = W // 8


class BusyTimeout(RuntimeError):
    pass


class Panel:
    def __init__(self, busy_timeout=40.0):
        self.busy_timeout = busy_timeout
        self.h = lgpio.gpiochip_open(0)
        for p in (RST, DC, PWR):
            lgpio.gpio_claim_output(self.h, p, 0)
        lgpio.gpio_claim_input(self.h, BUSY)
        self.spi = spidev.SpiDev()
        self.spi.open(0, 0)
        self.spi.max_speed_hz = 4_000_000
        self.spi.mode = 0
        self.awake = False

    # ---- low level
    def _w(self, pin, v):
        lgpio.gpio_write(self.h, pin, v)

    def cmd(self, c, *data):
        self._w(DC, 0)
        self.spi.writebytes([c])
        if data:
            self._w(DC, 1)
            self.spi.writebytes(list(data))

    def data(self, buf):
        self._w(DC, 1)
        self.spi.writebytes2(buf)

    def wait(self):
        time.sleep(0.1)
        end = time.monotonic() + self.busy_timeout
        while lgpio.gpio_read(self.h, BUSY) == 1:
            if time.monotonic() > end:
                raise BusyTimeout("panel stayed busy")
            time.sleep(0.005)

    def reset(self):
        self._w(RST, 1); time.sleep(0.2)
        self._w(RST, 0); time.sleep(0.002)
        self._w(RST, 1); time.sleep(0.2)

    def _window(self, x0, y0, x1, y1):
        self.cmd(0x44, x0 % 256, x0 // 256, (x1 - 1) % 256, (x1 - 1) // 256)
        self.cmd(0x45, y0 % 256, y0 // 256, (y1 - 1) % 256, (y1 - 1) // 256)
        self.cmd(0x4E, x0 % 256, x0 // 256)
        self.cmd(0x4F, y0 % 256, y0 // 256)

    # ---- Waveshare init() (full refresh)
    def init(self):
        self._w(PWR, 1)
        time.sleep(0.05)
        self.reset()
        self.wait()
        self.cmd(0x12)                                   # software reset
        self.wait()
        self.cmd(0x18, 0x80)                             # internal temperature sensor
        self.cmd(0x0C, 0xAE, 0xC7, 0xC3, 0xC0, 0x80)     # booster soft start
        self.cmd(0x01, (H - 1) % 256, (H - 1) // 256, 0x02)   # driver output control
        self.cmd(0x3C, 0x01)                             # border
        self.cmd(0x11, 0x01)                             # data entry mode
        self.cmd(0x44, 0x00, 0x00, (W - 1) % 256, (W - 1) // 256)
        self.cmd(0x45, (H - 1) % 256, (H - 1) // 256, 0x00, 0x00)
        self.cmd(0x4E, 0x00, 0x00)
        self.cmd(0x4F, 0x00, 0x00)
        self.wait()
        self.awake = True

    def _update(self, mode):
        self.cmd(0x22, mode)
        self.cmd(0x20)
        self.wait()

    # ---- frames
    def full(self, buf):
        """Full refresh (about 3.5 s, flashes). Writes both RAMs, so it is also the base for partials."""
        self.init()
        self.cmd(0x24); self.data(buf)
        self.cmd(0x26); self.data(buf)
        self._update(0xF7)

    def partial(self, buf):
        """Partial refresh of the whole screen (well under a second, no flash). Needs a full() first.

        No hardware reset here (Waveshare's display_Partial does one): on this panel a reset before a partial
        loses init()'s settings and the update runs without changing the paper (tested 2026-12-21: with
        the reset nothing changed; without it the paper updated). Address counters go back to init()'s start,
        and after the update the new frame also goes into 0x26, so the next partial compares against what
        is really on the paper."""
        if not self.awake:
            self.full(buf)
            return
        self.cmd(0x3C, 0x80)
        self.cmd(0x4E, 0x00, 0x00)
        self.cmd(0x4F, 0x00, 0x00)
        self.cmd(0x24); self.data(buf)
        self._update(0xFF)
        self.cmd(0x4E, 0x00, 0x00)
        self.cmd(0x4F, 0x00, 0x00)
        self.cmd(0x26); self.data(buf)

    def clear(self):
        white = bytes([0xFF]) * (ROW * H)
        self.full(white)

    def sleep(self):
        """Deep sleep (RAM kept; the next partial or full wakes it with a reset)."""
        self.cmd(0x10, 0x01)
        self.awake = False

    def close(self, power_off=True):
        try:
            if self.awake:
                self.sleep()
                time.sleep(2)
            if power_off:
                self._w(PWR, 0)
            self._w(RST, 0)
            self._w(DC, 0)
        finally:
            self.spi.close()
            lgpio.gpiochip_close(self.h)


def to_buf(img, rotate=0):
    """PIL image (800x480, any mode) -> panel bytes (1 = white)."""
    if rotate:
        img = img.rotate(rotate, expand=True)
    if img.size != (W, H):
        raise ValueError(f"frame must be {W}x{H}, got {img.size}")
    return img.convert("1").tobytes("raw")
