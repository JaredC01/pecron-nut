"""User admin from the command line (passwords are typed at a hidden prompt).

  python manage.py add-user <name> [--admin] [--email <address>]   --admin = Pi admin on this Pi or Global admin on this central dashboard
  python manage.py set-email <name> <address|none>   address for alert emails
  python manage.py set-global <name> <on|off>    same role as --admin, on this installation only
  python manage.py set-role <name> <site> <viewer|operator|admin|none>
  python manage.py passwd <name>                 also signs that user out everywhere
  python manage.py reset-2fa <name>              removes 2FA (lost phone and codes); they set it up again
  python manage.py signout <name>                ends all of that user's sessions
  python manage.py list
  python manage.py mail-setup                    Microsoft Graph email: IDs, sender, secret (hidden), then a test
  python manage.py mail-test <address>           send a test email
  python manage.py mail-show                     show the email settings (never the secret)
  python manage.py pushover-setup                Pushover app token and delivery group key (both hidden), then a test
  python manage.py pushover-test                 send a test push to the delivery group
  python manage.py pushover-show                 show whether Pushover is set up (never the keys)
  python manage.py node-key <site>               enter each of the site's Pi control keys (hidden), then check them
  python manage.py node-key-show                 which Pis have a control key (never the keys)
  python manage.py trust-node <site>             show each of the site's Pi certificates; pin a new one after checking it
In Docker:  docker exec -it pecron-dashboard python manage.py add-user <name> --admin
"""

import getpass
import json
import os
import sys
import time
from pathlib import Path

import re

import control
import nodehttp
import mailer
import pushover
import simpleconf
from db import DB, ROLES

DATA = Path(os.environ.get("PNUT_DATA", "/data"))


EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


def ask_pw():
    while True:
        a = getpass.getpass("Password (10+ characters): ")
        if len(a) < 10:
            print("Too short.")
            continue
        if a != getpass.getpass("Again: "):
            print("They don't match.")
            continue
        return a


def main(argv):
    if not argv:
        print(__doc__)
        return 1
    db = DB(str(DATA / "dashboard.db"))
    cfg = simpleconf.load(DATA / "config.ini")
    sites = cfg["sites"]
    admin_role = "Pi admin" if cfg.get("standalone") == "yes" else "Global admin"
    db.site_ids = [s["id"] for s in sites]
    # every node request from here checks the saved certificate pins, like the server (Astra round 3 H-H)
    nodehttp.PINS = nodehttp.audited_pins(DATA, db, sites, "cli")
    cmd = argv[0]
    if cmd == "add-user" and len(argv) >= 2:
        if db.user(username=argv[1]):
            print("That user exists.")
            return 1
        email = argv[argv.index("--email") + 1] if "--email" in argv and argv.index("--email") + 1 < len(argv) else None
        if email and not EMAIL_RE.fullmatch(email):
            print("That email address doesn't look right.")
            return 1
        uid = db.add_user(argv[1], ask_pw())
        if email:
            db.set_email(uid, email)
        if "--admin" in argv:
            db.set_global(uid, True)
        db.audit("cli", "user_added", None, {"user": argv[1], "global_admin": "--admin" in argv})
        print(f"Added {argv[1]}." + (f" {admin_role} (set up 2FA at first sign-in)." if "--admin" in argv else " No site roles yet."))
    elif cmd == "set-global" and len(argv) == 3 and argv[2] in ("on", "off"):
        u = db.user(username=argv[1])
        if not u:
            print("Unknown user.")
            return 1
        db.set_global(u["id"], argv[2] == "on")
        db.audit("cli", "user_changed", None, {"user": argv[1], "global_admin": argv[2] == "on"})
        print(f"{argv[1]}: {admin_role} {argv[2]}.")
    elif cmd == "set-email" and len(argv) == 3:
        u = db.user(username=argv[1])
        email = None if argv[2].lower() == "none" else argv[2]
        if not u or (email and (len(email) > 254 or not EMAIL_RE.fullmatch(email))):
            print("Unknown user, or that email address doesn't look right.")
            return 1
        db.set_email(u["id"], email)
        db.audit("cli", "user_changed", None, {"user": argv[1], "email": email})
        print("Done.")
    elif cmd == "set-role" and len(argv) == 4:
        u = db.user(username=argv[1])
        if not u or argv[3] not in ROLES + ("none",):
            print("Unknown user or role.")
            return 1
        db.set_role(u["id"], argv[2], argv[3])
        db.audit("cli", "user_changed", argv[2], {"user": argv[1], "role": argv[3]})
        print("Done.")
    elif cmd == "passwd" and len(argv) == 2:
        u = db.user(username=argv[1])
        if not u:
            print("Unknown user.")
            return 1
        db.set_pw(u["id"], ask_pw())
        db.audit("cli", "user_changed", None, {"user": argv[1], "password_reset": True})
        print("Password changed; that user's sessions were signed out.")
    elif cmd in ("reset-2fa", "signout") and len(argv) == 2:
        u = db.user(username=argv[1])
        if not u:
            print("Unknown user.")
            return 1
        if cmd == "reset-2fa":
            db.disable_totp(u["id"])
        n = db.end_sessions(u["id"])
        db.audit("cli", "user_changed", None, {"user": argv[1], "2fa_reset": cmd == "reset-2fa", "sessions_ended": n})
        print(("2FA removed. " if cmd == "reset-2fa" else "") + f"{n} session(s) ended.")
    elif cmd == "mail-setup":
        old = mailer.load(DATA) or {}
        if old.get("provider") == "smtp":
            old = {}
        print("Microsoft Graph email. Press Enter to keep a value shown in [brackets].")
        cfg = {}
        for k, label in (("tenant_id", "Directory (tenant) ID"), ("client_id", "Application (client) ID"),
                         ("sender", "Sender mailbox (e.g. ups-alerts@yourdomain)")):
            v = input(f"{label}{' [' + old[k] + ']' if old.get(k) else ''}: ").strip()
            cfg[k] = v or old.get(k, "")
        v = getpass.getpass("Client secret VALUE (hidden; Enter keeps the saved one): ").strip()
        cfg["secret"] = v or old.get("secret", "")
        while True:
            e = input(f"Client secret expires (YYYY-MM-DD, shown in Entra next to the secret){' [' + old['secret_expires'] + ']' if old.get('secret_expires') else ''}: ").strip()
            e = e or old.get("secret_expires", "")
            if not e or re.fullmatch(r"\d{4}-\d{2}-\d{2}", e):
                break
            print("Use the form 2028-06-14 (or press Enter to skip).")
        if not all(cfg.values()):
            print("Missing a value; nothing saved.")
            return 1
        if e:
            cfg["secret_expires"] = e
        mailer.save(DATA, cfg)
        db.audit("cli", "mail_settings_changed", None, {"sender": cfg["sender"], "secret_changed": bool(v)})
        print("Saved.")
        to = input("Send a test email to (Enter to skip): ").strip()
        if to:
            return main(["mail-test", to])
    elif cmd == "mail-test" and len(argv) == 2:
        try:
            mailer.send(mailer.load(DATA), argv[1], "UPS alerts: test email",
                        "This is a test from the UPS dashboard. If you can read it, email alerts work.")
        except mailer.MailError as e:
            print("FAILED:", e)
            return 1
        db.audit("cli", "mail_test", None, {"to": argv[1]})
        print(f"Sent to {argv[1]}.")
    elif cmd == "mail-show":
        cfg = mailer.load(DATA)
        print(json.dumps(mailer.summary(cfg), indent=2) if cfg else "Email is not set up.")
    elif cmd == "pushover-setup":
        old = pushover.load(DATA) or {}
        print("Pushover. Both values are typed hidden; press Enter to keep a saved one.")
        cfg = {}
        for k, label in (("token", "Application API token (pushover.net > your app, 'UPS Alerts')"),
                         ("group", "Delivery group key (pushover.net > your group)")):
            v = getpass.getpass(f"{label}{' [saved]' if old.get(k) else ''}: ").strip()
            cfg[k] = v or old.get(k, "")
        if not all(cfg.values()):
            print("Missing a value; nothing saved.")
            return 1
        try:
            n = pushover.validate(cfg)
        except pushover.PushError as e:
            print("Pushover didn't accept these:", e)
            print("Nothing saved.")
            return 1
        if db.pushover_in_use(time.time()):
            print("Wait for outstanding Pushover repeats to stop before changing delivery.")
            return 1
        pushover.save(DATA, cfg)
        db.audit("cli", "pushover_settings_changed", None, {"group": pushover.short(cfg["group"])})
        print("Saved." + (f" The delivery group has {n} member(s)." if n is not None else ""))
        if input("Send a test push to the group now? [y/N]: ").strip().lower() == "y":
            return main(["pushover-test"])
    elif cmd == "pushover-test":
        try:
            pushover.send(pushover.load(DATA), "UPS alerts: test", "This is a test from the UPS dashboard. If you can read it, Pushover alerts work.")
        except pushover.PushError as e:
            print("FAILED:", e)
            return 1
        db.audit("cli", "pushover_test", None, None)
        print("Sent to the delivery group.")
    elif cmd == "pushover-show":
        cfg = pushover.load(DATA)
        print(json.dumps(pushover.summary(cfg), indent=2) if cfg else "Pushover is not set up.")
    elif cmd == "node-key" and len(argv) == 2:
        site = next((s for s in simpleconf.load(DATA / "config.ini")["sites"] if s["id"] == argv[1]), None)
        if not site:
            print("Unknown site. Sites:", ", ".join(db.site_ids))
            return 1
        print("Power actions are signed with each Pi's own control key. On the Pi, run:")
        print("    sudo cat /var/lib/pecron-node/control.key")
        print("and paste it below (hidden). Enter keeps a saved key; '-' removes it.")
        for url in site["node_urls"]:
            saved = control.has_key(DATA, url)
            v = getpass.getpass(f"Key for {url}{' [saved]' if saved else ''}: ").strip()
            if v == "-":
                control.save_key(DATA, url, None)
                db.audit("cli", "node_key_changed", site["id"], {"node": url, "removed": True})
                print("  removed.")
                continue
            if not v and not saved:
                print("  skipped.")
                continue
            try:
                r = control.send(DATA, url, {"action": "ping"}, key=v or None)
            except control.ControlError as e:
                print("  NOT accepted:", e, "- nothing saved for this Pi." if v else "")
                continue
            if v:
                control.save_key(DATA, url, v)
                db.audit("cli", "node_key_changed", site["id"], {"node": url})
            print(f"  OK: the Pi accepted it (units {', '.join(r.get('units') or [])}).")
    elif cmd == "node-key-show":
        for s in simpleconf.load(DATA / "config.ini")["sites"]:
            for url in s["node_urls"]:
                print(f"{s['id']:16} {url:40} {'key saved' if control.has_key(DATA, url) else 'NO KEY'}")
    elif cmd == "trust-node" and len(argv) == 2:
        site = next((s for s in simpleconf.load(DATA / "config.ini")["sites"] if s["id"] == argv[1]), None)
        if not site:
            print("Unknown site. Sites:", ", ".join(db.site_ids))
            return 1
        pins = nodehttp.PINS
        if pins.broken:
            print("The pin file is damaged:", pins.broken)
            print("Trusting a node here rewrites it with only the nodes you confirm now.")
        print("Compare with the Pi's own certificate. On the Pi, run:")
        print("    openssl x509 -in /var/lib/pecron-node/tls/cert.pem -noout -fingerprint -sha256")
        for url in site["node_urls"]:
            hp = nodehttp.hostport(url)
            if not url.startswith("https://"):
                print(f"{url}: not an https:// address, nothing to pin")
                continue
            try:
                fp = nodehttp.peer_fp(url)
            except OSError as e:
                print(f"{url}: can't connect ({e})")
                continue
            old = (pins.d.get(hp) or {}).get("fp")
            print(f"{url}\n  now:    {nodehttp.fp_colons(fp)}\n  pinned: {nodehttp.fp_colons(old) if old else '(none yet)'}")
            if old == fp:
                print("  matches, nothing to do.")
                continue
            if input(f"  Type the last 4 characters of the new one to trust it ({'replaces the pin' if old else 'first pin'}): ").replace(":", "").strip().upper() != fp[-4:].upper():
                print("  not changed.")
                continue
            pins.trust(hp, fp)
            db.audit("cli", "node_cert_trusted", site["id"], {"node": hp, "sha256": nodehttp.fp_colons(fp),
                                                              "was": nodehttp.fp_colons(old) if old else None})
            print("  trusted.")
    elif cmd == "list":
        for u in db.users():
            print(f"{u['username']:20} {u['email'] or '(no email)':30} {'disabled ' if u['disabled'] else ''}{admin_role + ' ' if u['global_admin'] else ''}{'2fa ' if u['twofa'] else ''}{u['roles']}")
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
