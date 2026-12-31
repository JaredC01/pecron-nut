"""Opt-in local status. No proxy trust, user data, identifiers or history."""
import ipaddress
import time

_PRIVATE = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


def validate(value):
    if value == "":
        return ""
    if isinstance(value, str) and "/" in value:
        net = ipaddress.IPv4Network(value, strict=True)
        if any(net.subnet_of(block) for block in _PRIVATE):
            return str(net)
    raise ValueError("Use a private IPv4 network and prefix.")


def network(db):
    row = db.q("SELECT v FROM meta WHERE k='guest_network'", one=True)
    return row[0] if row else ""


def allowed(db, peer, headers):
    if any(k.lower() in ("forwarded", "x-forwarded-for", "x-real-ip") for k in headers):
        return False
    try:
        net = validate(network(db))
        return bool(net and ipaddress.IPv4Address(peer) in ipaddress.IPv4Network(net))
    except (ValueError, TypeError):
        return False


def summary(units):
    def status(u):
        s = u.status if u.reachable and u.status_t and 0 <= time.time() - u.status_t < 20 else {}
        if not (s or {}).get("links", {}).get("ble", {}).get("ok"):
            s = {}

        def field(group, name, types):
            value = (s.get(group) or {}).get(name)
            return value if type(value) in types else None

        return dict(grid=field("grid", "present", (bool,)), ac=field("switches", "ac", (bool,)),
                    dc=field("switches", "dc", (bool,)), load_w=field("power", "load_w", (int, float)),
                    charge_pct=field("battery", "soc_ble", (int, float)))
    return {"units": [status(u) for u in units]}
