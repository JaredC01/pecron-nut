"""Two-factor codes (TOTP, RFC 6238: 6 digits, 30 s, SHA-1), the kind every authenticator app reads
from a QR code, plus one-time recovery codes. Standard library only."""

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote

STEP = 30
RC_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # no 0/o, 1/l/i


def new_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def code_at(secret, step, digits=6):
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    h = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    o = h[-1] & 15
    return str((struct.unpack(">I", h[o:o + 4])[0] & 0x7FFFFFFF) % 10 ** digits).zfill(digits)


def match(secret, code, last_step=0, now=None):
    """The time step the code belongs to (one step of clock drift either way), or None.
    A step at or before last_step is refused, so a code can't be used twice."""
    code = "".join(c for c in str(code) if c.isdigit())
    if len(code) != 6 or not secret:
        return None
    t = int((time.time() if now is None else now) // STEP)
    for s in (t - 1, t, t + 1):
        if s > (last_step or 0) and hmac.compare_digest(code_at(secret, s), code):
            return s
    return None


def uri(secret, username, issuer):
    label = quote(f"{issuer}:{username}")
    return f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer)}&algorithm=SHA1&digits=6&period={STEP}"


def recovery_codes(n=10):
    out = []
    for _ in range(n):
        c = "".join(secrets.choice(RC_ALPHABET) for _ in range(10))
        out.append(f"{c[:5]}-{c[5:]}")
    return out


def norm_recovery(code):
    return "".join(c for c in str(code).lower() if c.isalnum())


def hash_recovery(code):
    return hashlib.sha256(norm_recovery(code).encode()).hexdigest()


def looks_like_recovery(code):
    return len(norm_recovery(code)) == 10 and not norm_recovery(code).isdigit()
