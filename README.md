# Pecron NUT

Monitor Pecron power stations from a Raspberry Pi and share their status with Network UPS Tools (NUT) clients. The Pi runs its own dashboard, records history and serves NUT over your local network. A central dashboard is optional.

**Fresh installations start in monitoring mode.** Shutdown points start in practice mode. An administrator must complete the protection checklist and arm each unit before automatic shutdown and AC recovery operate. Confirmed manual power actions can affect real equipment even during practice.

[Install on a Pi](#install) · [Upgrade an existing system](#upgrade-an-existing-system) · [Set up Unraid](docs/UNRAID.md) · [Cell readings and e-paper](#cell-readings-and-e-paper)

[![Dashboard overview with grid power, battery charge, an 882 W load, 24 hours of history and Pi CPU, RAM and temperature graphs](docs/images/dashboard-overview.png)](docs/images/dashboard-overview.png)

*All screenshots use simulated readings.*

## What's new in v0.3.0

- **All units** keeps each unit's load, battery history and Pi health together. Open a unit for its full history and controls.
- **Shutdown protection** adds a per-unit readiness checklist and a choice of fixed or load-based shutdown points for supported setups.
- **Hybrid** lets site operators and administrators request graceful AC actions and turn AC on. Only site or global administrators can confirm practice, change protection, edit supported fixed points or request a hard or forced cycle centrally. Viewers have read-only access. A Pi admin's account stays local to that Pi.
- **Fallback alerts** let a paired Pi use its own email, Pushover and webhook settings when the dashboard stops handling alerts. The Pi can use the site's synced email recipients without changing local accounts.
- **Battery monitoring** adds per-pack capacity settings and guided bench tests. The optional e-paper display can show up to seven packs on one screen.

## What you need

- A Raspberry Pi with Bluetooth Low Energy (BLE). **Standard Raspberry Pi 3, 4 and 5 boards have it built in.** You don't need a USB Bluetooth adapter for these boards.
- A fresh installation of 64-bit Raspberry Pi OS Lite with Python 3.11 or newer and a working network connection.
- A compatible Pecron power station and either a Pecron account or an existing `pecron-monitor` device file.
- An authenticator app for the administrator account.

Bluetooth alone provides power readings and reported charge. An optional RS485 adapter adds cell readings and a charge estimate. You can also enable a supported Waveshare 3.97-inch e-paper display in the web interface.

## Install

Already running Pecron NUT? Follow the [upgrade guide](#upgrade-an-existing-system) first.

On a fresh Pi, paste this line into an interactive Bash terminal to install **Pecron NUT v0.3.0**. It needs internet access, `curl` and `tar`.

```bash
curl -fsSL https://github.com/JaredC01/pecron-nut/releases/download/v0.3.0/get.sh | bash
```

The [download script](get.sh) fetches the tagged release, checks the extracted files against `SHA256SUMS` and runs only the installer with `sudo`. If the download fails or you prefer to inspect the files first, use the ZIP method below.

The installer downloads dependencies, enables Bluetooth, SPI and I²C, and refuses to overwrite an existing installation.

### Install from a ZIP instead

In **Releases → v0.3.0**, download **Source code (zip)** and `SHA256SUMS`. Extract the ZIP on the Pi and place `SHA256SUMS` in the folder containing `install.sh`. From that folder, run the following to check the release files before installation.

```bash
sha256sum -c SHA256SUMS && sudo bash install.sh
```

## First sign-in

1. **Save the temporary admin password, dashboard address and certificate fingerprint off the Pi.** The password appears only once.
2. Retype the password to approve an immediate reboot. Press Enter without typing to defer. The dashboard starts on the next boot.
3. Open the saved HTTPS address, check the certificate fingerprint, then sign in as `admin`. Change the password and set up two-factor sign-in.
4. Add your units or restore an encrypted backup. Verify fresh readings on **Overview** before connecting NUT clients.

## Upgrade an existing system

The installer is for a fresh Pi or a new SD card. Keep the working installation intact for rollback.

1. Download a fresh encrypted backup from each Pi and keep its matching recovery key separately. If you use a central dashboard, [back it up and update it first](docs/UNRAID.md#updates-and-rollback).
2. Follow [Moving to a replacement Pi](docs/STANDALONE.md#moving-to-a-replacement-pi) for one Pi at a time. Check the restore summary before applying. Keep the original monitor offline while the replacement is running.
3. Verify readings, history, NUT clients and alert delivery. **Restore leaves automatic protection disarmed.** [Refresh the Bluetooth switch map](docs/STANDALONE.md#bluetooth-switch-readings) on each unit before AC control, then review the [shutdown checklist](docs/STANDALONE.md#choosing-shutdown-points).

Keep the pre-upgrade backup. Older releases may reject backups with new settings. Check the restore summary for history and account coverage. A plan with lowest-cell triggers needs RS485 on every affected unit.

Use **Replace** when pairing a replacement Pi. If the same Pi is still paired through a reporting-only link, [upgrade the link](docs/DASHBOARD-PAIRING-PLAN.md#upgrade-a-read-only-link) to enable central management. A new Hybrid pairing includes management automatically. Review site roles before accepting an invitation.

## Configure and recover

- [Pi setup guide](docs/STANDALONE.md) covers Bluetooth verification, RS485, NUT groups, monitor password resets, pack ratings, capacity tests, alerts and the optional display.
- [Build the dashboard on Unraid](docs/UNRAID.md) walks through the local Docker build, container settings, first sign-in and updates.
- [Central monitoring](docs/DASHBOARD-PAIRING-PLAN.md) explains Standalone and Hybrid operation.
- [Replacement Pi](docs/STANDALONE.md#moving-to-a-replacement-pi) explains how to move settings and history. Keep the encrypted backup and recovery key in separate places.

Configure and test an alert channel if you want notifications away from the dashboard. Verify each NUT client on an isolated load before relying on it.

## Cell readings and e-paper

With an optional RS485 adapter, open **Cells** to compare individual cell voltages and spot the lowest cell in each pack.

[![Cells view showing 48 cell voltages across three packs, voltage history and daily cell spread](docs/images/dashboard-cells.png)](docs/images/dashboard-cells.png)

During an outage, the optional e-paper display shows how long the unit has been on battery and the estimated time to the first shutdown point. In this demo, the countdown is for practice only. Automatic shutdown and AC switching are disarmed.

![E-paper display after 48 minutes on battery, with 92% estimated charge and an 880 W load](docs/images/epaper-on-battery.png)

## License

Pecron NUT is available under the [MIT License](LICENSE). See [third-party notices](THIRD_PARTY.md) for dependencies and bundled assets.
