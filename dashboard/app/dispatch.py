"""Short-lived management requests inside the pinned Hybrid report exchange.

A pair secret is exchanged only at enrollment. The reporting token alone
cannot collect commands or acknowledge them. No pending request survives
restart. Each response is valid for a single outstanding report nonce.
"""
import hashlib
import hmac
import json
import secrets
import threading
import time


class Unavailable(Exception):
    pass


def mac(peer, kind, payload):
    # JSON object keys arrive as strings even when a reader uses numeric addresses.
    payload = json.loads(json.dumps(payload, allow_nan=False))
    data = json.dumps([kind, peer["id"], peer["site"], payload], sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode()
    return hmac.new(peer["management"].encode(), data, hashlib.sha256).hexdigest()


def authorized(role, request):
    if request.get("action") == "off" and request.get("mode", "graceful") != "graceful":
        return False
    if request.get("action") == "cycle" and request.get("mode", "graceful") != "graceful":
        return role == "admin" and request["mode"] == "hard"
    if request.get("action") in ("arm", "disarm", "practice", "force_cycle", "points"):
        return role == "admin"
    return role in ("operator", "admin") and request.get("action") in ("off", "on", "cycle", "cycle_now")


def check(peer, kind, payload, tag):
    return bool(peer.get("management") and isinstance(tag, str) and
                hmac.compare_digest(mac(peer, kind, payload), tag))


class Dispatch:
    def __init__(self):
        self.waiting = {}
        self.lock = threading.Lock()

    def submit(self, peer, request, role_check):
        link = peer["id"]
        if (not peer.get("management") or peer["status"] != "active" or peer["bench"]
                or not 0 <= time.time() - peer["last"] < 20):
            raise Unavailable("A fresh control-capable Hybrid link is required.")
        done = threading.Event()
        item = dict(id=secrets.token_hex(16), request=request, expires=time.monotonic()+12)
        with self.lock:
            if link in self.waiting:
                raise Unavailable("Another command is awaiting confirmation.")
            self.waiting[link] = (item, done, role_check)
        try:
            if not done.wait(14):
                raise Unavailable("Unconfirmed. Check the Pi before issuing another command.")
            if "result" not in item:
                raise Unavailable("Access changed or request expired.")
            return item["result"]
        finally:
            with self.lock:
                self.waiting.pop(link, None)

    def offer(self, peer, nonce):
        with self.lock:
            pending = self.waiting.get(peer["id"])
            if pending is None or peer["bench"]:
                return {}
            item, done, role_check = pending
            if item.get("sent") or done.is_set():
                return {}
            if time.monotonic() >= item["expires"] or not role_check():
                done.set()
                return {}
            envelope = dict(item, nonce=nonce)
            envelope["ttl"] = envelope.pop("expires") - time.monotonic()
            item["sent"] = True
            return dict(command=envelope, signature=mac(peer, "command", envelope))

    def acknowledge(self, peer, result, tag):
        if (not isinstance(result, dict) or not isinstance(result.get("response"), dict)
                or not check(peer, "result", result, tag)):
            return False
        with self.lock:
            pending = self.waiting.get(peer["id"])
            if pending is None:
                return False
            item, done, _ = pending
            if not item.get("sent") or result.get("id") != item["id"] or done.is_set():
                return False
            item["result"] = result["response"]
            done.set()
            return True


def execute(peer, reply, nonce, execute_local, started):
    command = reply["command"]
    if (not nonce or command.get("nonce") != nonce
            or not check(peer, "command", command, reply.get("signature"))
            or not 0 <= time.monotonic() - started < command["ttl"] <= 12):
        raise Unavailable("Expired or invalid command.")
    req = command["request"]
    if req.get("id") not in {u["id"] for u in peer["units"]} or not authorized(req.get("role"), req):
        raise Unavailable("Invalid unit or role.")
    deadline = time.time() + (started + command["ttl"] - time.monotonic())
    return dict(id=command["id"], response=execute_local(dict(req, expires=deadline)))
