"""Version stamp from the files themselves: date of the newest file plus a short content fingerprint.

No version number to bump: any change to any file changes the fingerprint, so two copies with the
same fingerprint have the same files. Used by the node and by the dashboard image.
"""
import hashlib
import threading
import time
from pathlib import Path


def files_in(*paths, patterns=("*",)):
    """All files under the given files/folders (folders searched recursively), skipping caches."""
    out = []
    for p in paths:
        p = Path(p)
        if p.is_file():
            out.append(p)
        elif p.is_dir():
            for pat in patterns:
                out += [f for f in p.rglob(pat) if f.is_file() and "__pycache__" not in f.parts]
    return sorted(set(out))


def stamp(files, root):
    """{"stamp": "2026.12.15 · 3f9a1c", "date": ..., "hash": ...} for these files (names taken relative to root)."""
    h, newest = hashlib.sha1(), 0.0
    for f in files:
        h.update(str(Path(f).relative_to(root)).replace("\\", "/").encode() + b"\0")
        h.update(Path(f).read_bytes() + b"\0")
        newest = max(newest, Path(f).stat().st_mtime)
    date = time.strftime("%Y.%m.%d", time.localtime(newest)) if files else "-"
    short = h.hexdigest()[:6]
    return {"stamp": f"{date} · {short}", "date": date, "hash": short}


class PageFingerprint:
    """Track the files served from disk independently of the running code version."""

    def __init__(self, root, interval=0):
        self.root = Path(root)
        self.interval = interval
        self._lock = threading.Lock()
        self._next = 0
        self._signature = self._hash = None

    def _snapshot(self):
        signature = {}
        for path in files_in(self.root):
            st = path.stat()
            signature[path] = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        return signature

    def current(self):
        with self._lock:
            now = time.monotonic()
            if now < self._next:
                return self._hash
            self._next = now + self.interval
            try:
                signature = self._snapshot()
                if signature and signature != self._signature:
                    value = stamp(signature, self.root)["hash"]
                    # A web update may replace several files while we are reading them.
                    if signature == self._snapshot():
                        self._signature, self._hash = signature, value
            except OSError:
                # Keep status available during a replacement. Retry on the next check.
                pass
            return self._hash
