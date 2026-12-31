"""Pinned Hybrid links. Invitations, local admin sessions and report tokens are distinct."""
import hashlib
import hmac
import http.client
import ipaddress
import json
import re
import secrets
import socket
import ssl
import threading
import time
from datetime import datetime, timedelta
from urllib.parse import urlsplit

import channels
import dispatch
import history_backup
import mailer
import nodehttp
import poller
import pushover

TTL = 600
MAX_REPORT = 2_000_000
CHUNK = 480000  # leave room for status and both ordinary sync batches
LAN = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
PUBLIC = "id site status code feed bench last backup version problem alerts health".split()


class Invalid(Exception):
    pass


def require(result, reason="Check the connection details and try again."):
    if not result:
        raise Invalid(reason)


def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()


def download_host(value):
    """Only a short DNS label belongs in a filename, never a domain or address."""
    if not isinstance(value, str) or len(value) > 254:
        return ""
    labels = value.removesuffix(".").split(".")
    if labels[0].isdigit() or not all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", s)
                                    for s in labels):
        return ""
    return labels[0]


def dumps(o):
    return json.dumps(o, separators=(",", ":"), allow_nan=False)


def identifier(s):
    require(isinstance(s, str) and re.fullmatch(r"[A-Za-z0-9_]{1,16}", s) and s.lower() != "all",
            "Check the unit ID.")
    return s


def settings(b):
    feed = b.get("feed", "").strip()
    require(not feed or re.fullmatch(r"[a-zA-Z0-9_ ]{1,24}", feed), "Check the feed name.")
    require(type(b.get("bench", False)) is bool)
    return dict(feed=feed, bench=b.get("bench", False))


def send(peer, body):
    address = urlsplit(peer["address"])
    require(address.scheme == "https" and address.path in ("", "/") and not
            (address.query or address.fragment or address.username or address.password))
    ip = ipaddress.IPv4Address(address.hostname)
    require(any(ip in net for net in LAN), "Use the dashboard’s private IPv4 address and HTTPS port.")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    conn = http.client.HTTPSConnection(str(ip), address.port or 443, context=ctx, timeout=6)
    conn.auto_open = False
    try:
        conn.connect()
        actual = hashlib.sha256(conn.sock.getpeercert(binary_form=True)).hexdigest()
        require(hmac.compare_digest(actual, peer["pin"]), "Certificate changed. Check the dashboard before pairing again.")
        conn.request("POST", "/api/fleet/report", dumps(body).encode(),
                     {"X-PNUT": "1", "Content-Type": "application/json"})
        response = conn.getresponse()
        require(response.status == 200, "Dashboard refused the link. Check the invitation or access.")
        return json.loads(response.read(MAX_REPORT if "mail_request" in body else 65536))
    finally:
        conn.close()


def admin_link(u, role, now):
    """Only offer a paired Pi's own web UI to the site's administrators."""
    if role != "admin" or getattr(u.node, "paired", False) is not True:
        return {}
    link = None
    peer = getattr(u.node, "report_ip", None)
    pi = (u.status or {}).get("pi")
    if (u.reachable and u.status_t and 0 <= now - u.status_t < 30
            and isinstance(peer, str) and isinstance(pi, dict) and pi.get("ip") == peer):
        try:
            ip = ipaddress.IPv4Address(peer)
        except ValueError:
            pass
        else:
            if str(ip) == peer and any(ip in net for net in LAN):
                link = f"https://{ip}:8443/admin"
    return {"local_admin": link}


def live(u, now):
    if not u.reachable or not u.status_t or not 0 <= now - u.status_t < 20:
        return None
    keys = ("unit time mode capabilities grid battery power temps switches packs charging pack_current_a "
            "last_charge float outage last_outage thresholds plan safety shutdown links pi node").split()
    st = {k: u.status[k] for k in keys if k in u.status}
    links = dict(st.get("links", {}))
    nut = links.get("nut") or {}
    clients = nut.get("clients")
    # Keep the per-unit connection total without sending addresses or login lists.
    count = (sum(len(v) for v in clients.values()) if isinstance(clients, dict)
             and all(isinstance(v, list) for v in clients.values()) else None)
    links["nut"] = dict(nut, clients={}, client_count=count)
    st["links"] = links
    st["capabilities"] = dict(st.get("capabilities", {}), manual_ac=False, epaper=False)
    return st


def central_job(job, uid, central):
    """Hybrid jobs always target the one reporting unit, even on a multi-unit Pi."""
    require(isinstance(job, dict) and job.get("units") == [uid])
    per = job.get("per")
    require(isinstance(per, dict) and list(per) == [uid] and isinstance(per[uid], dict))
    require(isinstance(job.get("id"), str) and job.get("action") in ("cycle", "on", "off"))
    mapped = dict(job, units=[central], per={central: per[uid]})
    for key in ("went_off", "maybe_off", "held_off", "recovery_wait", "telemetry_timeout"):
        if key in job:
            require(job[key] in ([], [uid]))
            mapped[key] = [central] if job[key] else []
    return mapped


def health(uid, st):
    pi, links = st.get("pi") or {}, st.get("links") or {}
    raw = pi.get("throttled")
    return dict(id=uid, ble=bool(links.get("ble", {}).get("ok")),
                rs485=links.get("rs485", {}).get("ok") if st["capabilities"].get("rs485") else None,
                uptime=st.get("node", {}).get("uptime_s"),
                throttled=int(raw, 16) if isinstance(raw, str) and re.fullmatch(r"0x[0-9a-fA-F]+", raw) else None,
                free_mb=round((pi["disk_total_gb"] - pi["disk_used_gb"]) * 1000)
                if pi.get("disk_total_gb") and pi.get("disk_used_gb") is not None else None)


class Fleet:
    def __init__(self, data, db, pollers, local, version, stop, https_port=8443):
        self.data, self.db, self.pollers = data, db, pollers
        self.local, self.version, self.stop = local, version, stop
        self.https_port = https_port
        self.guard = threading.RLock()
        self.dispatch = dispatch.Dispatch()
        self.execute_local = None
        self.invitations = {}
        self.handoff = 0
        self.recovery = None
        if local:
            import recovery
            self.recovery = recovery.Recovery(data, db, self.mode)
        db.x("CREATE TABLE IF NOT EXISTS fleet (id TEXT PRIMARY KEY, state TEXT, archive TEXT)")
        db.local_fleet = local
        if not local:
            # Keep large snapshots out of the row rewritten every five seconds.
            self.uploads = {}
            db.x("""CREATE TABLE IF NOT EXISTS archive_parts (
                    link TEXT, revision TEXT, start INTEGER, part TEXT, PRIMARY KEY(link,revision,start))""")
            for peer in self.peers():
                if peer.get("approved") and peer["site"] in pollers:
                    pollers[peer["site"]].reserved.update(u["central"].upper() for u in peer["units"])
                if peer["status"] == "active" and peer["site"] in pollers:
                    self.attach(peer)

    def peers(self):
        return [json.loads(r[0]) for r in self.db.q("SELECT state FROM fleet")]

    def get(self, uid):
        row = self.db.q("SELECT state FROM fleet WHERE id=?", (uid,), one=True)
        require(row, "This connection is no longer available.")
        return json.loads(row[0])

    def save(self, p):
        if not self.local and p["status"] == "revoked":
            self.uploads.pop(p["id"], None)
            self.db.c.execute("DELETE FROM archive_parts WHERE link=? AND revision<>?",
                              (p["id"], p.get("archive_revision", "")))
        self.db.c.execute("INSERT INTO fleet(id,state) VALUES(?,?) ON CONFLICT(id) DO UPDATE SET state=excluded.state",
                          (p["id"], dumps(p)))

    def attach(self, link, readings=None, report_ip=None):
        site = self.pollers[link["site"]]
        if link["bench"]:
            # Bench telemetry stays in Admin, outside the live site's totals and incident engine.
            self.detach(link)
            return
        n = poller.Node("paired:" + link["id"])
        n.paired, n.feed, n.bench = True, link["feed"], link["bench"]
        # Keep the transport address only in memory. Preference changes can
        # preserve it for the same link, never for a replacement or new report.
        n.report_ip = report_ip if readings is not None else next(
            (getattr(node, "report_ip", None) for node in site.nodes if node.url == n.url), None)
        # Only a report from the same link can inherit the last known readings.
        # A replacement owns the history but must establish its own live status.
        previous = {u.id: u for node in site.nodes if node.url == n.url for u in node.units}
        for item in link["units"]:
            u = poller.Unit(n, dict(id=item["central"], name=item["name"], model=item["model"]), not n.units)
            old = previous.get(u.id)
            if old:
                u.status, u.status_t, u.last_sync = old.status, old.status_t, old.last_sync
                u.reachable, u.error = old.reachable, old.error
            if readings and readings.get(item["id"]):
                u.status = readings[item["id"]]
                u.status["unit"] = dict(u.status.get("unit", {}), id=u.id)
                u.reachable, u.status_t, u.last_sync = True, link["last"], link["last"]
                u.error = None
            elif readings is not None:
                u.reachable, u.error = False, "Waiting for readings"
            n.units.append(u)
        with site.lock:
            prior = "paired:" + str(link.get("replace"))
            nodes = list(site.nodes)
            idx = next((i for i,x in enumerate(nodes) if x.url in (n.url, prior)),len(nodes))
            nodes[idx:idx+1] = [n]
            site.nodes = nodes

    def detach(self, p):
        site = self.pollers[p["site"]]
        with site.lock:
            site.nodes = [n for n in site.nodes if n.url != "paired:" + p["id"]]

    def site_emails(self, site):
        unique = {}
        for _, address in self.db.user_recipients(site):
            if channels.address(address):
                unique.setdefault(address.casefold(), address)
        return [unique[k] for k in sorted(unique)]

    def view(self, actor=None):
        links = []
        for p in self.peers():
            link = {k: p.get(k) for k in PUBLIC}
            link["management"] = bool(p.get("management"))
            if link["management"] and not p["bench"]:
                if self.local and p["status"] == "active":
                    user = self.db.user(uid=actor) if actor is not None else None
                    link["recipient_sync"] = dict(
                        addresses=p.get("mail_list", []), last=p.get("mail_at", 0),
                        problem=bool(p.get("mail_error")),
                        admin_bell=bool(user and self.db.alerts_on(actor, "local")),
                        admin_has_email=bool(user and channels.address(user["email"])),
                        include_admin=bool(self.db.q("SELECT 1 FROM hybrid_copies WHERE link=? AND user_id=?",
                                                     (p["id"],actor), one=True)))
                elif not self.local and p["site"] in self.pollers:
                    link["recipient_count"] = len(self.site_emails(p["site"]))
            if p["status"] == "pending" and p.get("replace"):
                link["upgrade" if p.get("upgrade") else "replacement"] = True
            if not self.local:
                link["alerts"] = p.get("local_alerts",False)
                link["replaceable"] = bool(p.get("approved") and not p.get("successor"))
            link["units"] = [{k: u.get(k) for k in ("id","name","central","minutes","events")} for u in p["units"]]
            if link["status"] == "pending" and p["expires"] < time.time():
                continue
            if link["status"] == "active" and time.time() - p["last"] > 60:
                link["problem"] = link["problem"] or "No recent contact"
            links.append(link)
        return dict(local=self.local, mode=self.mode(), links=links, version=self.version,
                    protected=bool(self.recovery and self.recovery.target.exists()),
                    sites=[dict(id=s, name=p.site.get("name",s)) for s,p in self.pollers.items()],
                    schedules=[dict(r) for r in self.db.q("SELECT * FROM schedule WHERE until>?",(time.time(),))],
                    changes=[dict(r) for r in self.db.q("SELECT ts, action FROM audit WHERE action LIKE 'fleet_%' "
                             "OR action IN ('shutdown_points_saved','setup_complete','unit_configuration_saved',"
                             "'pack_ratings_saved','calibration_save','calibration_clear','nut_password_reset','notification_changed') ORDER BY id DESC LIMIT 25")])

    def mode(self):
        if not self.local:
            return "central"
        return "hybrid" if any(p["status"] == "active" for p in self.peers()) else "standalone"

    def delegated(self):
        return self.local and 0 < self.handoff and 0 <= time.monotonic() - self.handoff < 60

    def can_alert(self, sid):
        try:
            return bool(channels.hook(self.data) or pushover.load(self.data) or
                        (mailer.load(self.data) and self.db.recipients(sid)))
        except Exception:
            return False

    def admin(self, b, session, lookups, actor=None):
        action = b["action"]
        if action == "view":
            return self.view(actor)
        if self.local and action == "include_admin":
            with self.guard, self.db.lock:
                p = self.get(b["id"])
                require(p["status"] == "active" and p.get("management") and not p["bench"]
                        and type(b.get("enabled")) is bool and actor is not None and self.db.is_global(actor))
                if b["enabled"]:
                    user = self.db.user(uid=actor)
                    require(not user["disabled"] and channels.address(user["email"]),
                            "Save your local email address in Account first.")
                    require(self.db.alerts_on(actor, "local"), "Turn on your local email bell under Site Access first.")
                    self.db.x("INSERT OR IGNORE INTO hybrid_copies VALUES(?,?)", (p["id"], actor))
                else:
                    self.db.x("DELETE FROM hybrid_copies WHERE link=? AND user_id=?", (p["id"], actor))
            return dict(ok=True)
        if action in ("schedule", "unschedule"):
            site = b["site"]
            require(site in self.pollers)
            if action == "schedule":
                start, end = b["start"], b["until"]
                require(time.time()-60 <= start < end <= start+86400 and type(b["test"]) is bool,
                        "Select a time window of up to 24 hours.")
                self.db.schedule(site,start,end,b["test"])
            else:
                self.db.schedule(site)
            return dict(ok=True)
        if self.local and action in ("key","enable","backup","review","restore"):
            try:
                result = self.recovery.request(session,b,lookups)
                if action in ("key", "backup"):
                    try:
                        result["download_host"] = download_host(socket.gethostname())
                    except OSError:
                        result["download_host"] = ""
                return result
            except history_backup.TooLarge:
                raise Invalid("Backup too large. The encrypted file limit is 32 MiB. No history was dropped.")
            except history_backup.LowSpace:
                raise Invalid("There is too little free space for this history. Free space before restoring.")
        if self.local:
            return self.local_admin(b)
        if action == "backup":
            return self.central_admin(b)  # independent read snapshot, no fleet lock
        with self.guard:
            if action == "approve":
                site = self.pollers[self.get(b["id"])["site"]]
                with site.lock:
                    return self.central_admin(b)
            return self.central_admin(b)

    @staticmethod
    def check_upgrade(prior):
        require(prior["status"] == "active" and not prior.get("management") and not prior.get("successor"),
                "Select an active read-only link.")

    def cancel_upgrades(self, old_id):
        # Only a same-Pi upgrade relies on the prior link staying active.
        for request in self.peers():
            if request["status"] == "pending" and request.get("upgrade") and request.get("replace") == old_id:
                request["status"] = "revoked"
                self.save(request)

    def central_admin(self, b):
        action = b["action"]
        now = time.time()
        if action == "invite":
            site, upgrade = b["site"], "upgrade" in b
            if upgrade:
                require(b["upgrade"] and "replace" not in b and "offline" not in b)
            old = b["upgrade"] if upgrade else b.get("replace")
            require(site in self.pollers)
            if old:
                prior = self.get(old)
                require(prior["site"] == site and prior.get("approved") and not prior.get("successor"))
                if upgrade:
                    self.check_upgrade(prior)
                else:
                    require(b.get("offline") is True)
            cert = ssl.PEM_cert_to_DER_cert((self.data/"certs"/"cert.pem").read_text(encoding="ascii"))
            token = secrets.token_urlsafe(32)
            self.invitations = {k:v for k,v in self.invitations.items() if v[0] > now}
            self.invitations[digest(token)] = (now+TTL,site,old,upgrade)
            return dict(invitation=hashlib.sha256(cert).hexdigest()+"."+token)
        p = self.get(b["id"])
        if action == "backup":
            with history_backup.snapshot_reader(self.db) as reader:
                state, archive = reader.execute("SELECT state,archive FROM fleet WHERE id=?", (p["id"],)).fetchone()
                snapshot = json.loads(state)
                revision = snapshot.get("archive_revision")
                if revision:
                    archive = "".join(r[0] for r in reader.execute(
                        "SELECT part FROM archive_parts WHERE link=? AND revision=? ORDER BY start",
                        (p["id"], revision)))
                    require(digest(archive) == revision, "The saved backup is incomplete.")
            require(archive, "There is no saved copy for this Pi.")
            return dict(backup=archive, download_host=download_host(snapshot.get("backup_host")))
        require(p["site"] in self.pollers)
        old = None
        if action == "approve":
            require(p["status"] == "pending" and p["expires"] > now and p["code"] == b["code"])
            site = self.pollers[p["site"]]
            require(all(n.units for n in site.nodes if not getattr(n,"paired",False)), "Check existing Pi inventories first.")
            used = {u.id.upper() for u in site.units if not getattr(u.node,"paired",False)}
            for other in self.peers():
                if other["site"] == p["site"] and other.get("approved") and not other.get("successor"):
                    if other["id"] == p["replace"]:
                        old = other
                    else:
                        require(not {v["identity"] for v in other["units"]}.intersection(u["identity"] for u in p["units"]),
                                "A device is already registered. Use Replace Pi.")
                        used.update(u["central"].upper() for u in other["units"])
            require(not p["replace"] or old, "That Pi was already replaced.")
            if p.get("upgrade"):
                self.check_upgrade(old)
                require(p.get("management"), "Update the Pi before upgrading the link.")
            prior = {u["id"]:u for u in old["units"]} if old else {}
            require(not old or set(prior) == {u["id"] for u in p["units"]}, "Restore the same units before replacing this Pi.")
            if old:
                require(old["feed"] == settings(b)["feed"] and old["bench"] == settings(b)["bench"],
                        "Keep the previous power feed and bench setting during replacement.")
            for u in p["units"]:
                uid = identifier(b["mapping"][u["id"]])
                key = poller.data_key(p["site"],uid)
                require(uid.upper() not in used, "That central ID is taken. Choose a different one.")
                used.add(uid.upper())
                if old:
                    previous = prior[u["id"]]
                    require(uid == previous["central"] and previous["identity"] == u["identity"],
                            "Replacement must keep the same devices and central IDs.")
                    for k in ("minutes","events","minute_seq","event_seq"):
                        u[k] = previous.get(k)
                    if p.get("upgrade"):
                        # Same local database. Keep source IDs, including events
                        # that share a timestamp or arrive after a clock correction.
                        u.update(self.cursors(old)[u["id"]])
                    else:
                        for k in ("minutes","events"):
                            u["floor_"+k] = previous[k] or ""
                else:
                    for table in ("sync","minutes","events","daily"):
                        require(not self.db.q(f"SELECT 1 FROM {table} WHERE site=? COLLATE NOCASE LIMIT 1",(key,)),
                                "That ID has history. Choose a different ID or replace the original Pi.")
                u["central"] = uid
            p.update(settings(b), status="active", last=0, approved=True)
            if old:
                old.update(status="revoked", successor=p["id"])
        elif action == "revoke":
            p.update(status="revoked")
        elif action == "preferences":
            require(p["status"] == "active")
            require(not any(x["status"] == "pending" and x.get("replace") == p["id"] and x["expires"] > now
                            for x in self.peers()), "Accept or reject the pending request before changing feed or bench settings.")
            require(not self.db.q("SELECT 1 FROM incidents WHERE site=? AND ended_t IS NULL",(p["site"],)),
                    "Resolve the active incident before changing feeds.")
            p.update(settings(b))
        else:
            raise Invalid("Unknown action.")
        with self.db.lock, self.db.c:
            if old:
                self.save(old)
            self.save(p)
            if old or action == "revoke":
                self.cancel_upgrades(old["id"] if old else p["id"])
        if action == "approve":
            site.reserved.update(u["central"].upper() for u in p["units"])
        if old and p["bench"]:
            self.detach(old)
        if p["status"] == "active":
            self.attach(p)
        else:
            self.detach(p)
        return dict(ok=True)

    def receive(self, body, *, report_ip=None):
        require(not self.local)
        now = time.time()
        with self.guard:
            if "invite" in body:
                invite = self.invitations.pop(digest(body["invite"]), None)
                require(invite and invite[0] > now)
                _, site, replace, upgrade = invite
                require(upgrade == ("upgrade" in body))
                units = []
                for item in nodehttp.clean(body["units"]):
                    uid = identifier(item["id"])
                    require(re.fullmatch("[0-9a-f]{64}",item["identity"]))
                    require(all(isinstance(item[k],str) and 0 < len(item[k]) <= 64 for k in ("name","model")))
                    units.append(dict(id=uid, name=item["name"], model=item["model"], identity=item["identity"],
                                      central=uid, minutes=None, events=None, minute_seq=0, event_seq=0,
                                      minutes_id=0, events_id=0))
                require(units and len({u["id"].upper() for u in units}) == len(units))
                require(len({u["identity"] for u in units}) == len(units))
                if replace:
                    previous = self.get(replace)
                    if upgrade:
                        self.check_upgrade(previous)
                        require(body["upgrade"] == replace and previous["site"] == site and
                                body.get("management_v") == 1 and
                                hmac.compare_digest(digest(body.get("previous_token", "")), previous["auth"]),
                                "Use this invitation on the already linked Pi.")
                    for u in units:
                        found = next((v for v in previous["units"] if v["identity"] == u["identity"]),None)
                        require(found and found["id"] == u["id"])
                        u["central"] = found["central"]
                require(re.fullmatch(r"[a-zA-Z0-9_-]{43}",body["token"]))
                p = dict(id=secrets.token_hex(12), auth=digest(body["token"]), site=site, units=units,
                         status="pending", expires=now+TTL, code=f"{secrets.randbelow(1000000):06d}",
                         replace=replace, upgrade=upgrade, last=0, backup=0, health=[], alerts=False, problem="",
                         bench=previous["bench"] if replace else False,feed=previous["feed"] if replace else "")
                if body.get("management_v") == 1:
                    p["management"] = secrets.token_hex(32)
                with self.db.lock,self.db.c:
                    self.save(p)
                return dict(id=p["id"],site=site,code=p["code"],management=p.get("management"))
            p = self.get(body["id"])
            require(hmac.compare_digest(digest(body["token"]),p["auth"]))
            if p["status"] == "pending" and (p["expires"] < now or body.get("disconnect") is True):
                self.db.x("DELETE FROM fleet WHERE id=?", (p["id"],))
                return dict(status="revoked")
            if p["status"] != "active":
                return dict(status=p["status"])
            if body.get("disconnect") is True:
                p["status"] = "revoked"
                with self.db.lock,self.db.c:
                    self.save(p)
                    self.cancel_upgrades(p["id"])
                self.detach(p)
                return dict(status="revoked")
            if "result" in body:
                require(self.dispatch.acknowledge(p, body["result"], body.get("signature")))
                return dict(status="active")
            if "samples" not in body:
                return dict(status="active", cursors=self.cursors(p), chunks=True)
            require(abs(now-body["sent"]) < 45 and body["sent"] > p.get("sent",0))
            managed = bool(p.get("management"))
            if managed:
                require(dispatch.check(p, "report", [body["nonce"], body["sent"], body["samples"]], body.get("signature")))
            samples = nodehttp.clean(body["samples"])
            readings, checks = {}, []
            for u in p["units"]:
                uid = u["id"]
                st = samples[uid]["status"]
                if st is not None:
                    require(st["unit"]["id"] == uid and st["capabilities"]["manual_ac"] is False)
                    require(isinstance(st["grid"],dict) and all(st.get(k) is None or isinstance(st[k],dict)
                            for k in ("power","shutdown","float","battery","outage","safety","plan","links")))
                    if managed:
                        protection = st.get("protection")
                        if protection is not None:
                            require(isinstance(protection, dict) and type(protection.get("manual")) is bool
                                    and type(protection.get("armed")) is bool
                                    and isinstance(protection.get("checks"), list))
                            st["capabilities"]["manual_ac"] = protection["manual"]
                        if st.get("ac_job") is not None:
                            st["ac_job"] = central_job(st["ac_job"], uid, u["central"])
                    else:
                        st.pop("ac_job",None)
                        st.pop("protection",None)
                    st.pop("ble_fields",None)
                    # An older paired node strips the list but supplies no total.
                    # Explicit null distinguishes this from a local empty list.
                    nut = (st.get("links") or {}).get("nut")
                    if isinstance(nut, dict):
                        nut["clients"] = {}
                        if type(nut.get("client_count")) is not int or nut["client_count"] < 0:
                            nut["client_count"] = None
                    checks.append(health(uid,st))
                    readings[uid] = st
            p.update(last=now, sent=body["sent"], health=checks, local_alerts=body.get("local_alerts") is True, version=nodehttp.clean(str(body["version"])[:64]),
                     problem="Monitoring data missing" if len(readings)!=len(p["units"]) else "",
                     alerts=self.can_alert(p["site"]) and not p["bench"])
            progress = update = None
            with self.db.lock, self.db.c:
                for u in p["units"]:
                    self.ingest(p["site"],u,samples[u["id"]])
                # Retire at most one superseded chunk per report, even when a
                # large snapshot has just been replaced by a small one.
                link = p["id"]
                current = p.get("archive_revision", "")
                active = self.uploads.get(link, ("",))[0]
                self.db.c.execute("DELETE FROM archive_parts WHERE rowid=(SELECT rowid FROM archive_parts "
                                  "WHERE link=? AND revision NOT IN (?,?) LIMIT 1)", (link,current,active))
                if body.get("archive") or body.get("part"):
                    # A failed archive must not veto fresh status or alert handoff.
                    self.db.c.execute("SAVEPOINT upload")
                    try:
                        progress, update = self.receive_archive(link, current, body)
                    except Exception:
                        self.db.c.execute("ROLLBACK TO upload")
                        progress = "failed"
                    self.db.c.execute("RELEASE upload")
                    if progress == "complete" and update:
                        p.update(backup=now, archive_revision=update[0], backup_host="")
                # Label the published copy, including older copies on the next
                # report from the same link. Never use the central server's name.
                if p.get("backup") and not p.get("backup_host"):
                    names = {download_host(st["pi"].get("host")) for st in readings.values()
                             if isinstance(st.get("pi"), dict)}
                    if len(names) == 1:
                        p["backup_host"] = names.pop()
                self.save(p)
            # Advance the incremental hash only after a successful SQLite commit.
            if update:
                if progress == "complete":
                    self.uploads.pop(link, None)
                else:
                    self.uploads[link] = update
            # Earlier one-shot installations also use the standard HTTPS port.
            self.attach(p, readings, report_ip if body.get("admin_port", 8443) == 8443 else None)
            reply = dict(status="active",cursors=self.cursors(p),alerts=p["alerts"] and bool(readings)
                        and len(checks)==len(p["units"]),backup=p["backup"],bench=p["bench"],feed=p["feed"],
                        chunks=True, progress=progress, **(self.dispatch.offer(p, body["nonce"]) if managed else {}))
            if managed and not p["bench"] and "mail_request" in body:
                nonce = body["nonce"]
                seen, request = body.get("mail_seen"), body["mail_request"]
                if (isinstance(seen, str) and isinstance(request, str) and request.isascii()
                        and dispatch.check(p, "mail_request", [nonce, seen], request)):
                    addresses = self.site_emails(p["site"])
                    extra = dict(mail_signature=dispatch.mac(p, "mail_list", [nonce, addresses]))
                    if seen != digest(dumps(addresses)):
                        extra["mail_list"] = addresses
                    # Never truncate a list or crowd out a pending control response.
                    if len(json.dumps(dict(reply, **extra)).encode()) <= MAX_REPORT:
                        reply.update(extra)
            return reply

    def receive_archive(self, link, current, body):
        """Validate each piece once. Publication switches a pointer, never copies the archive."""
        text = body.get("archive")
        if text:
            require(isinstance(text, str) and len(text) <= 512000)
            revision, start, size = digest(text), 0, len(text)
        else:
            part = body["part"]
            revision, start, size, text = (part[k] for k in ("revision", "start", "size", "text"))
            require(re.fullmatch("[0-9a-f]{64}", revision) and type(start) is int and type(size) is int
                    and 0 <= start < size <= history_backup.LIMIT and start % CHUNK == 0
                    and isinstance(text, str) and text.isascii() and len(text) == min(CHUNK, size-start))
        if revision == current:
            return "complete", None  # lost final acknowledgement, even after a restart
        if start:
            prior = self.uploads.get(link)
            if not prior or prior[:2] != (revision, size):
                return 0, None
            _, _, offset, checksum, tail = prior
            if start != offset:
                return offset, None
            checksum = checksum.copy()
        else:
            checksum, tail = hashlib.sha256(), ""
        checksum.update(text.encode())
        end = start + len(text)
        # The canonical envelope starts with data. Keep a short suffix across
        # boundaries for base64 padding and the fixed-length version and MAC.
        prefix = '{"data":"'
        segment = tail + text
        if not start:
            require(segment.startswith(prefix))
            segment = segment[len(prefix):]
        if end < size:
            trim = max(0, (len(segment) - 128) // 4 * 4)
            require(re.fullmatch("[A-Za-z0-9+/]*", segment[:trim]))
            tail = segment[trim:]
        else:
            require(checksum.hexdigest() == revision)
            envelope = json.loads(prefix + segment)
            require(set(envelope) == {"format","data","tag"} and envelope["format"] == "pnut-settings-1"
                    and re.fullmatch("[a-f0-9]{64}", envelope["tag"])
                    and len(envelope["data"]) % 4 == 0
                    and re.fullmatch("[A-Za-z0-9+/]+={0,2}", envelope["data"]))
            self.db.c.execute("UPDATE fleet SET archive=NULL WHERE id=? AND archive IS NOT NULL", (link,))
        self.db.c.execute("INSERT OR REPLACE INTO archive_parts VALUES(?,?,?,?)", (link,revision,start,text))
        return ("complete" if end == size else end), (revision,size,end,checksum,tail)

    @staticmethod
    def cursors(p):
        # Only the fixed replacement boundary is safe to skip. A running
        # timestamp maximum would lose new IDs when the local clock steps back.
        fields = ("minutes_id","events_id","minutes","events","floor_minutes","floor_events")
        return {u["id"]:{k:u[k] for k in fields if k in u} for u in p["units"]}

    def ingest(self,site,u,sample):
        key = poller.data_key(site,u["central"])
        detail_days = self.pollers[site].cfg.get("detail_days", 30)
        # A day that straddles the pruning cutoff can also lack older minutes.
        first_complete_day = (datetime.now() - timedelta(days=detail_days)).date() + timedelta(days=1)
        for table,seq in (("minutes","minute_seq"),("events","event_seq")):
            cursor = table+"_id"
            for row in sample[table]:
                source = row["node_id"]
                require(type(source) is int and source > 0)
                if source <= u[cursor]:
                    continue
                stamp = row["ts"]
                observed = datetime.fromisoformat(stamp)
                require(observed.tzinfo is None, "Use local monitoring timestamps without a UTC offset.")
                # A replacement's counter starts over. Ignore overlaps with the previous generation only.
                u[cursor] = source
                if stamp <= u.get("floor_"+table,""):
                    continue
                u[seq] += 1
                values = [key,u[seq],stamp]
                if table == "minutes":
                    require(isinstance(row["data"],dict))
                    self.db.c.execute("INSERT INTO minutes VALUES(?,?,?,?)", (*values,dumps(row["data"])))
                    # An earlier partial day may already have rolled up during backfill.
                    if observed.date() >= first_complete_day:
                        self.db.c.execute("DELETE FROM daily WHERE site=? AND day=?", (key, stamp[:10]))
                else:
                    require(isinstance(row["detail"],dict) and isinstance(row["type"],str))
                    self.db.c.execute("INSERT INTO events VALUES(?,?,?,?,?)", (*values,row["type"],dumps(row["detail"])))
                    if row["type"] == "grid_back":
                        self.db.mark_test(key,u[seq],stamp,row["detail"])
                        self.db.recount_outages(key,u[seq],commit=False)
                u[table] = max(stamp,u[table] or "")
        self.db.c.execute("INSERT INTO sync(site,minutes_id,events_id) VALUES(?,?,?) ON CONFLICT(site) DO UPDATE SET "
                          "minutes_id=excluded.minutes_id, events_id=excluded.events_id", (key,u["minute_seq"],u["event_seq"]))

    def local_admin(self,b):
        require(self.recovery.folder.is_dir(),"Finish local setup first.")
        action = b["action"]
        if action != "unlink":
            require(b.get("mode") in ("managed","hybrid"))
        if action == "join":
            require(not any(x["status"]=="pending" and x["expires"]>time.time() for x in self.peers()),
                    "A connection is awaiting approval.")
            import recovery
            pin,secret = b["invitation"].strip().split(".")
            require(re.fullmatch("[0-9a-f]{64}",pin) and re.fullmatch("[a-zA-Z0-9_-]{43}",secret))
            snap = recovery.snapshot(self.recovery.folder)
            inventory = [dict(id=u["id"],name=a["name"],model=u["model"],
                              identity=digest("pnut-id:"+u["device_key"]))
                         for u,a in zip(snap["units"],snap["identity"]["units"])]
            proof = {}
            if "upgrade" in b:
                # Never send the old reporting token to an address or certificate
                # supplied by the new invitation or the browser.
                require("address" not in b)
                current = self.get(b["upgrade"])
                self.check_upgrade(current)
                require(hmac.compare_digest(pin, current["pin"]), "Use the current dashboard's invitation.")
                address = current["address"]
                proof = dict(upgrade=current["id"], previous_token=current["token"])
            else:
                address = b["address"]
            p = dict(address=address,pin=pin,token=secrets.token_urlsafe(32),mode="hybrid",
                     units=inventory,status="pending",last=0,backup=0,expires=time.time()+TTL,health=[],
                     problem="",version="",alerts=False,feed="",bench=False)
            result = send(p,dict(invite=secret,token=p["token"],units=inventory,management_v=1,**proof))
            require(re.fullmatch("[0-9a-f]{24}",result["id"]))
            p["id"] = result["id"]
            try:
                require(re.fullmatch("[0-9a-f]{64}",result.get("management") or ""),
                        "Update the central dashboard before pairing. Management support is required.")
                require(re.fullmatch("[0-9]{6}",result["code"]))
                p.update(management=result["management"],site=nodehttp.clean(result["site"]),code=result["code"])
                with self.guard,self.db.lock,self.db.c:
                    if proof:
                        self.check_upgrade(self.get(current["id"]))
                        require(p["site"] == current["site"])
                        p.update(upgrade=True, replace=current["id"])
                    require(not any(x["status"]=="pending" and x["expires"]>time.time() for x in self.peers()),
                            "A connection is awaiting approval.")
                    self.db.c.execute("DELETE FROM fleet WHERE json_extract(state,'$.status')!='active'")
                    self.save(p)
            except Exception:
                self.disconnect(p)
                raise
            return dict(code=p["code"],site=p["site"])
        if action == "unlink":
            with self.guard,self.db.lock,self.db.c:
                previous = self.peers()
                self.db.c.execute("DELETE FROM fleet")
                self.db.c.execute("DELETE FROM hybrid_copies")
                self.handoff = 0
            for peer in previous:
                self.disconnect(peer)
            return dict(ok=True)
        with self.guard,self.db.lock,self.db.c:
            if action == "mode":
                for p in self.peers():
                    p["mode"] = "hybrid"
                    self.save(p)
            else:
                raise Invalid("Unknown action.")
        return dict(ok=True)

    @staticmethod
    def disconnect(peer):
        try:
            send(peer,dict(id=peer["id"],token=peer["token"],disconnect=True))
        except Exception:
            pass  # local revocation must work even if the central dashboard is down

    def rows(self, uid, table, since, floor, budget, remaining):
        key = poller.data_key("local",uid)
        items = []
        for r in self.db.q(f"SELECT * FROM {table} WHERE site=? AND node_id>? AND ts>? ORDER BY node_id LIMIT 120",
                           (key,since,floor)):
            row = dict(r)
            del row["site"]
            field = "data" if table=="minutes" else "detail"
            row[field] = json.loads(row[field])
            size = len(dumps(row))+1
            if size > remaining or (items and size > budget):
                break
            items.append(row)
            budget -= size
            remaining -= size
        return items, remaining

    def publish(self,p):
        header = dict(id=p["id"],token=p["token"])
        if p["status"] == "pending":
            reply = send(p,header)
            if reply["status"] != "active":
                p["status"] = reply["status"]
                return
            for u in p["units"]:
                u.update(reply["cursors"][u["id"]])
                for table in ("minutes","events"):
                    # Older central versions return only the initial watermark.
                    if u[table+"_id"] == 0 and u.get(table):
                        u.setdefault("floor_"+table, u[table])
            p["chunks"] = reply.get("chunks") is True
        now = time.time()
        samples = {}
        # Rotate first place so a large row can borrow more than one unit's
        # share without starving another unit or exceeding the report limit.
        remaining = dict(minutes=480000, events=480000)
        units = p["units"]
        budget = 480000//len(units)
        first = p.get("first_unit", 0)
        for u in units[first:] + units[:first]:
            uid = u["id"]
            unit = self.pollers["local"].unit(uid)
            samples[uid] = dict(status=live(unit,now) if unit else None)
            if p.get("management") and samples[uid]["status"]:
                for key in ("protection", "ac_job"):
                    samples[uid]["status"][key] = unit.status.get(key)
            for table in remaining:
                samples[uid][table], remaining[table] = self.rows(
                    uid, table, u[table+"_id"], u.get("floor_"+table,""), budget, remaining[table])
        p["first_unit"] = (first+1) % len(units)
        if p["status"] == "pending" and not all(s["status"] for s in samples.values()):
            p["problem"] = "Waiting for fresh readings"
            return
        problem = ""
        archive = part = None
        try:
            archive, revision = self.recovery.automatic()
            if archive and revision == p.get("saved") and now-p["backup"]<86400:
                archive = None
            if archive and len(archive) > CHUNK:
                if p.get("chunks"):
                    start = p.get("offset", 0) if p.get("upload") == revision else 0
                    part = dict(revision=revision, start=start, size=len(archive), text=archive[start:start+CHUNK])
                else:
                    problem = "Update the central dashboard to receive larger backups."
                archive = None
        except history_backup.TooLarge:
            archive = None
            problem = "Backup too large (32 MiB encrypted limit). Automatic retry in 24 hours."
        except Exception:
            archive = None
            problem = "Backup unavailable"
        nonce = secrets.token_hex(16)
        if p.get("management"):
            header.update(nonce=nonce, signature=dispatch.mac(p, "report", [nonce, now, samples]))
            header["mail_seen"] = digest(dumps(p["mail_list"])) if "mail_list" in p else ""
            header["mail_request"] = dispatch.mac(p, "mail_request", [nonce, header["mail_seen"]])
        started = time.monotonic()
        reply = send(p,dict(header,samples=samples,sent=now,version=self.version,archive=archive,part=part,
                            admin_port=self.https_port, local_alerts=self.can_alert("local")))
        if reply["status"] == "revoked":
            p.update(status="revoked",problem="Link revoked")
            return
        require(reply["status"] == "active")
        if "command" in reply:
            with self.guard:
                current = self.get(p["id"])
                require(current["status"] == "active" and not reply["bench"] and self.execute_local)
                try:
                    result = dispatch.execute(current, reply, nonce, self.execute_local, started)
                except dispatch.Unavailable:
                    result = None
            if result:
                send(p,dict(id=p["id"],token=p["token"],result=result,signature=dispatch.mac(p,"result",result)))
        for u in p["units"]:
            u.update(reply["cursors"][u["id"]])
        p.update(last=now,status="active",alerts=reply["alerts"] is True,backup=reply["backup"],
                 feed=reply["feed"],bench=reply["bench"],problem=problem)
        if p.get("management") and not p["bench"]:
            addresses = reply.get("mail_list", p.get("mail_list"))
            tag = reply.get("mail_signature")
            if (isinstance(addresses, list) and all(map(channels.address, addresses))
                    and isinstance(tag, str) and tag.isascii()
                    and dispatch.check(p, "mail_list", [nonce, addresses], tag)):
                p.update(mail_list=addresses, mail_at=now, mail_error=False)
            else:
                p["mail_error"] = True
        p["chunks"] = reply.get("chunks") is True
        progress = reply.get("progress")
        if part and type(progress) is int and 0 <= progress < part["size"] and progress % CHUNK == 0:
            p.update(upload=revision, offset=progress)
        elif archive or part:
            p.update(upload=None, offset=0)
            if progress == "complete" or (archive and not p["chunks"]):
                p["saved"] = revision
            else:
                p["problem"] = "Backup unavailable"

    def step(self):
        for p in self.peers():
            if p["status"] == "revoked":
                continue
            if not self.local:
                if p["status"] == "active" and p["site"] in self.pollers:
                    cfg = self.pollers[p["site"]].cfg
                    for u in p["units"]:
                        with self.guard:
                            self.db.rollup(poller.data_key(p["site"],u["central"]),cfg["detail_days"],cfg["summary_days"])
                continue
            if p["status"] == "pending" and p["expires"] <= time.time():
                with self.guard:
                    self.db.x("DELETE FROM fleet WHERE id=?", (p["id"],))
                continue
            try:
                self.publish(p)
                answered = True
            except Exception as e:
                answered = False
                p["problem"] = str(e) if isinstance(e,Invalid) else "No connection. Check address, clock and access."
                p["alerts"] = False
            retired = []
            with self.guard,self.db.lock,self.db.c:
                current = next((x for x in self.peers() if x["id"]==p["id"]),None)
                if not current:
                    continue
                p["mode"] = current["mode"]
                if p["status"] == "active":
                    retired = [x for x in self.peers() if x["id"] != p["id"] and x["status"] == "active"]
                    self.db.c.execute("DELETE FROM fleet WHERE id<>? AND json_extract(state,'$.status') IN ('active','revoked')",(p["id"],))
                    self.db.c.execute("DELETE FROM hybrid_copies WHERE link<>?", (p["id"],))
                    if p["alerts"]:
                        self.handoff = time.monotonic()
                    elif answered:  # An explicit decline overrides the lease even if the backup failed.
                        self.handoff = 0
                elif p["status"] == "revoked" and current["status"] == "active":
                    self.handoff = 0
                if p["status"] != "active" or p["bench"] or not p.get("management"):
                    for field in ("mail_list", "mail_at", "mail_error"):
                        p.pop(field, None)
                    self.db.c.execute("DELETE FROM hybrid_copies WHERE link=?", (p["id"],))
                self.save(p)
            for peer in retired:
                self.disconnect(peer)

    def run(self):
        while not self.stop.is_set():
            try:
                self.step()
            except Exception:
                pass  # keep monitoring, local alert handoff expires independently
            self.stop.wait(5 if self.local else 300)
