"""Pushover: alerts to one delivery group (members are added at pushover.net by their User Key).
HTTPS only, standard library only.

Settings live in /data/pushover.json (owner-only file), written from Admin or the management CLI:
  token  the application's API token ("UPS Alerts")
  group  the delivery group key
Neither is ever logged or shown in full.
"""

import channels
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API = os.environ.get("PNUT_PUSHOVER_API", "https://api.pushover.net")  # overridable for tests only
FIELDS = ("token", "group")
quota = {"remaining": None, "limit": None, "reset": None}  # from the last response's X-Limit-App-* headers
_names = {"t": 0.0, "map": {}}  # group member key -> memo (name), refreshed at most every 10 minutes


class PushError(Exception):
    pass


class Rejected(PushError):
    """The provider explicitly refused the request, as opposed to a lost reply."""


def path(data_dir):
    return Path(data_dir) / "pushover.json"


def load(data_dir):
    cfg = channels.read(path(data_dir))
    return cfg if cfg.get("enabled", True) and all(cfg.get(k) for k in FIELDS) else None


def save(data_dir, cfg):
    channels.write(path(data_dir), cfg)


def reset_delivery_group():
    quota.update(remaining=None, limit=None, reset=None)
    _names.update(t=0.0, map={})


def short(key):
    return f"{key[:3]}…{key[-2:]}" if key and len(key) > 6 else "set"


def summary(cfg):
    return {"token": "set" if cfg.get("token") else "missing", "group": short(cfg.get("group"))}


def _call(method, url, fields=None, timeout=20):
    data = urllib.parse.urlencode(fields).encode() if fields is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            code, raw, hdr = r.status, r.read(), r.headers
    except urllib.error.HTTPError as e:
        code, raw, hdr = e.code, e.read(), e.headers
    except (urllib.error.URLError, OSError) as e:
        raise PushError("Cannot reach Pushover.") from None
    if hdr and hdr.get("X-Limit-App-Remaining"):
        quota.update(remaining=int(hdr["X-Limit-App-Remaining"]), limit=int(hdr.get("X-Limit-App-Limit") or 0),
                     reset=int(hdr.get("X-Limit-App-Reset") or 0))
    try:
        j = json.loads(raw or b"{}")
    except ValueError:
        j = {}
    if 400 <= code < 500 or (code == 200 and j.get("status") == 0):
        raise Rejected(f"Pushover refused the request (HTTP {code}).")
    if code != 200 or j.get("status") != 1:
        raise PushError(f"Pushover refused the request (HTTP {code}).")
    return j


def send(cfg, title, message, priority=0, url=None, url_title=None, retry_s=1800, expire_s=10800, tag=None):
    """Send to the delivery group. Emergency (priority 2) repeats every retry_s until acknowledged or expire_s
    runs out, and returns the receipt id; other priorities return None."""
    if not cfg:
        raise PushError("Pushover is not set up (run manage.py pushover-setup)")
    f = {"token": cfg["token"], "user": cfg["group"], "title": title[:250], "message": message[:1024],
         "priority": priority, "timestamp": int(time.time())}
    if url:
        f["url"], f["url_title"] = url[:512], (url_title or "")[:100]
    if priority == 2:
        f["retry"], f["expire"] = max(30, int(retry_s)), min(10800, int(expire_s))
        if tag:
            f["tags"] = tag
    j = _call("POST", f"{API}/1/messages.json", f)
    if priority == 2 and not (isinstance(j.get("receipt"), str) and j["receipt"].strip()):
        raise PushError("Missing emergency receipt.")
    return j.get("receipt")


def limits(cfg):
    """Refresh `quota` from Pushover's limits lookup (sends nothing, costs nothing)."""
    j = _call("GET", f"{API}/1/apps/limits.json?" + urllib.parse.urlencode({"token": cfg["token"]}))
    if isinstance(j.get("remaining"), int):
        quota.update(remaining=j["remaining"], limit=int(j.get("limit") or 0), reset=int(j.get("reset") or 0))
    return dict(quota)


def receipt(cfg, rid):
    """Status of an emergency message: acknowledged, acknowledged_at, acknowledged_by, ..._device, expired."""
    return _call("GET", f"{API}/1/receipts/{urllib.parse.quote(rid)}.json?" + urllib.parse.urlencode({"token": cfg["token"]}))


def cancel(cfg, rid):
    """Stop an emergency message's repeats (someone acknowledged it on the dashboard)."""
    return _call("POST", f"{API}/1/receipts/{urllib.parse.quote(rid)}/cancel.json", {"token": cfg["token"]})


def cancel_tag(cfg, tag):
    """Cancel only the emergency whose response may have been lost."""
    return _call("POST", f"{API}/1/receipts/cancel_by_tag/{urllib.parse.quote(tag, safe='')}.json",
                 {"token": cfg["token"]})


def validate(cfg):
    """Check the token and group key; returns the group's member count (or None if not shown)."""
    _call("POST", f"{API}/1/users/validate.json", {"token": cfg["token"], "user": cfg["group"]})
    try:
        return len(group_members(cfg))
    except PushError:
        return None


def group_members(cfg):
    j = _call("GET", f"{API}/1/groups/{urllib.parse.quote(cfg['group'])}.json?" + urllib.parse.urlencode({"token": cfg["token"]}))
    return j.get("users") or []


def member_name(cfg, user_key, device=None):
    """Who acknowledged: the member's memo in the delivery group (their name), else their device."""
    if time.time() - _names["t"] > 600 or user_key not in _names["map"]:
        try:
            _names["map"] = {m.get("user"): (m.get("memo") or "").strip() for m in group_members(cfg)}
            _names["t"] = time.time()
        except PushError:
            pass
    name = _names["map"].get(user_key) or ""
    if name and device:
        return f"{name} ({device})"
    return name or (f"a group member's {device}" if device else "a group member")
