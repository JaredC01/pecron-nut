"""Our own charge estimate per pack, independent of Pecron's reported SoC.

LFP voltage is flat through most of the charge (about 3.30-3.34 V per cell from roughly
40 % to 99 %), so voltage alone can't say how full a pack is. Instead:

1. Count the current. RS485 gives each pack's current about every 2 s in 0.01 A steps;
   adding current x time gives the amp-hours taken out (or put back) since full.
2. Anchor at full. When a pack has sat at the top of a charge (average cell at or above
   `full_cell_v`) with the current near zero for `hold_s`, it is full: the count resets to 0.
3. (After the rundown test) correct near empty from the measured discharge curve, where
   voltage drops steeply and becomes reliable again. Not built yet.

Capacity per pack comes from the config (rated 75 Ah = 3840 Wh / 51.2 V until the
rundown test measures the real figure). The count is saved every minute, so a node
restart loses at most a minute. If there's no saved count, it is rebuilt by replaying
the node's raw RS485 log.
"""

import glob
import json
import powerstate
import os
import time
from datetime import datetime

MAX_DT = 30          # seconds: a longer gap between replies doesn't count as current flowing
FRESH_S = 60         # a pack not heard from for this long has no usable estimate (Audit 2026-12-21)


class ChargeCounter:
    def __init__(self, cfg, data_dir):
        c = cfg.get("charge") or {}
        self.cap = c.get("capacity_ah", 75.0)        # number, or {pack name: Ah}
        self.full_cell_v = float(c.get("full_cell_v", 3.50))
        self.rest_a = float(c.get("rest_a", 0.5))
        self.hold_s = float(c.get("hold_s", 60))
        self.path = os.path.join(data_dir, "charge.json")
        self.generation = (cfg.get("rs485") or {}).get("generation")
        self.raw_dir = os.path.join(data_dir, "raw")
        self.packs = {}          # name -> {ah, last_t, last_a, full_t, top_since}
        self.seen_m = {}         # name -> monotonic time of the last reply (not saved: only this run counts)
        self.expected = [str(x) for x in (c.get("packs") or [])]   # optional: the packs this unit must have

    def cap_ah(self, name):
        return float(self.cap.get(name, self.cap.get("default", 75.0))) if isinstance(self.cap, dict) else float(self.cap)

    # ---- counting
    def feed(self, name, t, cur_a, cells, mono=None):
        p = self.packs.setdefault(name, {"ah": None, "last_t": None, "last_a": None, "full_t": None, "top_since": None})
        if mono is not None:
            self.seen_m[name] = mono
        if p["last_t"] is not None:
            dt = t - p["last_t"]
            if not 0 < dt <= MAX_DT:
                p["top_since"] = None   # a gap breaks the "sat at full" hold too
            elif p["ah"] is not None:
                p["ah"] = max(0.0, p["ah"] + p["last_a"] * dt / 3600)   # + = discharge
        p["last_t"], p["last_a"] = t, cur_a
        avg = sum(cells) / len(cells) / 1000 if cells else 0
        if avg >= self.full_cell_v and abs(cur_a) < self.rest_a:
            if p["top_since"] is None:
                p["top_since"] = t
            elif t - p["top_since"] >= self.hold_s:
                p["ah"], p["full_t"] = 0.0, t
        else:
            p["top_since"] = None

    def pct(self, name):
        p = self.packs.get(name)
        if not p or p["ah"] is None:
            return None
        return max(0.0, 100 * (1 - p["ah"] / self.cap_ah(name)))

    def known(self):
        """Every pack this unit has: the configured list, else every pack ever counted (saved in charge.json).
        So after a restart a pack that hasn't answered yet still counts as missing, not as absent."""
        return list(dict.fromkeys(self.expected + list(self.packs)))

    def status(self, names, mono=None):
        """names: the packs to include. With mono, a pack not heard from within FRESH_S has no estimate, and the
        total needs every pack (a missing pack must never make the unit look emptier or fuller than it is)."""
        out = {}
        for n in names:
            p = self.packs.get(n)
            pc = self.pct(n)
            if mono is not None and mono - self.seen_m.get(n, -1e18) > FRESH_S:
                pc = None
            out[n] = {"pct": round(pc, 1) if pc is not None else None,
                      "ah_used": round(p["ah"], 2) if p and p["ah"] is not None else None,
                      "cap_ah": self.cap_ah(n),
                      "full_at": datetime.fromtimestamp(p["full_t"]).isoformat(timespec="seconds") if p and p["full_t"] else None}
        have = [n for n in names if out[n]["pct"] is not None]
        tot = sum(out[n]["cap_ah"] for n in have)
        total = round(sum(out[n]["pct"] * out[n]["cap_ah"] for n in have) / tot, 1) if have and len(have) == len(names) else None
        return {"packs": out, "total_pct": total, "method": "counted from RS485 current since the last full charge",
                "full_cell_v": self.full_cell_v, "waiting": [n for n in names if out[n]["pct"] is None]}

    # ---- persistence
    def save(self):
        data = {"saved": time.time(), "packs": self.packs}
        if self.generation:
            data["generation"] = self.generation
        powerstate.store(self.path, data)

    @staticmethod
    def _invalid(d):
        if not isinstance(d, dict) or not powerstate.timestamp(d.get("saved")) or not isinstance(d.get("packs"), dict):
            return "saved/packs"
        for name, p in d["packs"].items():
            if not name or not isinstance(p, dict) or set(p) != {"ah", "full_t", "last_t", "last_a", "top_since"}:
                return "pack fields"
            if any(p[k] is not None and not powerstate.timestamp(p[k]) for k in ("full_t", "last_t", "top_since")):
                return "pack timestamp"
            if (p["ah"] is None) != (p["full_t"] is None) or (p["ah"] is not None and
                    not (powerstate.number(p["ah"]) and 0 <= p["ah"] < 10000)):
                return "pack charge anchor"
            if (p["last_t"] is None) != (p["last_a"] is None) or (p["last_a"] is not None and
                    not powerstate.number(p["last_a"])) or (p["top_since"] and not p["last_t"]):
                return "pack sample"

    def load(self):
        d = powerstate.load(self.path, self._invalid, lambda detail: None)
        self.packs = {}
        self.seen_m.clear()
        if d is None or d.get("generation") != self.generation:
            return False
        for name, p in d["packs"].items():
            self.packs[name] = dict(p, last_t=None, last_a=None, top_since=None)
        return True

    def replay(self, days=3, max_days=31, tick=None):
        """Rebuild the count from the raw RS485 log (oldest first). Starts with the last `days` files and, while a
        pack still has no full charge to count from, goes further back (doubling) up to max_days or the oldest
        file (Audit P1-23). tick() (systemd watchdog) is called now and then: a long replay mustn't get the node
        killed."""
        files = sorted(glob.glob(os.path.join(self.raw_dir, "*.jsonl")))
        n, span = 0, max(1, days)
        while True:
            self.packs, n = {}, 0
            for fn in files[-span:]:
                with open(fn) as f:
                    for line in f:
                        if '"rs485"' not in line[:20]:
                            continue
                        try:
                            r = json.loads(line)
                            self.feed(r["name"], r["t"], r["cur_a"], r["cells"])
                            n += 1
                        except (ValueError, KeyError, TypeError):
                            continue
                        if tick and n % 20000 == 0:
                            tick()
            # a configured pack not seen at all in these files counts too (Astra round 3 L-A)
            unknown = [k for k, p in self.packs.items() if p["ah"] is None] + [k for k in self.expected if k not in self.packs]
            if not unknown or span >= min(max_days, len(files)):
                break
            span = min(span * 2, max_days, len(files))
        for p in self.packs.values():
            p["last_t"] = p["last_a"] = None
            p["top_since"] = None
        return n
