"""Polls each site's nodes: live status every few seconds, and copies history and events by id so any gap
(dashboard reboot, tunnel down) fills in on the next run.

A site can have several nodes (Pis) and each node several units (user, 2026-12-16). Units are read from each
node's /api/v1/units; data is stored per unit under the key "<site>/<unit id>" in the history tables.
A node too old to have /api/v1/units counts as one unit, id from its status (or "1")."""

import json
import threading
import time
import urllib.error
import urllib.request

import nodehttp

STATUS_S = 5
SYNC_S = 60
UNITS_S = 300


def fetch(url, timeout=8, raw=False):
    """Node requests: HTTPS with the node's pinned certificate (nodehttp.py, Audit P1-26)."""
    return nodehttp.fetch(url, timeout=timeout, raw=raw)


def data_key(site_id, unit_id):
    return f"{site_id}/{unit_id}"


class Unit:
    """One unit as the dashboard sees it."""

    def __init__(self, node, meta, first):
        self.node, self.id = node, meta["id"]
        self.meta = meta
        self.first = first                     # first unit on its node: also served at the node's plain paths
        self.status, self.status_t, self.error = None, None, None
        self.reachable = False
        self.last_sync = None

    @property
    def base(self):
        return f"{self.node.base}/units/{self.id}" if not self.node.legacy else self.node.base

    def info(self):
        unit = (self.status or {}).get("unit") or {}
        return {"id": self.id, "name": unit.get("name") or self.meta.get("name"), "model": self.meta.get("model"),
                "short_code": unit.get("short_code") or self.meta.get("short_code") or self.id,
                "pair": self.meta.get("pair"), "paired_with": self.meta.get("paired_with") or [],
                "node": self.node.url}


class Node:
    def __init__(self, url):
        self.url = url.rstrip("/")
        self.base = self.url + "/api/v1"
        self.units = []
        self.units_t = 0
        self.legacy = False
        self.error = None
        self.clash = None
        self.feed, self.bench, self.paired = "", False, False


class SitePoller(threading.Thread):
    def __init__(self, site, db, cfg, stop):
        super().__init__(daemon=True, name=f"poll-{site['id']}")
        self.site, self.db, self.cfg, self.stop = site, db, cfg, stop
        urls = site.get("node_urls", [site.get("node_url")])
        self.nodes = [Node(u) for u in (urls if isinstance(urls, list) else [urls]) if u]
        self.pairing_only = not self.nodes
        self.lock = threading.RLock()
        self.reserved = set()

    @property
    def clash(self):
        # Keep the site API's single warning until every affected Pi has a clean inventory.
        return "; ".join(n.clash for n in self.nodes if n.clash) or None

    # ---- compatibility view: the site's first unit (single-unit code paths)
    @property
    def units(self):
        return [u for n in self.nodes for u in n.units]

    def unit(self, uid=None):
        us = self.units
        if uid is None:
            return us[0] if us else None
        return next((u for u in us if u.id.upper() == str(uid).upper()), None)

    @property
    def status(self):
        u = self.unit()
        return u.status if u else None

    @property
    def status_t(self):
        u = self.unit()
        return u.status_t if u else None

    @property
    def reachable(self):
        """Every unit answering AND every Pi has listed its units: the same rule the alert engine uses for a
        complete site (Astra round 3 M-G)."""
        us = self.units
        return bool(us) and all(u.reachable for u in us) and all(n.units for n in self.nodes)

    @property
    def error(self):
        errs = [f"{n.url}: {n.error}" for n in self.nodes if n.error] + [f"{u.id}: {u.error}" for u in self.units if u.error]
        return "; ".join(errs) or None

    @property
    def last_sync(self):
        ts = [u.last_sync for u in self.units if u.last_sync]
        return min(ts) if ts else None

    # ---- polling
    def run(self):
        next_sync = 0
        while not self.stop.is_set():
            for n in self.nodes:
                self.poll_node(n)
            if time.time() >= next_sync:
                for u in self.units:
                    if u.node.paired or not u.reachable:
                        continue
                    try:
                        self.sync(u)
                        u.last_sync = time.time()
                    except Exception as e:
                        u.error = f"sync: {e}"
                next_sync = time.time() + SYNC_S
            self.stop.wait(STATUS_S)

    def poll_node(self, n):
        if n.paired:
            for u in n.units:
                if not u.status_t or time.time() - u.status_t > 30:
                    u.reachable, u.error = False, "Waiting for readings"
            return
        if not n.units or time.time() - n.units_t > UNITS_S:
            try:
                self.load_units(n)
            except Exception as e:
                n.error = str(e)
                for u in n.units:
                    u.reachable, u.error = False, str(e)
                return
        n.error = None
        for u in n.units:
            try:
                u.status = fetch(u.base + "/status")
                u.status_t = time.time()
                u.reachable, u.error = True, None
            except Exception as e:
                u.reachable, u.error = False, str(e)

    def load_units(self, n):
        try:
            metas = fetch(n.base + "/units")
            n.legacy = False
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            metas = None
        if not (isinstance(metas, list) and metas and all(isinstance(m, dict) and m.get("id") for m in metas)):
            st = fetch(n.base + "/status")  # node from before multi-unit: one unit at the plain paths
            u = st.get("unit") or {}
            metas = [{"id": u.get("id") or "1", "name": u.get("name"), "model": u.get("model")}]
            n.legacy = True
        with self.lock:
            self.register(n, metas)
        if n is self.nodes[0] and n.units:
            self.db.adopt_site_data(self.site["id"], data_key(self.site["id"], n.units[0].id))

    def register(self, n, metas):
        taken = self.reserved | {u.id.upper() for m in self.nodes if m is not n for u in m.units}
        clash = [m["id"] for m in metas if m["id"].upper() in taken]
        if clash:
            n.clash = f"{n.url} reports unit {', '.join(clash)}, already used by another node of this site: ignored"
            raise RuntimeError(n.clash)
        old = {u.id: u for u in n.units}
        units = []
        for i, m in enumerate(metas):
            u = old.get(m["id"]) or Unit(n, m, i == 0)
            u.meta, u.first = m, i == 0
            units.append(u)
        n.units, n.units_t = units, time.time()
        n.clash = None

    def key(self, u):
        return data_key(self.site["id"], u.id)

    def sync(self, u):
        key = self.key(u)
        st = self.db.sync_state(key)
        # Only a restored local dashboard has a base. Never send translated
        # IDs back to the new node, even if a page is retried after a crash.
        base = self.db.q("SELECT v FROM meta WHERE k=?", ("history_base:" + key,), one=True)
        offsets = json.loads(base[0]) if base else {}
        for kind, k, adder in (("history", "minutes_id", self.db.add_minutes), ("events", "events_id", self.db.add_events)):
            since = st[k]
            for _ in range(50):  # up to 50 pages per run
                rows = fetch(f"{u.base}/{kind}?since_id={since}&limit=2000", timeout=30)
                if not rows:
                    break
                since = max(r["id"] for r in rows)
                if offsets.get(k):
                    rows = [dict(r, id=r["id"] + offsets[k]) for r in rows]
                adder(key, rows)
                self.db.set_sync(key, **{k: since})
                if len(rows) < 2000:
                    break
        self.db.rollup(key, self.cfg["detail_days"], self.cfg["summary_days"])

    def epaper(self, u=None, png=False):
        u = u or self.unit()
        if u and u.node.paired is True:
            raise ValueError("Display unavailable on read-only connections")
        base = u.base if u else self.nodes[0].base
        return fetch(base + "/epaper.png", raw=True) if png else fetch(base + "/epaper")
