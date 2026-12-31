#!/bin/bash
# Fresh Raspberry Pi OS Lite only. Run from a trusted release with sudo bash install.sh.
set -euo pipefail
set +x
umask 022
cd -- "$(dirname -- "$0")"
app=/opt/pecron-nut
data=/var/lib/pecron-nut
user=pecron-nut
units=/etc/systemd/system
die() { echo "$*" >&2; exit 1; }
[[ $EUID == 0 && -t 1 ]] && (: <>/dev/tty) 2>/dev/null ||
    die "Use sudo bash install.sh in an interactive terminal."
[[ -f node/main.py && -f dashboard/app/setup.html ]] || die "Use the complete release directory."
[[ $(dpkg --print-architecture) == arm64 && -d /run/systemd/system ]] ||
    die "Use Raspberry Pi OS Lite 64-bit with systemd."
python3 -c 'import sys; sys.exit(sys.version_info < (3,11))' || die "Python 3.11+ required."
for path in "$app" "$data" "$units"/pecron-{node.service,node.path,local.service,epaper.service,epaper.path,spi.service}; do
    [[ ! -e $path && ! -L $path ]] || die "Existing installation detected. No files replaced."
done
if id "$user" >/dev/null 2>&1 || systemctl cat pecron-node.service >/dev/null 2>&1; then
    die "Existing account or service detected. Use a fresh installation."
fi
for service in pecron-epaper.service pecron-epaper.path pecron-spi.service; do
    if systemctl cat "$service" >/dev/null 2>&1; then die "Existing display installation detected."; fi
done
for source in epaper/{dash,epaperd,panel,standalone}.py epaper/fonts/DejaVuSans{,Mono}{,-Bold}.ttf; do
    [[ -f $source ]] || die "Incomplete release. Missing display files."
done
address=$(ip -4 -o addr show scope global | awk 'NR==1 {split($4,a,"/"); print a[1]}')
[[ -n $address ]] || die "Connect the Pi to your LAN first."
if ss -H -ltn '( sport = :8080 or sport = :8443 or sport = :3493 )' | grep -q .; then
    die "A required port is in use."
fi
cat <<'NOTICE'
PECRON NUT INSTALLER
Fresh Raspberry Pi OS Lite, 64-bit

BEFORE YOU START
  Bluetooth   Required. The installer unblocks and powers on the adapter.
  SPI         Enabled for the optional e-paper display.
  I2C         Enabled for accessories such as a future UPS HAT.
  Reboot      Needed to finish. Retyping the temporary password at the
              end reboots this Pi immediately and disconnects SSH.

  These settings can persist across reboots. No units are paired or changed.
  Keep this terminal open. You will need to save a password at the end.

[1/5] Installing system packages
      This can take several minutes.
NOTICE
apt-get update
apt-get install -y --no-install-recommends ca-certificates git bluez rfkill openssl python3-venv \
    python3-pil python3-spidev python3-lgpio raspi-config
command -v gatttool >/dev/null || die "This BlueZ package lacks gatttool."
[[ -x /usr/bin/raspi-config ]] || die "SPI and I2C setup tool unavailable."
for group in spi gpio; do getent group "$group" >/dev/null || die "Missing Pi hardware group."; done
echo "      OK  System packages installed"
echo
echo "[2/5] Checking the Bluetooth radio"
# Do this before creating the account or files so a failed check is retryable.
# Replacement setup can skip discovery and go straight to the monitoring service.
systemctl start bluetooth.service || die "Bluetooth could not start. Check the Pi's Bluetooth hardware and retry."
python3 -I -B - <<'RADIO'
from pathlib import Path
import subprocess
import time


def prepare_radio(root):
    adapter = ("org.bluez", "/org/bluez/hci0", "org.bluez.Adapter1", "Powered")
    deadline = time.monotonic() + 30
    problem = "The default Bluetooth adapter is unavailable."
    while time.monotonic() < deadline:
        try:
            # Limit changes to the controller used by gatttool. Never unblock Wi-Fi.
            blocked = False
            for entry in root.glob("rfkill[0-9]*"):
                if ((entry / "type").read_text().strip() != "bluetooth" or
                        (entry / "name").read_text().strip() != "hci0"):
                    continue
                if (entry / "hard").read_text().strip() == "1":
                    raise SystemExit("Bluetooth is hardware-blocked. Clear the hardware block and rerun the installer.")
                if (entry / "soft").read_text().strip() == "1":
                    subprocess.run(["rfkill", "unblock", str(int(entry.name[6:]))],
                                   check=True, capture_output=True, timeout=3)
                    blocked = True
            if blocked:
                problem = "Bluetooth is still software-blocked."
                time.sleep(1)
                continue
            # BlueZ can register the controller after the daemon starts. Always
            # read back its actual state, even if the power request succeeded.
            state = subprocess.run(["busctl", "--system", "get-property", *adapter],
                                   check=True, capture_output=True, text=True, timeout=3)
            if state.stdout.strip() == "b true":
                return
            problem = "The default Bluetooth adapter did not power on."
            if state.stdout.strip() == "b false":
                subprocess.run(["busctl", "--system", "set-property", *adapter, "b", "true"],
                               check=True, capture_output=True, timeout=3)
        except (OSError, subprocess.SubprocessError):
            problem = "Bluetooth could not be enabled or verified."
        time.sleep(1)
    raise SystemExit(problem + " Check Bluetooth on this Pi and rerun the installer.")


prepare_radio(Path("/sys/class/rfkill"))
print("      OK  Bluetooth is on. Units are checked later, in setup.")
RADIO
echo
echo "[3/5] Enabling SPI and I2C"
/usr/bin/raspi-config nonint do_spi 0 || die "Could not enable SPI. Check the Pi boot configuration and retry."
/usr/bin/raspi-config nonint do_i2c 0 || die "Could not enable I2C. Check the Pi boot configuration and retry."
echo "      OK  SPI and I2C configured"
for device in /dev/spidev0.0 /dev/i2c-1; do
    if [[ ! -c $device ]]; then
        echo "      $device is unavailable. Check again after reboot."
    fi
done
echo
echo "[4/5] Installing the app and Python packages"
echo "      This can take several minutes."
useradd --system --user-group --no-create-home --home-dir "$data" --shell /usr/sbin/nologin "$user"
install -d -m 0700 -o "$user" -g "$user" "$data"
install -d -m 0755 "$app"/{node/static,node/epaper/fonts,dashboard/app/static}
install -m 0644 epaper/{dash,epaperd,panel,standalone}.py "$app/node/epaper"
install -m 0644 epaper/fonts/{DejaVuSans.ttf,DejaVuSans-Bold.ttf,DejaVuSansMono.ttf,DejaVuSansMono-Bold.ttf} "$app/node/epaper/fonts"
install -m 0644 node/{acjob,ble_switches,ble_verify,charge,epaper_view,history_windows,main,nutd,powerstate,practice,protection,readers,shutdown,spreadstats,stamp,standalone_admin,state,store,unit_identity,units,web}.py "$app/node"
install -m 0644 node/static/{app.css,app.js,battery-data.js,battery.js,control.js,favicon.png,icon.png,index.html,units.js} "$app/node/static"
install -m 0644 dashboard/app/{alerts,channels,control,db,dispatch,fleet,guest,history_backup,recovery,mailer,manage,nodehttp,poller,provision,pushover,server,simpleconf,totp,tsinfo}.py dashboard/app/setup.html "$app/dashboard/app"
install -m 0644 dashboard/app/static/{account.html,admin.html,alerts.js,fleet.js,guest.html,favicon.png,icon.png,login.html,notifications.js,protection.js,qrcode.js,sessions.js,shell.js} "$app/dashboard/app/static"
cd "$app"
install -d -o "$user" -g "$user" venv
runuser -u "$user" -- python3 -m venv venv
# pecron-monitor v0.8.9 (MIT). Installed separately, with its original metadata.
runuser -u "$user" -- venv/bin/python -m pip install --no-cache-dir pyserial==3.5 \
    'pecron-monitor[ble] @ git+https://github.com/attractify-logan/pecron-monitor.git@9d31a5e4a647b9c2db1c9073bebd55b2ac2a195a'
chown -R root:root "$app/venv"
# Share only the OS Pillow package with the isolated renderer. Hardware libraries
# stay in system Python, used by the separate panel process.
pil=$(/usr/bin/python3 -I -B -c 'from pathlib import Path; import PIL; print(Path(PIL.__file__).parent)')
packages=$(venv/bin/python -I -B -c 'import sysconfig; print(sysconfig.get_path("purelib"))')
if [[ ! -e $packages/PIL ]]; then ln -s "$pil" "$packages/PIL"; fi
runuser -u "$user" -- venv/bin/python -I -B -c 'from PIL import Image, ImageDraw, ImageFont; ImageFont.truetype("node/epaper/fonts/DejaVuSans.ttf", 16)'
echo "      OK  App installed"
echo
echo "[5/5] Preparing services for the next boot"
# Add Bluetooth access only for a packaged policy that explicitly requires it.
web_bluetooth=$(python3 -I -B - <<'BLUEZ'
from pathlib import Path
from xml.etree import ElementTree

def bluez_policy():
    paths = [Path(base) / "dbus-1/system.d/bluetooth.conf" for base in ("/etc", "/usr/share")]
    files = {p.resolve() for p in paths if p.is_file()}
    if len(files) != 1:
        return "unknown"
    try:
        policies = ElementTree.parse(files.pop()).getroot().findall("policy")
    except (OSError, ElementTree.ParseError):
        return "unknown"
    def decision(kind, value):
        result = None
        for policy in policies:
            if policy.get(kind) == value:
                for rule in policy:
                    if rule.attrib == {"send_destination": "org.bluez"}:
                        result = rule.tag
        return result
    default = decision("context", "default")
    if default == "allow":
        return "default"
    if default == "deny" and decision("group", "bluetooth") == "allow":
        return "group"
    return "unknown"

print(bluez_policy())
BLUEZ
)
cat > "$units/pecron-node.path" <<EOF
[Unit]
Description=Start Pecron monitoring after local setup
[Path]
PathExists=$data/configured/node.yaml
Unit=pecron-node.service
[Install]
WantedBy=multi-user.target
EOF
for role in local node; do
    file="$units/pecron-$role.service"
    cat > "$file" <<EOF
[Unit]
Description=Pecron NUT ($role)
After=network.target bluetooth.service
[Service]
User=$user
Group=$user
WorkingDirectory=$app
UMask=0077
Restart=on-failure
RestartSec=10
NoNewPrivileges=yes
CapabilityBoundingSet=
LimitCORE=0
InaccessiblePaths=-/usr/bin/hciconfig
ProtectHome=yes
ProtectSystem=strict
ReadWritePaths=$data
PrivateTmp=yes
EOF
    if [[ $role == node ]]; then
        cat >> "$file" <<EOF
SupplementaryGroups=dialout bluetooth video
WatchdogSec=90
NotifyAccess=main
ExecStart=$app/venv/bin/python -B -u $app/node/main.py $data/configured/node.yaml
EOF
    else
        if [[ $web_bluetooth == group ]]; then
            echo 'SupplementaryGroups=bluetooth' >> "$file"
        fi
        cat >> "$file" <<EOF
PrivateDevices=yes
Environment=PNUT_DATA=$data
ExecStart=$app/venv/bin/python -B -u $app/dashboard/app/server.py
[Install]
WantedBy=multi-user.target
EOF
    fi
done
# The configuration directory appears atomically after setup. No display request
# exists on a default installation. Never execute commands supplied by the GUI.
cat > "$units/pecron-epaper.path" <<EOF
[Unit]
Description=Watch for local display opt-in
[Path]
PathExists=$data/configured/display.json
Unit=pecron-epaper.service
[Install]
WantedBy=multi-user.target
EOF
cat > "$units/pecron-spi.service" <<EOF
[Unit]
Description=Prepare SPI for the selected local display
ConditionPathExists=$data/configured/display.json
ConditionPathExists=!/dev/spidev0.0
ConditionPathExists=!/run/pecron-spi-ready
[Service]
Type=oneshot
WorkingDirectory=/
ExecStart=/usr/bin/raspi-config nonint do_spi 0
ExecStartPost=/usr/bin/touch /run/pecron-spi-ready
EOF
cat > "$units/pecron-epaper.service" <<EOF
[Unit]
Description=Optional standalone e-paper display
After=pecron-spi.service pecron-node.service
Wants=pecron-spi.service
ConditionPathExists=$data/configured/display.json
[Service]
User=$user
Group=$user
SupplementaryGroups=spi gpio
WorkingDirectory=/run/pecron-epaper
RuntimeDirectory=pecron-epaper
RuntimeDirectoryMode=0700
ExecStart=/usr/bin/python3 -I -B $app/node/epaper/standalone.py
LimitCORE=0
NoNewPrivileges=yes
CapabilityBoundingSet=
ProtectHome=yes
ProtectSystem=strict
PrivateTmp=yes
UMask=0077
Restart=on-failure
RestartSec=15
KillMode=mixed
TimeoutStopSec=75
EOF
systemctl daemon-reload
umask 077
ulimit -c 0
as_service=(runuser -u "$user" -- env -i PATH=/usr/bin:/bin PNUT_DATA="$data" PYTHONPATH=dashboard/app venv/bin/python -B)
# Finish initialization before enabling any application service. Send the
# password only to the controlling terminal, never through the shell.
"${as_service[@]}" - "$address" >/dev/tty 2>&1 <<'PY'
import hashlib, ipaddress, secrets, ssl, sys
from pathlib import Path
import server, cloud_api, serial, yaml
from ble_transport import BLETransport
from constants import REGIONS
from db import DB

address = ipaddress.IPv4Address(sys.argv[1])
d = server.DATA
(d / 'config.ini').write_text(f"""[dashboard]
standalone = yes
https_port = 8443
tls_names = {address}
[site:local]
name = Local UPS
node_url = http://127.0.0.1:8080
""")
cert, _ = server.ensure_cert(server.load_config())
der = ssl.PEM_cert_to_DER_cert(Path(cert).read_text(encoding="ascii"))
fingerprint = hashlib.sha256(der).digest().hex(":").upper()
db = DB(str(d / 'dashboard.db'))
(d / 'first-login').touch(mode=0o600)
password = secrets.token_urlsafe(24)
db.set_global(db.add_user('admin', password), True)
db.c.close()
print(f"""
AFTER THE REBOOT
  1. Wait a minute or two, then open the HTTPS address shown below.
  2. Compare the certificate's SHA-256 fingerprint with your saved copy.
     If they differ, STOP.
  3. Sign in as admin and replace the temporary password.
  4. Set up two-factor sign-in and save the recovery codes.
  5. Choose a new installation or a replacement Pi, then finish setup.
  Automatic shutdown and AC control both start DISARMED.

!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!
               ####  ###  #   # #####    #   #  ###  #   #
              #     #   # #   # #        ##  # #   # #   #
               ###  ##### #   # ####     # # # #   # # # #
                  # #   #  # #  #        #  ## #   # ## ##
              ####  #   #   #   #####    #   #  ###  #   #

  THIS PASSWORD WILL NEVER BE DISPLAYED AGAIN AFTER THE REBOOT.
  Save everything below somewhere OFF THIS PI before you continue.
!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!

  Address    https://{address}:8443/
  Username   admin
  Password   {password}
  SHA-256    {fingerprint[:48]}
             {fingerprint[48:]}
""", file=sys.stderr, flush=True)
PY
systemctl enable --quiet bluetooth.service pecron-node.path pecron-local.service pecron-epaper.path
cat >/dev/tty <<'PROMPT'
INSTALLED. REBOOT NEEDED TO FINISH.

Retype the password from your saved copy. Input is hidden.
  Correct password   REBOOTS THIS PI IMMEDIATELY and disconnects SSH.
  Blank              Reboot later. The dashboard waits for the next boot.

PROMPT
confirm=$(cat <<'CONFIRM'
import getpass, os, sqlite3, sys, warnings
from contextlib import closing
from pathlib import Path
from db import check_pw


def confirm_reboot(stored):
    # Refuse echoed input. A disconnected terminal can also raise termios.error.
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        while True:
            try:
                entered = getpass.getpass("Temporary password (blank = reboot later): ")
            except (KeyboardInterrupt, Exception):
                print(file=sys.stderr)
                return False
            if not entered:
                return False
            if check_pw(entered, stored):
                return True
            print("That does not match. No reboot. Try your saved copy again.", file=sys.stderr)


path = Path(os.environ["PNUT_DATA"]) / "dashboard.db"
with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
    stored, = db.execute("SELECT pw FROM users WHERE username='admin' AND disabled=0").fetchone()
print("confirmed" if confirm_reboot(stored) else "deferred")
CONFIRM
)
# runuser can terminate its child before getpass restores echo. Keep a
# second copy of the original terminal mode in the supervising shell.
tty_mode=$(stty -g </dev/tty)
restore_tty() { stty "$tty_mode" </dev/tty; }
cancelled=no
trap restore_tty EXIT
trap 'cancelled=yes' INT TERM QUIT HUP
decision=$("${as_service[@]}" -c "$confirm" </dev/tty 2>/dev/tty) || cancelled=yes
restore_tty || cancelled=yes
trap - EXIT INT TERM QUIT HUP
if [[ $cancelled == yes ]]; then decision=deferred; fi
case "$decision" in
    confirmed)
        echo "Password confirmed. Rebooting now. SSH will disconnect."
        echo "Open https://$address:8443/ in a minute or two."
        systemctl reboot || die "Reboot request failed. When ready, run sudo reboot."
        ;;
    deferred)
        echo "REBOOT DEFERRED. The installation is saved."
        echo "  The dashboard will not start until the next boot."
        echo "  The temporary password will not be displayed again. Keep your saved copy."
        echo "  When you are ready, run sudo reboot."
        ;;
    *) die "Could not confirm your choice. No reboot was requested." ;;
esac
