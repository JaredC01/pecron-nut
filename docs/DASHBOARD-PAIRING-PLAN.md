# Pi setup, recovery and central monitoring

The standalone installer keeps the monitoring API on loopback. Each paired Pi initiates HTTPS requests to one central dashboard. A dashboard never needs inbound access to the Pi for this feature.

| Mode | Everyday view | Local administration |
| --- | --- | --- |
| Standalone | The Pi | Available |
| Hybrid | Both dashboards | Available |

The Pi owns Bluetooth, RS485, local history and NUT. Changing modes leaves those settings, existing accounts and NUT identifiers in place. A new Hybrid pairing includes management automatically. Pair only with a trusted dashboard. Older Managed selections open as Hybrid. For an existing reporting-only pairing, [upgrade the link](#upgrade-a-read-only-link). Older polling connections retain their separate behavior.

A **Pi admin** manages all units and local accounts on that Pi only. Hybrid pairing grants that account no access to the central dashboard or other Pis. A **Global admin** on the central dashboard manages all of its sites, including new ones. A **site admin** manages the sites assigned to them. Central roles do not create a local Pi login.

Local and central viewers have read-only access. Site operators and administrators can request confirmed AC actions on one unit at a time when its readings and product map allow it. Only administrators may use a hard or forced cycle or change automatic protection. A graceful turn-off tells the groups to shut down and leaves AC off until someone turns it on. A cycle restores AC after its off interval and safety checks. The Pi and DC outputs have no remote power commands.

The Pi checks for a signed request during its next report. Requests expire within seconds. If a response is lost, check the unit and outstanding actions before retrying. Once accepted, the Pi owns the action even if the dashboard disconnects. Pairing leaves automatic shutdown and AC recovery in their existing state. Follow the [shutdown checklist](STANDALONE.md#choosing-shutdown-points) for each unit.

The central dashboard requires sign-in. A Pi admin can opt into a limited guest view for a trusted private IPv4 network on that Pi. Anyone in the allowed range can see grid, AC, DC, load and reported charge. Leave this disabled behind a proxy or on a shared network. The guest network does not transfer on restore.

## Open the Pi's local Admin page

On the central dashboard, select a unit and choose **Overview > Links > Open local Admin**. The shortcut opens the paired Pi in a new tab. You need site admin access on the central dashboard and a separate administrator account on the Pi. Check the Pi's address and certificate fingerprint before signing in. Your browser must be able to reach the Pi on its local network.

Once setup is complete, the Pi's home page opens Overview for signed-in users in both modes. Choose **Admin** for local settings. Initial pairing and replacement setup still take administrators to the steps they need to finish. Hybrid pairing adds central access to supported manual controls.

The shortcut requires a fresh report from a paired Pi using the standard HTTPS port. If the private IPv4 address in the report differs from the connection address, for example through a proxy, use the Pi's verified local address directly. Older polling connections do not provide this shortcut.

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

### Fallback email on a Hybrid Pi

Update the central dashboard first, then the Pi. When the dashboard accepts a Hybrid link, the Pi automatically receives the site's alert email addresses with its first successful report. Existing Hybrid links pick up the list on their next report. In central **Admin → Site Access**, turn on the email bell for each intended recipient at that site. Only enabled accounts with a valid address and access to that site qualify. The Pi receives no central accounts, permissions, login credentials or mail provider settings.

On the Pi, check **Admin → Alerts → Alert Channels → Fallback email addresses**. Each Pi admin can also opt in to receive a copy at their own saved email address. This starts off. Add an address under **Account** and enable its local bell first. The Pi leaves account addresses unchanged and sends only once to each distinct address. Configure and test the email provider on the Pi separately. Pushover uses its own local delivery group.

While the dashboard handles alerts, the Pi holds ordinary local notifications. If the dashboard declines or hasn't acknowledged responsibility for 60 seconds, the Pi uses its local channels subject to the usual alert delays and holds. Duplicate alerts are possible. The last synced recipient list stays available across restarts and disconnections. A change or opt-out on the dashboard takes effect on the Pi after its next successful sync, including when everyone opts out.

Unlinking locally or receiving a revocation clears the synced list and local copy choices. Replacements sync again after pairing. These link-specific details stay out of portable backups. Standalone, bench and older read-only connections use the Pi's local recipient settings.

## Upgrade a read-only link

Use **Upgrade link** when the same Pi is already reporting to this dashboard. Use **Replace** when different hardware takes over. Update the software on both ends first and check who has operator or administrator access at this location.

1. In central **Admin**, find the reporting Pi, select **Upgrade link** and choose **Create upgrade invitation**.
2. In the Pi's local **Admin**, choose **Upgrade link**. Enter the single-use invitation privately within ten minutes. The Pi already knows the dashboard address.
3. Compare the numbers on the two screens. Check the units, central IDs, feed and bench setting. If anything differs, reject the request. Otherwise confirm the match and select **Accept upgrade** in central Admin.
4. Check that fresh readings and history continue under the same IDs. The previous link stays read-only until acceptance. A Pi marked for bench testing still blocks central controls.

Upgrading the link leaves AC and automatic protection unchanged. Check the [Bluetooth map](STANDALONE.md#bluetooth-switch-readings) and the [protection checklist](STANDALONE.md#choosing-shutdown-points) separately.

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
3. Open the encrypted backup and separate key file locally. Review the backup time, units, NUT identifiers, allowed network and practice settings. Reselect adapters or choose Bluetooth only where offered. Lowest-cell triggers, migrated calibration and measured capacities require RS485 on affected units. Check the clock and either retain the former network address or update the NUT clients.
4. Confirm the HAT+ is attached or leave the display off. Layout and rotation are retained either way. Apply once. The review is session-bound and expires in ten minutes. Installation never overwrites completed setup. Both shutdown and AC control start disarmed. Verify real readings, the alert link and recipients. Restored delivery channels can send immediately. The installer admin keeps the new password and authenticator. Use Admin to set fresh passwords for other accounts. Older backups require separate user, delivery and display setup.
5. Pair using **Replace** and confirm the matching units, previous central IDs, feed and bench setting. The central dashboard retires the old reporting credential and continues the existing history with independent new source counters. Check the latest backup receipt again. No plan can recover readings generated while both Pis were offline.

## Operations

A blank power feed shares the location's outage. Recovery requires every unit across every Pi on that feed to report fresh grid present. A named feed has its own incident. One feed applies to all units on a linked Pi. Bench links remain visible in Admin and stay out of central live totals and alerts.

Central missing-Pi notices remain independent. When central can accept fresh readings and has a delivery channel, local notifications defer to central. A missing handoff expires after 60 seconds, so local channels can send if configured. Duplicate delivery is possible. A configured channel is not proof of delivery.

A scheduled maintenance or test window holds routine messages for up to 24 hours on the dashboard where it is set. Set it separately on both ends when appropriate. AC emergencies are exempt. Tests mark outages that start during the window as manual for counts, including delayed event imports. No schedule delays shutdown.

Switching dashboards keeps the old link while awaiting acceptance. Check revocation on the old dashboard if it was unavailable when disconnecting. Older history stays there. The new destination can import only what the Pi still retains. Admin shows connection health, versions and recent changes. Upgrades are manual and outside the pairing protocol.
