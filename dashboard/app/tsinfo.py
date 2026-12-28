"""Who is behind a tailnet address: the device, its owner, and how it reached us (a direct public
address or a Tailscale relay). Asks the Tailscale running in this container (`tailscale status --json`,
added by Unraid's "Use Tailscale"); without it, every lookup is simply None. Standard library only."""

import ipaddress
import json
import shutil
import subprocess
import threading
import time

TAILNET_V4 = ipaddress.ip_network("100.64.0.0/10")
TAILNET_V6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")
_cache = {"t": 0.0, "data": None}
_lock = threading.Lock()


def is_tailnet(ip):
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return a in (TAILNET_V4 if a.version == 4 else TAILNET_V6)


def _status(fresh=False):
    with _lock:
        if not fresh and time.time() - _cache["t"] < 5:
            return _cache["data"]
        data = None
        exe = shutil.which("tailscale")
        if exe:
            try:
                out = subprocess.run([exe, "status", "--json"], capture_output=True, text=True, timeout=4)
                if out.returncode == 0:
                    data = json.loads(out.stdout)
            except (OSError, subprocess.SubprocessError, ValueError):
                data = None
        _cache.update(t=time.time(), data=data)
        return data


def self_url():
    """https://<this device's tailnet name>, from the container's own Tailscale; '' without one."""
    st = _status() or {}
    name = ((st.get("Self") or {}).get("DNSName") or "").rstrip(".")
    return f"https://{name}" if name else ""


def describe(status, ip):
    """'device · owner · direct from 203.0.113.5' (or 'relayed (ord)'), or None if unknown."""
    if not status or not is_tailnet(ip):
        return None
    users = status.get("User") or {}
    for p in (status.get("Peer") or {}).values():
        if ip not in (p.get("TailscaleIPs") or []):
            continue
        name = p.get("HostName") or (p.get("DNSName") or "").split(".")[0] or "unknown device"
        if p.get("Tags"):
            owner = "tagged"
        else:
            owner = (users.get(str(p.get("UserID"))) or {}).get("LoginName") or ""
        cur = p.get("CurAddr") or ""
        if cur:
            path = "direct from " + cur.rsplit(":", 1)[0].strip("[]")
        elif p.get("Relay"):
            path = f"relayed ({p['Relay']})"
        else:
            path = ""
        return " · ".join(x for x in (name, owner, path) if x)
    return None


def lookup(ip):
    """Describe a tailnet address now. Refreshes once if the cached status has no path for it yet."""
    if not is_tailnet(ip):
        return None
    r = describe(_status(), ip)
    if r is None or ("direct from" not in r and "relayed" not in r):
        r = describe(_status(fresh=True), ip) or r
    return r
