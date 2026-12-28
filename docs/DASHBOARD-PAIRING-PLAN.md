# Pi setup, recovery and central monitoring

The standalone installer keeps the monitoring API on loopback. Each paired Pi initiates HTTPS requests to one central dashboard. A dashboard never needs inbound access to the Pi for this feature.

| Mode | Everyday view | Local administration |
| --- | --- | --- |
| Standalone | The Pi | Available |
| Managed | Central dashboard | Local administrators open Admin for setup and recovery |
| Hybrid | Both dashboards | Available |

The Pi owns Bluetooth, RS485, local history and NUT. Changing modes leaves those settings, existing accounts and NUT identifiers in place. New connections are read-only. No link action grants control over AC, acknowledges shutdown commands, or arms power control. Older configured polling connections retain their separate behavior.

## Start an optional central dashboard

On Unraid, follow the [Unraid guide](UNRAID.md) and then jump to [Pair a Pi](#pair-a-pi). For a different Docker host on a trusted network, run these commands from the repository root using an unused container name and volume.

```sh
docker build -f dashboard/Dockerfile -t pecron-dashboard .
docker run -d --name pecron-dashboard -p 8443:8443 -v pecron-data:/data pecron-dashboard
docker exec -it pecron-dashboard python manage.py add-user admin --admin
```

Wait for the dashboard to start before creating the administrator. Restrict access to the trusted network. The service uses HTTPS on port 8443. The starter configuration has one empty location. It waits for a Pi to pair. Protect the volume because it contains the database, settings and keys.

## Pair a Pi

1. Secure the new local account with a password and two-factor sign-in. Set up a new Pi or restore a replacement. Choose the intended mode. The Pi can finish setup locally while the dashboard is unavailable.
2. In central Admin, select the location and create a single-use invitation. Use **Replace** for a previously paired Pi that will no longer operate. A location may also have existing polling Pis. A paired-only location can have an empty node URL list.
3. In local Admin, enter the central dashboard's private IPv4 HTTPS address and invitation. Transfer the invitation privately within ten minutes. It carries the server certificate fingerprint. A certificate change needs a new trusted invitation.
4. Compare the number on both ends. Check the unit list before accepting centrally. A duplicate local ID for different units can use a different central ID. This leaves local history, short codes and NUT identifiers unchanged. Use a replacement invitation for the same units.
5. Confirm the first fresh readings and check the latest minute, event, and settings backup separately. History copies in batches. Review delivery settings on both dashboards and test each channel independently before relying on it.

## Prepare for a failed Pi

In local Admin, download the recovery key, save it separately and select that saved file again to enable backups. The Pi retains its public encryption certificate and an authentication secret. The decryption key belongs to the owner. The central dashboard receives an encrypted backup of settings and history. It cannot recover a lost key.

- Upgrade the central dashboard first for large backups. A paired Pi sends an encrypted copy after settings changes and refreshes it daily while connected. Large transfers take several reports. Central Admin keeps the previous complete copy available until the new one finishes. A lost final reply can be acknowledged again. A dashboard restart during an incomplete transfer can restart that transfer. Check the receipt time and the snapshot time in replacement setup.
- If the encrypted file exceeds 32 MiB, the Pi reports the size problem and waits 24 hours before another automatic attempt. You can request a fresh manual download at any time. Check the previous copy's date before retiring the old Pi.
- For standalone use, download the encrypted backup regularly and after configuration changes. Keep it off the Pi.
- The encrypted backup covers unit settings, device keys, Bluetooth addresses and switch mappings, capacities, unit names and aliases, adapter assignments, NUT groups and monitor password, network allowance, saved practice points, display preferences, local accounts and roles, alert preferences, recipients and provider credentials. It excludes user login secrets and hashes, sessions, central link tokens, active incidents, commands and live control state. Older installations using legacy per-unit sizing require manual migration.
- New backups include [local dashboard history](STANDALONE.md#history-coverage) through the snapshot. Older files restore settings only. Central history remains independent. Later minutes and events already received by the central dashboard stay there under its retention settings and do not flow back to the replacement Pi.

## Replace a failed Pi

1. Make sure the old Pi is off and cannot rejoin. Revoking its dashboard link does not stop Bluetooth, NUT or other local functions.
2. Download the last encrypted copy from central Admin or use a standalone copy. On the new Pi complete password and two-factor setup, then choose **A replacement Pi**.
3. Open the encrypted backup and separate key file locally. Review the backup time, units, NUT identifiers, allowed network, and practice settings. Reselect adapters or explicitly choose Bluetooth only. Check the clock and either retain the former network address or update the NUT clients.
4. Confirm the HAT+ is attached or leave the display off. Rotation is retained either way. Apply once. The review is session-bound and expires in ten minutes. Installation never overwrites completed setup. Both shutdown and AC control start disarmed. Verify real readings, the alert link and recipients. Restored delivery channels can send immediately. The installer admin keeps the new password and authenticator. Use Admin to set fresh passwords for other accounts. Older backups require separate user, delivery and display setup.
5. Pair using **Replace** and confirm the matching units, previous central IDs, feed and bench setting. The central dashboard retires the old reporting credential and continues the existing history with independent new source counters. Check the latest backup receipt again. No plan can recover readings generated while both Pis were offline.

## Operations

A blank power feed shares the location's outage. Recovery requires every unit across every Pi on that feed to report fresh grid present. A named feed has its own incident. One feed applies to all units on a linked Pi. Bench links remain visible in Admin and stay out of central live totals and alerts.

Central missing-Pi notices remain independent. When central can accept fresh readings and has a delivery channel, local notifications defer to central. A missing handoff expires after 60 seconds, so local channels can send if configured. Duplicate delivery is possible. A configured channel is not proof of delivery.

A scheduled maintenance or test window holds routine messages for up to 24 hours on the dashboard where it is set. Set it separately on both ends when appropriate. AC emergencies are exempt. Tests mark outages that start during the window as manual for counts, including delayed event imports. No schedule delays shutdown.

Switching dashboards keeps the old link while awaiting acceptance. Check revocation on the old dashboard if it was unavailable when disconnecting. Older history stays there. The new destination can import only what the Pi still retains. Admin shows connection health, versions and recent changes. Upgrades are manual and outside the pairing protocol.
