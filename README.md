# Pecron NUT

Monitor Pecron power stations from a Raspberry Pi and share their status with Network UPS Tools (NUT) clients. The Pi runs its own dashboard, records history and serves NUT over your local network. A central dashboard is optional.

**Fresh installations start in monitoring mode.** Shutdown points are for practice. Saving them records when a shutdown would have happened. Automatic shutdown and AC switching stay disarmed.

## What you need

- A Raspberry Pi with Bluetooth Low Energy (BLE). **Standard Raspberry Pi 3, 4 and 5 boards have it built in.** You don't need a USB Bluetooth adapter for these boards.
- A fresh installation of 64-bit Raspberry Pi OS Lite with Python 3.11 or newer and a working network connection.
- A compatible Pecron power station and either a Pecron account or an existing `pecron-monitor` device file.
- An authenticator app for the administrator account.

Bluetooth alone provides power readings and reported charge. An optional RS485 adapter adds cell readings and a charge estimate. You can also enable a supported Waveshare 3.97-inch e-paper display in the web interface.

## Install

On a fresh Pi, paste this line into an interactive Bash terminal to install **Pecron NUT v0.1.0**. It needs internet access, `curl` and `tar`.

```bash
curl -fsSL https://github.com/JaredC01/pecron-nut/releases/download/v0.1.0/get.sh | bash
```

The [download script](get.sh) fetches the tagged release, checks the extracted files against `SHA256SUMS` and runs only the installer with `sudo`. If the download fails or you prefer to inspect the files first, use the ZIP method below.

The installer downloads dependencies, enables Bluetooth, SPI and I²C, and refuses to overwrite an existing installation.

### Install from a ZIP instead

In **Releases → v0.1.0**, download **Source code (zip)** and `SHA256SUMS`. Extract the ZIP on the Pi and place `SHA256SUMS` in the folder containing `install.sh`. From that folder, run the following to check the release files before installation.

```bash
sha256sum -c SHA256SUMS && sudo bash install.sh
```

## First sign-in

1. **Save the temporary admin password, dashboard address and certificate fingerprint off the Pi.** The password appears only once.
2. Retype the password to approve an immediate reboot. Press Enter without typing to defer. The dashboard starts on the next boot.
3. Open the saved HTTPS address, check the certificate fingerprint, then sign in as `admin`. Change the password and set up two-factor sign-in.
4. Add your units or restore an encrypted backup. Verify fresh readings on **Overview** before connecting NUT clients.

## Configure and recover

- [Pi setup guide](docs/STANDALONE.md) covers Bluetooth verification, RS485, NUT groups, alerts and the optional display.
- [Build the dashboard on Unraid](docs/UNRAID.md) walks through the local Docker build, container settings, first sign-in and updates.
- [Central monitoring](docs/DASHBOARD-PAIRING-PLAN.md) explains standalone, managed and hybrid operation.
- [Replacement Pi](docs/STANDALONE.md#moving-to-a-replacement-pi) explains how to move settings and history. Keep the encrypted backup and recovery key in separate places.

Configure and test an alert channel if you want notifications away from the dashboard. Verify each NUT client on an isolated load before relying on it.

## License

Pecron NUT is available under the [MIT License](LICENSE). See [third-party notices](THIRD_PARTY.md) for dependencies and bundled assets.
