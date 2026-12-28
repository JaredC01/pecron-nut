"""Microsoft Graph (existing mail.json format) or SMTP with verified TLS."""
from email.message import EmailMessage
import smtplib
import ssl
import channels
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

LOGIN = os.environ.get("PNUT_GRAPH_LOGIN", "https://login.microsoftonline.com")  # overridable for tests only
GRAPH = os.environ.get("PNUT_GRAPH_API", "https://graph.microsoft.com")
FIELDS = ("tenant_id", "client_id", "sender", "secret")
OPTIONAL = ("secret_expires",)  # YYYY-MM-DD from Entra, for the 30-day warning
_tok = {"key": None, "value": None, "exp": 0.0}
_lock = threading.Lock()


class MailError(Exception):
    pass


def path(data_dir):
    return Path(data_dir) / "mail.json"


def load(data_dir):
    cfg = channels.read(path(data_dir))
    if not cfg.get("enabled", True):
        return None
    if cfg.get("provider") == "smtp":
        required = ("sender", "host", "port", "tls")
        if cfg.get("tls") not in ("starttls", "implicit") or cfg.get("username") and not cfg.get("secret"):
            return None
    elif cfg.get("provider", "graph") == "graph":
        required = FIELDS
    else:
        return None
    return cfg if all(cfg.get(k) for k in required) else None


def save(data_dir, cfg):
    channels.write(path(data_dir), cfg)


def clear_token():
    with _lock:
        _tok.update(key=None, value=None, exp=0.0)


def summary(cfg):
    """Settings for display: everything except the secret."""
    if cfg.get("provider") == "smtp":
        return {k: cfg.get(k) for k in ("provider", "sender", "host", "port", "tls", "username")}
    return {k: cfg.get(k) for k in FIELDS + OPTIONAL if k != "secret"} | {"secret": "set" if cfg.get("secret") else "missing"}


def _post(url, data, headers, timeout=20):
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except (urllib.error.URLError, OSError) as e:
        raise MailError(f"can't reach Microsoft: {e}") from None


def _error_text(raw):
    try:
        j = json.loads(raw)
    except ValueError:
        return raw[:200].decode("utf-8", "replace")
    if "error_description" in j:  # sign-in errors (AADSTS...): first line is the useful part
        return j["error_description"].split("\r\n")[0].split("\n")[0]
    e = j.get("error")
    return f"{e.get('code')}: {e.get('message')}" if isinstance(e, dict) else str(e)


def _token(cfg):
    key = (cfg["tenant_id"], cfg["client_id"], cfg["secret"])
    with _lock:
        if _tok["key"] == key and time.time() < _tok["exp"] - 120:
            return _tok["value"]
        body = urllib.parse.urlencode({"grant_type": "client_credentials", "client_id": cfg["client_id"],
                                       "client_secret": cfg["secret"],
                                       "scope": "https://graph.microsoft.com/.default"}).encode()
        code, raw = _post(f"{LOGIN}/{urllib.parse.quote(cfg['tenant_id'])}/oauth2/v2.0/token", body,
                          {"Content-Type": "application/x-www-form-urlencoded"})
        if code != 200:
            raise MailError(f"Microsoft sign-in failed ({code}): {_error_text(raw)}")
        j = json.loads(raw)
        _tok.update(key=key, value=j["access_token"], exp=time.time() + int(j.get("expires_in", 3599)))
        return _tok["value"]


class _SMTP(smtplib.SMTP):
    def _get_socket(self, host, port, timeout):
        return channels.checked_connection((host, port), timeout, self.source_address)


class _SMTP_SSL(smtplib.SMTP_SSL):
    def _get_socket(self, host, port, timeout):
        sock = channels.checked_connection((host, port), timeout, self.source_address)
        try:
            return self.context.wrap_socket(sock, server_hostname=host)
        except Exception:
            sock.close()
            raise


def _smtp(cfg, to, subject, text, high):
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = cfg["sender"], ", ".join(to), " ".join(subject.splitlines())
    if high:
        msg["Importance"] = "high"
    msg.set_content(text)
    tls = ssl.create_default_context()
    host, port = cfg["host"], cfg["port"]
    try:
        if cfg["tls"] == "implicit":
            client = _SMTP_SSL(host, port, timeout=10, context=tls)
        elif cfg["tls"] == "starttls":
            client = _SMTP(host, port, timeout=10)
        else:
            raise MailError("Choose an SMTP TLS mode.")
        with client:
            if cfg["tls"] == "starttls":
                client.starttls(context=tls)
            if cfg.get("username"):
                client.login(cfg["username"], cfg["secret"])
            if client.send_message(msg, from_addr=cfg["sender"], to_addrs=to):
                raise MailError("SMTP refused a recipient.")
    except smtplib.SMTPAuthenticationError:
        raise MailError("SMTP authentication failed.") from None
    except (ssl.SSLError, smtplib.SMTPNotSupportedError):
        raise MailError("SMTP TLS or authentication negotiation failed.") from None
    except (OSError, ValueError, UnicodeError):
        raise MailError("SMTP delivery failed. Check connection, sender and recipient.") from None
    return True


def send(cfg, to, subject, text, high=False):
    """Send a plain-text email to one address or a list (high=True: marked high importance).
    Raises MailError with a readable reason."""
    if not cfg:
        raise MailError("Email is disabled in notification settings.")
    to = [to] if isinstance(to, str) else list(to)
    if cfg.get("provider") == "smtp":
        return _smtp(cfg, to, subject, text, high)
    msg = {"message": {"subject": subject, "body": {"contentType": "Text", "content": text},
                       "toRecipients": [{"emailAddress": {"address": a}} for a in to],
                       "importance": "high" if high else "normal"},
           "saveToSentItems": False}
    for attempt in (1, 2):
        tok = _token(cfg)
        code, raw = _post(f"{GRAPH}/v1.0/users/{urllib.parse.quote(cfg['sender'])}/sendMail",
                          json.dumps(msg).encode(), {"Authorization": f"Bearer {tok}", "Content-Type": "application/json"})
        if code == 202:
            return True
        if code == 401 and attempt == 1:  # token went stale: sign in again once
            with _lock:
                _tok["key"] = None
            continue
        hint = ""
        if code == 403:
            hint = (" (the app has no Mail.Send rights for this mailbox yet: check the Exchange role assignment;"
                    " a new one can take up to 2 hours to apply)")
        raise MailError(f"sending failed ({code}): {_error_text(raw)}{hint}")
