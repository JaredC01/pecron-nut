"""Dashboard database (SQLite in the data volume): users, roles, sessions,
audit log, per-site history copied from the nodes, daily summaries, outage flags."""

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from itertools import groupby

ROLES = ("viewer", "operator", "admin")
SCHEMA = """
CREATE TABLE IF NOT EXISTS hybrid_copies (link TEXT, user_id INTEGER, PRIMARY KEY(link, user_id));
CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, pw TEXT NOT NULL,
  created TEXT, disabled INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS roles (user_id INTEGER, site TEXT, role TEXT, PRIMARY KEY (user_id, site));
CREATE TABLE IF NOT EXISTS sessions (id INTEGER PRIMARY KEY, th TEXT UNIQUE, user_id INTEGER, created REAL, seen REAL,
  ip TEXT, ua TEXT);
CREATE TABLE IF NOT EXISTS audit (id INTEGER PRIMARY KEY, ts TEXT, username TEXT, site TEXT, action TEXT, detail TEXT, ip TEXT);
CREATE TABLE IF NOT EXISTS minutes (site TEXT, node_id INTEGER, ts TEXT, data TEXT, PRIMARY KEY (site, node_id));
CREATE INDEX IF NOT EXISTS minutes_ts ON minutes(site, ts);
CREATE TABLE IF NOT EXISTS events (site TEXT, node_id INTEGER, ts TEXT, type TEXT, detail TEXT, PRIMARY KEY (site, node_id));
CREATE INDEX IF NOT EXISTS events_ts ON events(site, ts);
CREATE TABLE IF NOT EXISTS daily (site TEXT, day TEXT, in_kwh REAL, out_kwh REAL, minutes INTEGER,
  outages INTEGER, outages_manual INTEGER, outage_s INTEGER, PRIMARY KEY (site, day));
CREATE TABLE IF NOT EXISTS outage_flags (site TEXT, node_id INTEGER, manual INTEGER, username TEXT, ts TEXT,
  PRIMARY KEY (site, node_id));
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS sync (site TEXT PRIMARY KEY, minutes_id INTEGER DEFAULT 0, events_id INTEGER DEFAULT 0,
  node_boot TEXT);
CREATE TABLE IF NOT EXISTS site_alerts (user_id INTEGER, site TEXT, on_ INTEGER, PRIMARY KEY (user_id, site));
CREATE TABLE IF NOT EXISTS alert_settings (site TEXT PRIMARY KEY, after_s INTEGER, po_min INTEGER, email_min INTEGER);
CREATE TABLE IF NOT EXISTS test_windows (site TEXT, start REAL, until REAL, PRIMARY KEY(site,start));
CREATE TABLE IF NOT EXISTS schedule (site TEXT PRIMARY KEY, start REAL, until REAL, test INTEGER);
CREATE TABLE IF NOT EXISTS mutes (site TEXT PRIMARY KEY, until REAL, note TEXT, username TEXT, ts TEXT);
CREATE TABLE IF NOT EXISTS incidents (id INTEGER PRIMARY KEY, site TEXT, kind TEXT, started TEXT, started_t REAL,
  alerted_t REAL, last_po REAL DEFAULT 0, last_email REAL DEFAULT 0, receipt TEXT, acked_t REAL, acked_by TEXT,
  ack_via TEXT, ended_t REAL, stats TEXT);
CREATE INDEX IF NOT EXISTS incidents_open ON incidents(site, kind, ended_t);
"""
ALERT_DEFAULTS = {"after_s": 60, "po_min": 30, "email_min": 60}


def _th(tok):
    return hashlib.sha256(tok.encode()).hexdigest()


def now_iso():
    return datetime.now().isoformat(timespec="seconds")


# ---- passwords (scrypt, standard library)
def hash_pw(pw):
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${h.hex()}"


def check_pw(pw, stored):
    try:
        _, salt, h = stored.split("$")
        got = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1, dklen=32)
        return hmac.compare_digest(got.hex(), h)
    except Exception:
        return False


class DB:
    def __init__(self, path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.c = sqlite3.connect(path, check_same_thread=False)
        self.c.row_factory = sqlite3.Row
        self.c.execute("PRAGMA journal_mode=WAL")
        # sessions used to store the raw token; now only its hash (old sessions just sign in again)
        cols = [r[1] for r in self.c.execute("PRAGMA table_info(sessions)")]
        if cols and "th" not in cols:
            self.c.execute("DROP TABLE sessions")
        self.c.executescript(SCHEMA)
        for table in ("audit", "sessions"):  # tailnet device / owner / public path, when known
            if "net" not in [r[1] for r in self.c.execute(f"PRAGMA table_info({table})")]:
                self.c.execute(f"ALTER TABLE {table} ADD COLUMN net TEXT")
        ucols = [r[1] for r in self.c.execute("PRAGMA table_info(users)")]
        for col, typ in (("totp_secret", "TEXT"), ("totp_pending", "TEXT"), ("totp_last", "INTEGER DEFAULT 0"),
                         ("recovery", "TEXT"), ("global_admin", "INTEGER DEFAULT 0"), ("email", "TEXT"),
                         ("reenroll", "INTEGER DEFAULT 0")):
            if col not in ucols:
                self.c.execute(f"ALTER TABLE users ADD COLUMN {col} {typ}")
        self.c.commit()
        self.site_ids = []  # configured sites; a global admin is admin on all of them
        self.netinfo = None  # set by the server: ip -> 'device · owner · direct from x' (or None)
        self.lock = threading.RLock()
        try:
            from history_windows import BatteryHistory
        except ModuleNotFoundError:  # direct import from the source checkout
            import sys
            from pathlib import Path
            sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "node"))
            from history_windows import BatteryHistory
        self.battery = BatteryHistory(self.c, self.lock)

    def q(self, sql, args=(), one=False):
        with self.lock:
            cur = self.c.execute(sql, args)
            rows = cur.fetchall()
        return (rows[0] if rows else None) if one else rows

    def x(self, sql, args=()):
        with self.lock:
            cur = self.c.execute(sql, args)
            self.c.commit()
            return cur.lastrowid

    def xn(self, sql, args=()):
        """Like x, but returns the number of rows changed."""
        with self.lock:
            cur = self.c.execute(sql, args)
            self.c.commit()
            return cur.rowcount

    def xmany(self, sql, rows):
        with self.lock:
            self.c.executemany(sql, rows)
            self.c.commit()

    # ---- users
    def add_user(self, username, pw):
        return self.x("INSERT INTO users (username, pw, created) VALUES (?, ?, ?)", (username, hash_pw(pw), now_iso()))

    def set_pw(self, uid, pw):
        self.x("UPDATE users SET pw = ? WHERE id = ?", (hash_pw(pw), uid))
        self.x("DELETE FROM sessions WHERE user_id = ?", (uid,))

    def set_role(self, uid, site, role):
        """Set a site role. Alert emails: promoting to operator/admin turns them on; demoting keeps them as they were."""
        old = self.roles(uid).get(site)
        was_on = self.alerts_on(uid, site)
        if role in ("operator", "admin") and old not in ("operator", "admin"):
            self.set_alert(uid, site, True)
        elif role not in (None, "", "none"):
            self.set_alert(uid, site, was_on)
        self._set_role(uid, site, role)

    def _set_role(self, uid, site, role):
        if role in (None, "", "none"):
            self.x("DELETE FROM roles WHERE user_id = ? AND site = ?", (uid, site))
        else:
            assert role in ROLES
            self.x("INSERT OR REPLACE INTO roles (user_id, site, role) VALUES (?, ?, ?)", (uid, site, role))

    def user(self, username=None, uid=None):
        if uid is not None:
            return self.q("SELECT * FROM users WHERE id = ?", (uid,), one=True)
        return self.q("SELECT * FROM users WHERE username = ?", (username,), one=True)

    def stored_roles(self, uid):
        """Per-site roles as set on the Admin page (ignores the global admin flag)."""
        return {r["site"]: r["role"] for r in self.q("SELECT site, role FROM roles WHERE user_id = ?", (uid,))}

    def is_global(self, uid):
        r = self.q("SELECT global_admin FROM users WHERE id = ?", (uid,), one=True)
        return bool(r and r["global_admin"])

    def roles(self, uid):
        """Effective roles: a global admin is admin on every configured site, including ones added later."""
        if self.is_global(uid):
            return {s: "admin" for s in self.site_ids}
        return self.stored_roles(uid)

    def set_global(self, uid, on):
        with self.lock, self.c:
            self.c.execute("UPDATE users SET global_admin = ? WHERE id = ?", (1 if on else 0, uid))
            if not on:
                self.c.execute("DELETE FROM hybrid_copies WHERE user_id = ?", (uid,))

    def promote_full_admins(self):
        """Once ever (first server start with global admins): admins of every configured site become global."""
        out = []
        if not self.site_ids or self.q("SELECT 1 FROM meta WHERE k = 'global_promoted'", one=True):
            return out
        self.x("INSERT INTO meta VALUES ('global_promoted', ?)", (now_iso(),))
        if self.q("SELECT 1 FROM users WHERE global_admin = 1 LIMIT 1"):
            return out
        for u in self.q("SELECT id, username FROM users WHERE disabled = 0"):
            r = self.stored_roles(u["id"])
            if all(r.get(s) == "admin" for s in self.site_ids):
                self.set_global(u["id"], True)
                out.append(u["username"])
        return out

    def delete_user(self, uid):
        """Delete a (disabled) user for good (user, 2026-12-16). Returns (old name, new name, email, roles).
        The account rows go; the history keeps the person, renamed to name~YYYYMMDD-HHMM (" #2" on a clash),
        so the name can be used again. Renamed: audit username + detail user/by, acknowledgements, mutes,
        outage flags, and node events' "by" (power actions)."""
        with self.lock:
            u = self.user(uid=uid)
            old = u["username"]
            base = f"{old}~{datetime.now().strftime('%Y%m%d-%H%M')}"
            new, n = base, 1
            while (self.q("SELECT 1 FROM audit WHERE username = ? LIMIT 1", (new,), one=True)
                   or self.q("SELECT 1 FROM users WHERE username = ?", (new,), one=True)):
                n += 1
                new = f"{base} #{n}"
            info = (old, new, u["email"], self.stored_roles(uid), bool(u["global_admin"]))
            c = self.c
            for t in ("sessions", "roles", "site_alerts", "hybrid_copies"):
                c.execute(f"DELETE FROM {t} WHERE user_id = ?", (uid,))
            c.execute("DELETE FROM users WHERE id = ?", (uid,))
            c.execute("UPDATE audit SET username = ? WHERE username = ?", (new, old))
            c.execute("UPDATE incidents SET acked_by = ? WHERE acked_by = ?", (new, old))
            c.execute("UPDATE mutes SET username = ? WHERE username = ?", (new, old))
            c.execute("UPDATE outage_flags SET username = ? WHERE username = ?", (new, old))
            for table, key in (("audit", "id"), ("events", "rowid")):
                skip = " AND action != 'user_deleted'" if table == "audit" else ""   # an earlier delete of a same-named user stays as written
                rows = c.execute(f"SELECT {key} AS k, detail FROM {table} WHERE detail LIKE ?{skip}", (f'%"{old}"%',)).fetchall()
                for r in rows:
                    try:
                        d = json.loads(r["detail"])
                    except (TypeError, ValueError):
                        continue
                    if not isinstance(d, dict):
                        continue
                    hit = False
                    for k in ("user", "by", "now_by"):
                        if d.get(k) == old:
                            d[k] = new; hit = True
                    if hit:
                        c.execute(f"UPDATE {table} SET detail = ? WHERE {key} = ?", (json.dumps(d), r["k"]))
            c.commit()
            return info

    def users(self):
        out = []
        for u in self.q("SELECT id, username, email, created, disabled, global_admin, reenroll, totp_secret IS NOT NULL AS twofa FROM users ORDER BY username COLLATE NOCASE"):
            last = self.q("SELECT ts FROM audit WHERE username = ? AND action = 'login' ORDER BY id DESC LIMIT 1",
                          (u["username"],), one=True)
            n = self.q("SELECT COUNT(*) AS n FROM sessions WHERE user_id = ?", (u["id"],), one=True)["n"]
            out.append({**dict(u), "twofa": bool(u["twofa"]), "reenroll": bool(u["reenroll"]), "global_admin": bool(u["global_admin"]),
                        "roles": self.roles(u["id"]), "stored_roles": self.stored_roles(u["id"]),
                        "last_login": last["ts"] if last else None, "sessions": n,
                        "alerts": {s: self.alerts_on(u["id"], s) for s in self.roles(u["id"])}})
        return out

    def set_email(self, uid, email):
        self.x("UPDATE users SET email = ? WHERE id = ?", (email or None, uid))

    # ---- alert emails per user and site: default on for operators and admins, off for viewers
    def alerts_on(self, uid, site):
        r = self.q("SELECT on_ FROM site_alerts WHERE user_id = ? AND site = ?", (uid, site), one=True)
        if r:
            return bool(r["on_"])
        return self.roles(uid).get(site) in ("operator", "admin")

    def set_alert(self, uid, site, on):
        self.x("INSERT OR REPLACE INTO site_alerts VALUES (?, ?, ?)", (uid, site, 1 if on else 0))

    def user_recipients(self, site):
        """Enabled accounts with site access and their alert bell on."""
        out = []
        for u in self.q("SELECT id, username, email FROM users WHERE disabled = 0 AND email IS NOT NULL AND email != ''"):
            if site in self.roles(u["id"]) and self.alerts_on(u["id"], site):
                out.append((u["username"], u["email"]))
        return out

    def hybrid_recipients(self):
        if getattr(self, "local_fleet", False):
            return self.q("""SELECT id, coalesce(json_extract(state,'$.mail_list'),'[]') FROM fleet
                             WHERE json_extract(state,'$.status')='active'
                             AND json_extract(state,'$.management') IS NOT NULL
                             AND NOT json_extract(state,'$.bench')""", one=True)

    def recipients(self, site):
        with self.lock:
            row = self.hybrid_recipients() if site == "local" else None
            if not row:
                return self.user_recipients(site)
            # The first element goes to the audit log. Never put a synced address there.
            people = {a.casefold(): ("site recipient", a) for a in json.loads(row[1])}
            for u in self.q("""SELECT id,username,email FROM users JOIN hybrid_copies ON user_id=id
                               WHERE link=? AND disabled=0 AND global_admin=1 AND email!=''""", (row[0],)):
                if self.alerts_on(u["id"], site):
                    people.setdefault(u["email"].casefold(), (u["username"], u["email"]))
            return list(people.values())

    def alert_settings(self, site):
        r = self.q("SELECT * FROM alert_settings WHERE site = ?", (site,), one=True)
        return {k: (r[k] if r and r[k] is not None else v) for k, v in ALERT_DEFAULTS.items()}

    def set_alert_settings(self, site, **kw):
        cur = self.alert_settings(site)
        cur.update(kw)
        self.x("INSERT OR REPLACE INTO alert_settings VALUES (?, ?, ?, ?)", (site, cur["after_s"], cur["po_min"], cur["email_min"]))

    def mute(self, site):
        """Active maintenance mute for a site, or None."""
        r = self.q("SELECT * FROM mutes WHERE site = ?", (site,), one=True)
        if r and r["until"] > time.time():
            return dict(r)
        now = time.time()
        window = self.q("SELECT * FROM schedule WHERE site=? AND start<=? AND until>?", (site, now, now), one=True)
        if window:
            return dict(site=site, until=window["until"], note="Scheduled test" if window["test"] else "Scheduled maintenance",
                        username="system", ts=datetime.fromtimestamp(window["start"]).isoformat())
        return None

    def set_mute(self, site, until, note, username):
        self.x("INSERT OR REPLACE INTO mutes VALUES (?, ?, ?, ?, ?)", (site, until, note, username, now_iso()))

    def schedule(self, site, start=None, until=None, test=False):
        now = time.time()
        with self.lock, self.c:
            self.c.execute("DELETE FROM schedule WHERE site=?", (site,))
            self.c.execute("DELETE FROM test_windows WHERE site=? AND start>=?", (site, now))
            self.c.execute("UPDATE test_windows SET until=? WHERE site=? AND until>?", (now, site, now))
            if start is not None:
                self.c.execute("INSERT INTO schedule VALUES (?,?,?,?)", (site, start, until, int(test)))
                if test:
                    self.c.execute("INSERT OR REPLACE INTO test_windows VALUES (?,?,?)", (site, start, until))

    def end_mute(self, site):
        stopped = self.xn("DELETE FROM mutes WHERE site = ?", (site,))
        now = time.time()
        if self.q("SELECT 1 FROM schedule WHERE site=? AND start<=? AND until>?", (site, now, now)):
            self.schedule(site)
            return 1
        return stopped

    # ---- incidents (one per outage or node silence); the alert engine owns these
    def incident(self, iid):
        r = self.q("SELECT * FROM incidents WHERE id = ?", (iid,), one=True)
        return self._inc(r)

    def open_incident(self, site, kind):
        r = self.q("SELECT * FROM incidents WHERE site = ? AND kind = ? AND ended_t IS NULL ORDER BY id DESC LIMIT 1", (site, kind), one=True)
        return self._inc(r)

    def pushover_in_use(self, now):
        """Keep the original token until all potentially repeating deliveries are resolved."""
        return bool(self.q("""
            SELECT 1 FROM incidents
            WHERE (receipt IS NOT NULL OR json_extract(stats, '$.po_pending') IS NOT NULL)
            AND coalesce(ack_via, '') != 'pushover'
            AND (coalesce(json_extract(stats, '$.po_until'),
                          coalesce(nullif(last_po, 0), alerted_t, started_t) + 10860) > ?
                 OR (ended_t IS NULL AND acked_t IS NULL AND receipt IS NOT NULL))
            LIMIT 1""", (now,), one=True))

    def recent_incidents(self, since_t):
        return [self._inc(r) for r in self.q("SELECT * FROM incidents WHERE ended_t IS NULL OR ended_t >= ? ORDER BY id", (since_t,))]

    def _inc(self, r):
        if not r:
            return None
        d = dict(r)
        d["stats"] = json.loads(d["stats"] or "{}")
        return d

    def new_incident(self, site, kind, started, started_t):
        return self.x("INSERT INTO incidents (site, kind, started, started_t, stats) VALUES (?, ?, ?, ?, '{}')",
                      (site, kind, started, started_t))

    def update_incident(self, iid, **kw):
        if "stats" in kw:
            kw["stats"] = json.dumps(kw["stats"])
        fields = {"alerted_t", "last_po", "last_email", "receipt", "acked_t", "acked_by", "ack_via", "ended_t", "stats"}
        if not kw or not kw.keys() <= fields:
            raise ValueError("Invalid incident update")
        # A crash must not commit a delivery timestamp separately from its receipt and retry state.
        assignments = ", ".join(f"{k} = ?" for k in kw)
        self.x(f"UPDATE incidents SET {assignments} WHERE id = ?", (*kw.values(), iid))

    # ---- two-factor (TOTP); secrets never leave the server except once, at setup
    def set_totp_pending(self, uid, secret):
        self.x("UPDATE users SET totp_pending = ? WHERE id = ?", (secret, uid))

    def enable_totp(self, uid, secret, step, code_hashes):
        self.x("UPDATE users SET totp_secret = ?, totp_pending = NULL, totp_last = ?, recovery = ?, reenroll = 0 WHERE id = ?",
               (secret, step, json.dumps(code_hashes), uid))

    def disable_totp(self, uid):
        self.x("UPDATE users SET totp_secret = NULL, totp_pending = NULL, totp_last = 0, recovery = NULL WHERE id = ?", (uid,))

    def set_totp_last(self, uid, step):
        self.x("UPDATE users SET totp_last = ? WHERE id = ?", (step, uid))

    def set_recovery(self, uid, code_hashes):
        self.x("UPDATE users SET recovery = ? WHERE id = ?", (json.dumps(code_hashes), uid))

    def recovery_left(self, uid):
        r = self.q("SELECT recovery FROM users WHERE id = ?", (uid,), one=True)
        return len(json.loads(r["recovery"])) if r and r["recovery"] else 0

    def use_recovery(self, uid, code_hash):
        """Spend one recovery code; True if it was valid (each works once)."""
        with self.lock:
            r = self.q("SELECT recovery FROM users WHERE id = ?", (uid,), one=True)
            left = json.loads(r["recovery"]) if r and r["recovery"] else []
            hit = [h for h in left if hmac.compare_digest(h, code_hash)]
            if not hit:
                return False
            left.remove(hit[0])
            self.set_recovery(uid, left)
            return True

    # ---- sessions
    # Only a hash of each token is stored, so a copy of the database can't be used to sign in.
    def new_session(self, uid, ip, ua=""):
        tok = secrets.token_urlsafe(32)
        t = time.time()
        self.x("INSERT INTO sessions (th, user_id, created, seen, ip, ua, net) VALUES (?, ?, ?, ?, ?, ?, ?)",
               (_th(tok), uid, t, t, ip, (ua or "")[:200], self._net(ip)))
        return tok

    def session(self, tok, idle_s, max_s, ip=None):
        """(user, session row) for a cookie token, or (None, None)."""
        if not tok:
            return None, None
        s = self.q("SELECT * FROM sessions WHERE th = ?", (_th(tok),), one=True)
        if not s:
            return None, None
        t = time.time()
        if t - s["seen"] > idle_s or t - s["created"] > max_s:
            self.x("DELETE FROM sessions WHERE id = ?", (s["id"],))
            return None, None
        if ip and ip != s["ip"]:
            self.x("UPDATE sessions SET seen = ?, ip = ?, net = ? WHERE id = ?", (t, ip, self._net(ip), s["id"]))
        elif t - s["seen"] > 60:
            self.x("UPDATE sessions SET seen = ? WHERE id = ?", (t, s["id"]))
        u = self.user(uid=s["user_id"])
        return (u, s) if u and not u["disabled"] else (None, None)

    def session_user(self, tok, idle_s, max_s):
        return self.session(tok, idle_s, max_s)[0]

    def end_session(self, tok):
        self.x("DELETE FROM sessions WHERE th = ?", (_th(tok or ""),))

    def end_session_id(self, uid, sid):
        return self.xn("DELETE FROM sessions WHERE id = ? AND user_id = ?", (sid, uid))

    def end_sessions(self, uid, keep_id=None):
        """Sign a user out everywhere (or everywhere but one session). Returns how many ended."""
        return self.xn("DELETE FROM sessions WHERE user_id = ? AND id IS NOT ?", (uid, keep_id))

    def sessions_of(self, uid):
        return [dict(r) for r in self.q("SELECT id, created, seen, ip, ua, net FROM sessions WHERE user_id = ? ORDER BY seen DESC", (uid,))]

    def purge_sessions(self, idle_s, max_s):
        t = time.time()
        return self.xn("DELETE FROM sessions WHERE seen < ? OR created < ?", (t - idle_s, t - max_s))

    # ---- audit
    def _net(self, ip):
        try:
            return self.netinfo(ip) if ip and self.netinfo else None
        except Exception:
            return None

    def audit(self, username, action, site=None, detail=None, ip=None):
        self.x("INSERT INTO audit (ts, username, site, action, detail, ip, net) VALUES (?, ?, ?, ?, ?, ?, ?)",
               (now_iso(), username, site, action, json.dumps(detail) if detail is not None else None, ip, self._net(ip)))

    def pin_known(self, hostport):
        """Was this node's certificate ever pinned or trusted? (A missing pin then isn't a first contact.)"""
        for (d,) in self.q("SELECT detail FROM audit WHERE action IN ('node_cert_pinned', 'node_cert_trusted')"):
            try:
                if (json.loads(d) or {}).get("node") == hostport:
                    return True
            except (TypeError, ValueError):
                continue
        return False

    def audit_rows(self, limit=500):
        return [dict(r) for r in self.q("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,))]

    # ---- history copied from nodes, stored per unit under "<site>/<unit id>"
    def adopt_site_data(self, site, key):
        """One-time move: history stored under the plain site id (one unit per site, before 2026-12-16)
        becomes the first unit's. The node's ids carry on (its data moved with the unit), so sync resumes."""
        if not self.q("SELECT 1 FROM sync WHERE site = ?", (site,), one=True) and \
                not self.q("SELECT 1 FROM minutes WHERE site = ? LIMIT 1", (site,), one=True):
            return False
        with self.lock:
            for t in ("minutes", "events", "daily", "outage_flags", "sync"):
                self.c.execute(f"UPDATE OR IGNORE {t} SET site = ? WHERE site = ?", (key, site))
                self.c.execute(f"DELETE FROM {t} WHERE site = ?", (site,))
            self.c.commit()
        self.audit("system", "history_moved", site, {"to": key})
        return True

    def sync_state(self, site):
        r = self.q("SELECT * FROM sync WHERE site = ?", (site,), one=True)
        if not r:
            self.x("INSERT INTO sync (site) VALUES (?)", (site,))
            r = self.q("SELECT * FROM sync WHERE site = ?", (site,), one=True)
        return dict(r)

    def set_sync(self, site, **kw):
        for k, v in kw.items():
            self.x(f"UPDATE sync SET {k} = ? WHERE site = ?", (v, site))

    def add_minutes(self, site, rows):
        self.xmany("INSERT OR IGNORE INTO minutes VALUES (?, ?, ?, ?)",
                   [(site, r["id"], r["ts"], json.dumps({k: v for k, v in r.items() if k not in ("id", "ts")}))
                    for r in rows])

    def mark_test(self, key, idx, ts, detail):
        # Match the start of the outage, including delayed sync after a test has ended.
        site = key.split("/", 1)[0]
        try:
            started = datetime.fromisoformat(ts).timestamp() - float(detail.get("seconds") or 0)
        except (TypeError, ValueError, OverflowError, OSError):
            return
        self.c.execute("INSERT OR IGNORE INTO outage_flags SELECT ?,?,1,'test',? FROM test_windows "
                       "WHERE site=? AND start<=? AND until>?", (key, idx, ts, site, started, started))

    def add_events(self, site, rows):
        with self.lock, self.c:
            for r in rows:
                detail = {k: v for k, v in r.items() if k not in ("id", "ts", "type")}
                result = self.c.execute("INSERT OR IGNORE INTO events VALUES (?,?,?,?,?)",
                                        (site, r["id"], r["ts"], r["type"], json.dumps(detail)))
                if result.rowcount and r["type"] == "grid_back":
                    self.mark_test(site, r["id"], r["ts"], detail)

    def minutes(self, site, hours, fields=None, step=1, rollup=False):
        cut = (datetime.now() - timedelta(hours=hours)).isoformat(timespec="seconds")
        rows = self.q("SELECT node_id, ts, data FROM minutes WHERE site = ? AND ts >= ? ORDER BY ts, node_id", (site, cut))
        if rollup:
            # A repeated local minute replaces the previous row on the node.
            # Mirror that rule for charts without discarding any synced rows.
            rows = [max(group, key=lambda r: r["node_id"]) for _, group in groupby(rows, lambda r: r["ts"])]
        if rollup and step > 1:
            try:
                from history_windows import compact
            except ModuleNotFoundError:  # db imported directly from a source checkout
                import sys
                from pathlib import Path
                sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "node"))
                from history_windows import compact
            return compact(({"ts": r["ts"], **json.loads(r["data"])} for r in rows), step, fields)
        rows = rows[::step] if step > 1 else rows
        out = []
        keep = set(fields) if fields else None
        for r in rows:
            d = json.loads(r["data"])
            if keep is not None:
                d = {k: v for k, v in d.items() if k in keep}
            out.append({"id": r["node_id"], "ts": r["ts"], **d})
        return out

    def charge_events(self, site, hours):
        cut = (datetime.now() - timedelta(hours=hours)).isoformat(timespec="seconds")
        rows = self.q("SELECT * FROM events WHERE site = ? AND ts >= ? AND type IN ('charge_start','charge_end') "
                      "ORDER BY ts DESC, node_id DESC LIMIT 50000", (site, cut))
        return [{"id": r["node_id"], "ts": r["ts"], "type": r["type"], **json.loads(r["detail"])} for r in rows]

    def events(self, site, limit=300):
        flags = {r["node_id"]: dict(r) for r in self.q("SELECT * FROM outage_flags WHERE site = ?", (site,))}
        out = []
        for r in self.q("SELECT * FROM events WHERE site = ? ORDER BY ts DESC, node_id DESC LIMIT ?", (site, limit)):
            e = {"id": r["node_id"], "ts": r["ts"], "type": r["type"], **json.loads(r["detail"])}
            f = flags.get(r["node_id"])
            if r["type"] == "grid_back":
                e["manual"] = bool(f and f["manual"])
                e["manual_by"] = f["username"] if f else None
            out.append(e)
        return out

    def flag_outage(self, site, node_id, manual, username):
        self.x("INSERT OR REPLACE INTO outage_flags VALUES (?, ?, ?, ?, ?)", (site, node_id, int(manual), username, now_iso()))

    # ---- daily summaries (kept for months after the detail is pruned)
    def rollup(self, site, detail_days, summary_days):
        today = datetime.now().date().isoformat()
        rows = self.q("SELECT substr(ts,1,10) AS day, data FROM minutes WHERE site = ? AND substr(ts,1,10) < ? "
                      "AND substr(ts,1,10) NOT IN (SELECT day FROM daily WHERE site = ?)", (site, today, site))
        days = {}
        for r in rows:
            d = json.loads(r["data"])
            x = days.setdefault(r["day"], [0.0, 0.0, 0])
            x[0] += d.get("in_w", [0])[0] / 60000
            x[1] += d.get("load_w", [0])[0] / 60000
            x[2] += 1
        for day, (i, o, n) in days.items():
            outs = self.q("SELECT e.node_id, e.detail, f.manual FROM events e LEFT JOIN outage_flags f "
                          "ON f.site = e.site AND f.node_id = e.node_id WHERE e.site = ? AND e.type = 'grid_back' "
                          "AND substr(e.ts,1,10) = ?", (site, day))
            man = sum(1 for e in outs if e["manual"])
            secs = sum(json.loads(e["detail"]).get("seconds", 0) for e in outs if not e["manual"])
            self.x("INSERT OR REPLACE INTO daily VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                   (site, day, round(i, 3), round(o, 3), n, len(outs) - man, man, secs))
        cut = (datetime.now() - timedelta(days=detail_days)).isoformat(timespec="seconds")
        self.x("DELETE FROM minutes WHERE site = ? AND ts < ?", (site, cut))
        self.x("DELETE FROM daily WHERE site = ? AND day < ?",
               (site, (datetime.now() - timedelta(days=summary_days)).date().isoformat()))

    def recount_outages(self, site, node_id, *, commit=True):
        """A manual flag changed: recount only that outage's day in daily (Neon QA 2026-12-21: deleting every daily
        row and rebuilding from minutes lost every day older than detail_days)."""
        e = self.q("SELECT ts FROM events WHERE site = ? AND node_id = ?", (site, node_id), one=True)
        if not e:
            return
        day = e["ts"][:10]
        outs = self.q("SELECT e.detail, f.manual FROM events e LEFT JOIN outage_flags f "
                      "ON f.site = e.site AND f.node_id = e.node_id WHERE e.site = ? AND e.type = 'grid_back' "
                      "AND substr(e.ts,1,10) = ?", (site, day))
        man = sum(1 for x in outs if x["manual"])
        secs = sum(json.loads(x["detail"]).get("seconds", 0) for x in outs if not x["manual"])
        write = self.x if commit else self.c.execute
        write("UPDATE daily SET outages = ?, outages_manual = ?, outage_s = ? WHERE site = ? AND day = ?",
               (len(outs) - man, man, secs, site, day))

    def daily(self, site, days):
        cut = (datetime.now() - timedelta(days=days)).date().isoformat()
        rows = [dict(r) for r in self.q("SELECT * FROM daily WHERE site = ? AND day >= ? ORDER BY day", (site, cut))]
        # today, live from minutes
        today = datetime.now().date().isoformat()
        t = self.q("SELECT data FROM minutes WHERE site = ? AND substr(ts,1,10) = ?", (site, today))
        if t:
            i = sum(json.loads(r["data"]).get("in_w", [0])[0] for r in t) / 60000
            o = sum(json.loads(r["data"]).get("load_w", [0])[0] for r in t) / 60000
            rows.append({"site": site, "day": today, "in_kwh": round(i, 3), "out_kwh": round(o, 3), "minutes": len(t)})
        return rows

    def summary(self, site, days=183):
        cut = (datetime.now() - timedelta(days=days)).date().isoformat()
        r = self.q("SELECT COUNT(*) AS days, SUM(in_kwh) AS in_kwh, SUM(out_kwh) AS out_kwh, SUM(outages) AS outages, "
                   "SUM(outages_manual) AS manual, SUM(outage_s) AS outage_s, MIN(day) AS first FROM daily "
                   "WHERE site = ? AND day >= ?", (site, cut), one=True)
        return dict(r) if r else {}
