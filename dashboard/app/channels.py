"""Per-dashboard notification settings. Only return explicitly selected public fields to a browser."""
from datetime import date
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import ssl
import tempfile
from urllib.parse import urlsplit


class Invalid(ValueError):
    """Fixed, safe message for the administrator."""


def require(condition, message):
    if not condition:
        raise Invalid(message)


def read(path):
    if path is None:
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def write(path, value):
    # One private file per channel. A reader sees the old or the complete new settings.
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".channel-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(value, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def field(body, name, limit=512):
    v = body.get(name, "")
    require(isinstance(v, str) and len(v) <= limit and v.isprintable(), "Check the notification fields.")
    return v if name == "secret" else v.strip()


def address(value):
    return isinstance(value, str) and len(value) <= 254 and bool(
        re.fullmatch(r"[a-zA-Z0-9!#$%&'*+/=?^_~{|}.-]+@[a-zA-Z0-9.-]+\.[a-zA-Z0-9-]+", value))


def host_ok(host):
    if not host or len(host) > 253 or "%" in host or host.lower().split(".")[-1] == "localhost":
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        # Resolvers can interpret abbreviated, octal and hex numbers as IPv4.
        if all(re.fullmatch(r"(?:[0-9]+|0x[0-9a-f]+)", part, re.I) for part in host.split(".")):
            return False
        return all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", part)
                   for part in host.split("."))
    if ip.version == 4 and str(ip) != host:
        return False
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return not (ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified)


def dashboard_origin(url):
    """A link included in messages. Never resolve it or contact it from the server."""
    error = "Enter an HTTPS dashboard address with no login, path, query or fragment."
    require(isinstance(url, str) and len(url) <= 512, error)
    match = re.fullmatch(r"https://(\[[a-f0-9:.]+\]|[a-z0-9.-]+)(?::([0-9]{1,5}))?/?",
                         url, re.ASCII | re.IGNORECASE)
    require(match, error)
    host, port = match.groups()
    host = host.lower()
    if host.startswith("["):
        require(":" in host and host_ok(host[1:-1]), error)
    else:
        require(host_ok(host), error)
    if port:
        require(1 <= int(port) <= 65535, "Use a dashboard port between 1 and 65535.")
    return "https://" + host + (f":{int(port)}" if port and int(port) != 443 else "")


def checked_connection(address, timeout, source_address=None):
    """Allow LAN relays. Check numeric destinations before connect and before TLS or SMTP."""
    host, port = address
    require(host_ok(host), "Unsupported notification destination.")
    for _, _, _, _, addr in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
        if not host_ok(addr[0]):
            continue
        try:
            # Connect by the checked IP. The caller still verifies TLS against the original name.
            sock = socket.create_connection((addr[0], port), timeout, source_address)
        except OSError:
            continue
        try:
            require(host_ok(sock.getpeername()[0]), "Unsupported notification destination.")
            return sock
        except Exception:
            sock.close()
            raise
    raise OSError("No reachable notification destination.")


def webhook_url(url):
    try:
        parts = urlsplit(url)
        if (parts.scheme == "https" and host_ok(parts.hostname) and parts.username is None
                and not parts.fragment and parts.port != 0 and url.isascii()
                and not re.search(r"[\s\\#]", url) and parts.path.startswith("/")):
            return parts
    except ValueError:
        pass
    raise Invalid("Enter an HTTPS webhook URL with a path and no embedded login or fragment.")


def post_webhook(url, payload):
    # Direct TLS connection. Never forward the URL or the message through redirects.
    parts = webhook_url(url)
    conn = http.client.HTTPSConnection(parts.hostname, parts.port, timeout=6, context=ssl.create_default_context())
    conn._create_connection = checked_connection
    conn.auto_open = False
    try:
        conn.connect()
        require(host_ok(conn.sock.getpeername()[0]), "Unsupported webhook destination.")
        resource = parts.path + ("?" + parts.query if parts.query else "")
        conn.request("POST", resource, json.dumps(payload).encode(), {"Content-Type": "application/json"})
        with conn.getresponse() as res:
            return 200 <= res.status < 300
    finally:
        conn.close()


def email_settings(b, old):
    provider = field(b, "provider")
    if provider == "off":
        return dict(old, enabled=False)
    sender = field(b, "sender")
    require(address(sender), "Enter a valid sender address.")
    cfg = dict(provider=provider, sender=sender)
    if provider == "graph":
        for k in ("tenant_id", "client_id"):
            value = field(b, k)
            require(re.fullmatch(r"(?i)[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", value),
                    "Use the directory and application IDs from Entra, both in GUID format.")
            cfg[k] = value
        expires = field(b, "secret_expires")
        if expires:
            try:
                require(date.fromisoformat(expires).isoformat() == expires, "Use YYYY-MM-DD.")
            except ValueError:
                raise Invalid("Use YYYY-MM-DD for the client secret expiry.") from None
            cfg["secret_expires"] = expires
        identity = ("tenant_id", "client_id")
    elif provider == "smtp":
        host, tls, port = field(b, "host").lower(), field(b, "tls"), b.get("port")
        require(host_ok(host) and tls in ("starttls", "implicit"),
                "Enter the SMTP server and choose a TLS mode.")
        require(re.fullmatch(r"[0-9]{1,5}", str(port)) and 1 <= int(port) <= 65535, "Enter a valid SMTP port.")
        cfg.update(host=host, port=int(port), tls=tls, username=field(b, "username"))
        identity = ("host", "port", "tls", "username")
    else:
        raise Invalid("Choose Microsoft Graph, SMTP or dashboard-only email delivery.")
    secret = field(b, "secret", 4096)
    if provider == "graph" or cfg["username"]:
        def unchanged(k):
            if k in ("tenant_id", "client_id", "host"):
                return str(old.get(k, "")).lower() == cfg[k].lower()
            return old.get(k) == cfg[k]

        if not secret and old.get("provider", "graph") == provider and all(unchanged(k) for k in identity):
            secret = old.get("secret")
        require(secret, "Enter the secret for this account. A changed connection requires a new secret.")
        cfg["secret"] = secret
    else:
        require(not secret, "Enter an SMTP username when using a password.")
    return cfg


def updated(channel, b, old):
    if channel == "email":
        return email_settings(b, old)
    enabled = b.get("enabled")
    require(type(enabled) is bool, "Choose whether this channel is enabled.")
    if not enabled:
        return dict(old, enabled=False)
    if channel == "pushover":
        token, group = field(b, "token"), field(b, "group")
        if not token and not group:
            token, group = old.get("token", ""), old.get("group", "")
        require(all(re.fullmatch("[A-Za-z0-9]{30}", k) for k in (token, group)),
                "Enter both the 30-character application token and delivery group key.")
        return dict(token=token, group=group)
    url = field(b, "url", 4096) or old.get("url", "")
    webhook_url(url)
    return {"url": url}


def hook(data):
    cfg = read(Path(data) / "webhook.json") if data else {}
    return cfg.get("url") if cfg.get("enabled", True) else None


def public_view(channel, cfg, active, engine):
    # Explicit allowlist. A webhook path or query may itself be a credential.
    last = engine.last_ok.get(channel)
    failure = next((e for e in reversed(engine.errors) if e["channel"] == channel and e["t"] >= (last or 0)), None)
    result = {"enabled": bool(active), "configured": bool(active or cfg.get("sender") or cfg.get("token") or cfg.get("url")),
              "last_ok": last, "error": failure["text"] if failure and active else None}
    if channel == "email":
        result.update(provider=cfg.get("provider", "graph") if active else "off", has_secret=bool(cfg.get("secret")))
        for k in ("sender", "tenant_id", "client_id", "secret_expires", "host", "port", "tls", "username"):
            if k in cfg:
                result[k] = cfg[k]
    return result
