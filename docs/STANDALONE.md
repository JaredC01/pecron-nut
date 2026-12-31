# Standalone Pi installation

Start with a fresh installation of 64-bit Raspberry Pi OS Lite, Python 3.11 or newer, systemd, a synchronized clock and a LAN address. Use a trusted release directory containing both the node and web source.

Standard Raspberry Pi 3, 4 and 5 boards have Bluetooth Low Energy (BLE) built in. The installer enables it for you. Basic monitoring needs no extra adapter, display, central server or container runtime. Validate your hardware before relying on it for shutdown.

## First run

The installer announces and enables three system interfaces before unit setup. These settings can persist after a reboot.

- **Bluetooth** connects to the power station. The installer starts BlueZ, clears a software block on the default Bluetooth adapter and verifies that it powers on. It leaves Wi-Fi and other adapters alone. If the check fails, correct the reported problem and rerun the installer. The application account and files have not been created yet.
- **SPI** supports the optional Waveshare e-paper display. The display service stays off until you confirm the hardware in Setup or Admin.
- **I²C** is available for accessories such as a future Pi UPS HAT. Enabling the bus does not install a UPS monitor or probe connected devices.

Use a dedicated Pi with the shared bus pins available. Plan for one reboot before the dashboard is available. If the installer reports a missing interface, check it after the reboot before using that accessory.

1. Follow the [installation instructions](../README.md#install) to use the one-line command or install from a ZIP. Installation needs internet access for OS packages and Python dependencies. The installer refuses an existing installation. It does not migrate or upgrade one.
2. **Save the temporary admin password off the Pi. It appears only once.** Save the HTTPS address and both lines of the SHA-256 certificate fingerprint too. Keep the terminal private and avoid session recording. At the hidden prompt, enter the temporary password from your saved copy to approve an immediate reboot. This disconnects SSH. A mismatch lets you retry. Press Enter with no password to defer, then run `sudo reboot` when ready. The dashboard waits for the next boot. Deferring does not make the password available again.
3. After the Pi restarts, open the saved HTTPS address on a trusted LAN. Compare the certificate fingerprint with your saved copy before entering credentials. Stop if it differs. Sign in as `admin`, replace the password, sign back in, enroll an authenticator and save the recovery codes. The Pi stores a password hash. Setup requires a **Pi admin** who has completed these steps. This role applies only to this Pi, even in Hybrid mode. Access to the central dashboard requires a separate account there.
4. Select a pecron-monitor YAML file or sign in to Pecron once. Local import reads a simple block-style devices list in the browser and sends only selected identifiers, Bluetooth addresses and local keys. To sign in, choose **Find units with Pecron**, enter your account email and password, choose your region and select **Sign in and find units**. Tick the main units you want to monitor. The Pi keeps the lookup in memory for up to ten minutes for this setup session. It requests Bluetooth keys only for selected devices when you save. It never stores the account password on disk. Repeat the search if the list expires.

   Setup uses the device name from the Pecron account and reads the model separately from the product name. If the account omits a usable name, identify the unit by its device key and enter a name. Check the device key, name and model before saving.

   For missing Bluetooth addresses, turn on the units near the Pi and select **Scan nearby**. The Pi uses BlueZ for about ten seconds without pairing. An amber nearby match suggests an address based on the end of the device key. The checkbox controls which units to include. If discovery is unavailable, a unit is missing or multiple devices match, enter the address manually or import the file.

   Select a unit and choose **Verify connection** in its details to try its key at that address. This optional check works with a Pecron lookup or an imported file. The Pi attempts one Bluetooth connection, reads status and disconnects. Allow 30 seconds for Bluetooth plus time to fetch the key. A green result confirms a valid status response at that time. The battery percentage comes from the unit. An unavailable reading is shown as **Not reported**. A busy unit may fail verification. Leave any existing monitoring connection alone.

   Verify again after an address change, a new scan or a change of file or account list. The Pi keeps a successful cloud key in memory for that unit and address for the remaining lookup lifetime (up to ten minutes). Only saving the completed setup writes the keys to private storage. Verification issues no power commands and closes when setup is complete.

5. Give the location a name and add each main unit once with its own name and Bluetooth address. Setup suggests separate codes for the location and each UPS. Type your own code to keep it fixed or use **Reset** to generate it from the name again. For example, **Server Rack UPS** suggests `SRU1`. The location code stays separate from NUT. Include expansion packs in the total usable Wh. Leave **Bluetooth only** selected or [assign an RS485 adapter](#rs485-adapter-discovery) to each equipped unit. With different packs or uncertain capacities, verify the per-pack calibration before relying on estimates.
6. Choose whether to enable the Pi's single NUT server on TCP 3493. A blank network limits access to the Pi. Allow only a trusted private IPv4 network if remote clients need access. Standard status queries are readable from the allowed network without login. Save the separate monitor password for client logins.
7. Under **Shutdown groups**, keep the groups you need in shutdown order. Use **Add group** for another trigger point. Enable at least one group when NUT is on. Every unit shares this list. Disabled groups have no NUT entry.

   Edit **Label** to generate a group ID. For example, **Server Rack 2** becomes `server_rack_2`. IDs use up to 16 letters, digits or underscores. If no usable letters or digits remain, setup suggests `group`. It adds a numeric suffix to resolve conflicts. You can type a custom ID to keep it fixed during label edits. Clear it and leave the field to resume automatic naming.

   The original Server Rack and Network Rack presets keep `hosts` and `infra` until renamed. Check the full connection ID shown for each unit before saving. Clients use the unit code and group ID together, such as `A-server_rack_2`. The setup page does not rename existing NUT connections.
8. Optionally set up [alert channels](#alert-channels). Save each channel separately. Those settings take effect immediately, even if you finish equipment setup later.
9. Save the equipment setup once. The local monitor starts automatically. Check the grid state, load, charge, link freshness and enabled NUT entries. Add viewer accounts for read-only access. The first-run endpoint closes after success and cannot overwrite existing settings.

   Standalone opens Overview. Hybrid opens Admin to finish pairing. A replacement restore opens Admin for the recovery checklist.

   **Initializing monitoring** appears for up to one minute after setup while the Pi collects its first readings. The grid status needs two matching Bluetooth readings. An outage or a fault such as a stopped NUT server still appears during startup. Monitoring and notification timers run throughout this period.
10. With NUT enabled, open **Admin → Power → Shutdown Points** as a **Pi admin**. With two enabled groups you can choose Dynamic or Fixed. Enter the full load per unit and the safety margin. Set a trigger for each group and a reserve. **Shutdown time required** is how many minutes the group needs to finish shutting down after receiving the signal. Allow enough time for its slowest client.

## Names and NUT connection IDs

Overview shows the UPS name and short code together. In **Admin → Unit Configuration**, copy the complete ID for each enabled shutdown group. For example, a unit with code `SRU1` and the original groups offers `SRU1-hosts` and `SRU1-infra`. The central dashboard shows a read-only inventory for sites you administer.

On a standalone Pi, a **Pi admin** can edit the location name and code, UPS names and UPS short codes. Review the old and new IDs and confirm within ten minutes. If the settings changed during review, reload them and check again. Wait until the monitor picks up the changes before configuring clients with a new ID.

Existing clients keep working with previous IDs. NUT discovery lists the current IDs once. Move each client to the new ID for its shutdown group, including clients that are temporarily offline.

In the Pi's **Admin → Unit Configuration**, choose **Remove** beside a previous NUT ID once all clients have moved. The Pi blocks removal while a client is logged in with that ID. It cannot detect disconnected clients or software that only reads status without logging in. Removing one ID leaves the other groups alone. The old code stays reserved for that unit. Making it the current short code again reactivates its IDs. Up to 32 previous codes can serve clients at once.

The original location and unit IDs still identify history, outages, data directories and API routes. Renaming keeps the same physical units, shutdown groups, thresholds and monitor credentials. Include `configured/identity.json` in backups after editing names or codes.

## Bluetooth switch readings

During Pecron sign-in, verification and setup request the selected product's AC and DC switch field numbers. The backup includes the two field numbers. The Pi separately records whether Pecron identifies the AC field as writable. After restore, refresh this map before using AC control. File imports and older installations can use generic field numbers until a product map is available.

For an existing unit, open **Admin → Unit Configuration** on the local Pi. Select **Get product map** or **Refresh map** for that unit and sign in to Pecron once. The Pi checks the full device key. A successful refresh takes effect during ordinary Bluetooth polling. An unsuccessful lookup leaves the previous mapping intact. The account password is never saved. Refreshing leaves device keys, NUT IDs, history and power settings alone.

If a switch reports off while its output meter shows positive power or voltage, the interface flags a conflict. Treat the outlets as live. Check the unit directly before relying on its switch state. A verified Bluetooth connection only confirms communication. While AC readings disagree, the Pi blocks AC commands and withholds switch confirmation. Grid monitoring and NUT staging continue. A zero-watt reading alone does not indicate an off switch.

## Choosing shutdown points

Open **Admin → Power → Shutdown Points** on the Pi as a **Pi admin**. Hybrid uses the same editor. A standard installation with two enabled groups can choose **Set up Dynamic** or keep fixed points. All units on that Pi share the settings, sized for the smallest usable capacity. Other group counts use fixed points. Migrated units with preserved calibration have their own **Edit Dynamic settings** button. Editing one leaves the others and their calibration alone. Older plans without a supported editor still show the monitor’s readings.

**Dynamic plans.** Enter the full load, the load left after Server Rack shuts down, how long each shutdown takes, and how long Network Rack should last after the first shutdown. Include Network Rack shutdown time in that hold period. Set its lead time before reserve to at least one minute longer than it needs to stop, and shorter than the hold period. Leave extra time for rounding and changing loads. Choose the reserve, stable grid recovery time and safety margin.

Select **Review points** to see the estimates at full load. On battery the Server Rack point moves with the load. Network Rack and reserve stay at their calculated Wh values. Check all three before saving. If the monitor is offline or grid status is unknown, live points can be unavailable. Wait for fresh readings and normal utility power with AC on. Disarm protection before editing. Saving requires a new practice review before arming. A shared plan takes effect on the next safe monitoring check. Wait for the monitor to report the new points before confirming practice. If the save is unconfirmed, reload the page and check the saved settings before trying again. On a standard installation, **Use fixed points instead** opens a draft. Dynamic stays active until you save the fixed plan.

**Lowest-cell reserve.** With fresh RS485 readings, a load-based plan can use the lowest cell in any pack as a backup trigger. The editor requires at least 3.10 V per cell or the unit’s higher floor. Each optional stage voltage must be at least the reserve and no higher than 3.65 V. An older migrated plan below the minimum restores disarmed and needs correction before practice confirmation. A 3.10 V reserve leaves some margin above the 2.83–2.85 V observed under load at cutoff in one rundown. The 2.85 V chart reference and full-test check do not guarantee usable runtime. The Pecron can switch off on its own before the Pi sees the selected voltage or finishes a shutdown. Cutoff can vary by unit and load. Allow time for both groups to finish using the energy thresholds. In Practice, the Pi only records what it would do.

**Fixed plans.** Each group and the reserve has its own unit selector. You can use different units in different rows.

* **Runtime remaining** opens by default. It estimates minutes to empty at the configured full load, including the energy kept in reserve. The estimate assumes 90% efficiency. At 900 W, a 60-minute point represents 1,000 Wh. With 500 Wh in reserve, that leaves about 30 minutes before the simulated AC cut at that load.
* **Battery %** uses the smallest configured unit's full usable capacity. On a 5,000 Wh system, 20% represents 1,000 Wh. The Pi subtracts the safety margin from Bluetooth charge readings when it lacks a counted estimate, so the percentage shown on the unit can be higher when a point is reached.
* **Wh** sets the remaining energy directly.

Saving stores fixed points rounded to whole Wh. Switching views preserves the exact stored values. Actual runtime varies with load. NUT reports time until the individual group's trigger. Points must decrease in setup order, stay above reserve and fit within the smallest unit's capacity after margin. Each unit evaluates the same points against its own energy. Until configured, NUT provides status without group runtime estimates.

**Reserve** sets aside battery energy to keep the Pi running from the Pecron's DC output after the AC outlets turn off. Other DC loads share that energy. The minutes shown for the reserve assume full load. How long the Pi can keep running depends on actual DC use.

With automatic AC control armed, a Pi that stays powered and connected can restore AC once grid power has stayed stable for the configured interval and the minimum off time has elapsed. If the battery runs down completely and the Pi loses power, you may need to restore DC and start the Pi manually.

**Saving points leaves automatic shutdown and AC control disarmed.** The Pi records when each group would be told to shut down. Manual AC actions remain separate and can switch real equipment.

In Admin, check protection for each unit. Verify the AC map, battery readings, shutdown margins, off-device backup and at least one connected client for each group. Test shutdown behavior with isolated bench clients before confirming practice. This confirmation records your review. It does not run a test. When the checklist is ready, a site administrator can arm automatic NUT shutdown and AC recovery together. After a restore, verify the new installation and repeat this process.

During normal operation the running monitor picks up edits when grid power and AC are on and the system is idle. This setup flow is for fresh installations. It does not rewrite existing installations or migrate previous sizing plans.

## Alert channels

Sign in as a **Pi admin** on the Pi or a **Global admin** on the central dashboard and open **Admin → Alerts → Alert Channels**. Each dashboard stores its own settings for all sites it monitors. The standalone Pi also offers these controls during first run. A dashboard with every channel off still shows incidents in the browser. Account email addresses are optional when email delivery is off.

* **Microsoft Graph** uses the existing application registration and sender mailbox. Enter the directory and application IDs, client secret value, optional expiration date and sender address. The application must already have permission to send from that mailbox. Existing Graph configurations load automatically.
* **SMTP** works without Microsoft 365. Enter the server, port, sender and either STARTTLS or implicit TLS. Supply the username and password if the relay requires authentication. The certificate must be trusted. The client stops if it cannot establish TLS.
* **Pushover** uses an application token and delivery group key. Acknowledge pending emergency alerts before changing the keys.
* **Webhook** sends JSON to a trusted HTTPS receiver, such as a Home Assistant notification automation. Each payload includes `event`, `site`, `kind`, `incident`, `title`, `message` and `time` (Unix seconds). The sender attempts each incident level once and does not follow redirects. Configure the receiver for notifications only. A test makes a real POST with `event` set to `test`.

**Dashboard link** is optional in Setup and **Admin → Alert Channels**. Pushover and email can deliver alerts with no dashboard address. Choose **Automatic** to use a configured or discovered address, **Custom address** to enter an HTTPS address, or **No link** to omit it. **Use this address** fills in the current HTTPS address. Save separately. Use just the address and optional port, without a path, login, query or fragment. Recipients can see this address and need a network route to open it. Saving a local address does not enable remote access. The setting stays on this dashboard and takes effect on the next message.

Choose one email provider per dashboard. Switching replaces the previous provider settings. Turning a channel off keeps its saved settings for reuse. Protect the dashboard data directory and backups as they contain delivery credentials. The browser cannot retrieve saved secrets or webhook URLs.

On a Hybrid Pi with an active management link, open **Alert Channels → Fallback email addresses** to see the last synced list and choose **Also email me** for a local copy. Change the list under **People → Site Access** on the central dashboard. Standalone and bench installations and older read-only links use local recipients under **People → Site Access**.

Use **Send test** for each enabled channel, then check the actual destination. An accepted message confirms the provider took the request. It does not confirm delivery to a person. Allow 20 seconds between tests of the same channel.

A standalone Pi cannot send alerts while it is powered down. To cover that case, keep an independently powered central dashboard with its own delivery channel and network path. It can alert after five minutes without a report and send recovery when reporting resumes. Configuring both dashboards for the same events can produce duplicate notifications.

## What runs

The node handles Bluetooth, optional RS485, per-unit storage and NUT independently of the local web service. The web service reuses the dashboard's HTTPS UI, accounts, two-factor authentication, alerts and history on the same Pi. Its node connection is loopback-only. A web service interruption leaves the node running. Notifications still require separately configured delivery providers.

The installer runs the services without elevated capabilities and blocks adapter resets by the upstream client. The application lives under `/opt/pecron-nut`. Private state under `/var/lib/pecron-nut` includes device keys, NUT credentials, dashboard data, certificates and per-unit history. Protect this directory and its backups. Only the generated configuration directory is published at the end of setup. A systemd path unit starts the node on initial publication and on subsequent boots.

Bluetooth-only units use fresh reported charge. A configured estimate of remaining Wh subtracts the margin in percentage points before multiplying by usable capacity. No cell protection or independently counted charge is available. NUT reports the actual reported percentage, with runtime derived from the conservative plan when available. Stale Bluetooth invalidates the grid and charge readings. During a known outage the existing NUT on-battery latch remains in effect. RS485 is strongly recommended for per-cell visibility and independent current counting. Losing a configured reader remains a fault.

## Optional e-paper display

The installer includes the Waveshare 3.97 inch black-and-white e-Paper HAT+ driver, 800 × 480 renderer, fonts and libraries. One panel serves all units on the Pi. Leave **Turn on the display** unchecked unless this exact panel is fitted. Monitoring works without a panel.

1. With power disconnected, fit the panel according to its instructions. Check that SPI0 CE0 and GPIO 17, 18, 24 and 25 are free.
2. In Setup or the Pi's **Admin → E-paper Display**, turn it on, select a layout, choose Standard or Rotated 180° and save. Only a **Pi admin** on that Pi can change this setting. If SPI is unavailable, the display service requests it again on first use.
3. Check the status in Admin. If a later restart is needed, schedule it when monitoring and NUT can pause. Changing display settings does not reboot the Pi. Compare the physical display with **Local Display** after the first refresh.

For a single main unit with RS485, choose one of these layouts. Count **HOST** as one pack. Six expansion packs bring the total to seven. Adding or disconnecting a pack never switches layouts.

| Layout | Packs shown | What to look for |
| --- | --- | --- |
| Current trends (default) | Up to 4 | Charging and discharging over the last hour |
| Cell bars | Up to 4 | Larger voltage charts, one column per pack |
| All-pack currents | Up to 7 | Aligned, one-hour current graphs on a shared scale |
| All-pack voltages | Up to 7 | One row per pack with a bar for each cell. The hollow bar marks the row's lowest cell. |

In **Cell bars** and **All-pack voltages**, all packs share one voltage scale. It spans at least 100 mV and stays steady through small fluctuations. It widens as needed to show every cell and, during an outage, the next applicable cell threshold as a dashed line. Check the voltage labels when comparing snapshots. Bar height shows voltage within the displayed range, not percentage charged. Changing the scale has no effect on shutdown settings.

In **Current trends** and **All-pack currents**, the dashed line marks zero amps. A trace above it means charging and a trace below it means discharging. The dot at the right marks a fresh reading. Missing readings leave gaps. All packs share an automatic scale based on the last hour, so check the amp labels when comparing snapshots taken at different times.

If more than four packs are present, the two four-pack views prioritize the pack with the lowest cell, then missing packs, then the widest cell spreads. All packs still contribute to monitoring. The compact rows keep the lowest cell voltage, cell number and spread in millivolts visible. A missing pack keeps its place and shutdown time estimates pause until fresh readings return. Bluetooth-only and multi-unit installations use separate summary screens.

In normal operation the panel shows one snapshot per minute. Load and grid watts are readings at the displayed time. Healthy links show OK. When a link fails, the panel shows the age of its last reading at the time of the snapshot. For current readings use the web Overview.

The worker checks for updates every second. A change of grid or link status can interrupt the minute wait. Outages and active shutdown or recovery countdowns allow changed frames every two seconds, subject to sensor and panel delays. Large screen changes can cause a full refresh once five minutes have passed since the previous one. Startup and recovery can force a full redraw sooner. The next changed frame after 150 partial updates also triggers a full refresh. At two-second spacing that takes just over five minutes. A 20-minute timer clears even an unchanged screen. These are application settings. Panel life at this cadence has not been established.

**Local Display** distinguishes the generated image, the last write attempt and the last confirmed refresh. **Working** means the panel's BUSY signal went from idle to busy and back during the update. Only a visual check can confirm the image is readable. An unchanged image can remain on the panel for some time between writes.

**Display not detected** means the service could not confirm a response. It retries after a minute. If no panel is fitted, turn it off in Admin. **Display error** indicates a timeout or service fault. Earlier software that only recorded writes cannot verify the panel response.

Disabling the display stops the panel process and leaves shared SPI enabled. E-paper can retain its last image without power. A settings backup saves the layout and orientation. Restore to a version that supports the saved layout. If the display was on, restore asks whether the HAT+ is fitted before starting the panel.

## Resetting the NUT monitor password

The NUT login is separate from your dashboard login. One reusable password for the user `monitor` covers every unit and shutdown group on this Pi, including older NUT IDs. The Pi saves it in a restricted file for NUT authentication. The web interface never shows the current password.

1. Plan a maintenance window with stable utility power. Disconnect all NUT clients and keep both controls disarmed. A disconnected client cannot receive a shutdown signal.
2. Sign in to the Pi's local dashboard as a **Pi admin**. Under **Admin → Unit Configuration**, reset the NUT monitor password. Save the new value in a password manager and confirm with your current dashboard password.
3. Update each client and verify its login. The new password works immediately. Unit IDs, shutdown settings and history stay the same.
4. Save a fresh encrypted backup. If paired, verify the new backup reaches the central dashboard. Restoring an earlier backup brings back the password from that snapshot.

## Moving to a replacement Pi

Use this procedure for a fresh SD card in the same Pi or for a different Pi. Allow a maintenance window when monitoring, NUT and local alerts can pause. Start with stable utility power, AC on and no shutdown or manual action in progress. Keep the original SD card, a pre-upgrade backup and its recovery key. Newer backups can contain settings that older releases cannot read.

1. On the original Pi, open **Admin → Dashboard mode → Settings and history backup**. Enable backups and store the recovery key separately. After the last settings change, check that recent readings are visible on the dashboard and download a fresh encrypted backup. The v0.2.0 backup format includes history. Older settings-only backups restore without history. If you are swapping cards, shut down the Pi and disconnect power before replacing the card.
2. Install this release or a compatible newer version on the replacement Pi. Complete the new admin password, authenticator enrollment and recovery codes. Choose **A replacement Pi** before completing unit setup. There is no need to set up the other users first.
3. Open the backup with the separate key. Check the units, history counts and date range, NUT access network, clock, display orientation and alert channels. Reassign the RS485 adapters. A shared plan with lowest-cell triggers needs an adapter for every unit. Units with measured capacities or migrated calibration also require RS485. Choose Bluetooth only where offered. Disconnect the original Pi before applying. Two monitors could compete for the same Bluetooth units.
4. Check the readings and keep shutdown and AC control disarmed. [Refresh the Bluetooth switch map](#bluetooth-switch-readings) for each unit before using AC control. The backup preserves switch field numbers but omits proof that the AC field is writable. Check the local address used by NUT clients and the dashboard address used in alerts. Alert delivery can resume immediately. Verify the recipients and send a test when appropriate.
5. In Admin, set a new password for each additional user who needs access. They must set up two-factor sign-in again if previously enrolled or required by their role. Sign-in passwords, hashes, authenticator seeds, recovery codes, sessions and previous pairing credentials never enter the export. The replacement keeps its own certificate and owner sign-in.
6. For Hybrid, use a [replacement invitation](DASHBOARD-PAIRING-PLAN.md#pair-a-pi). Confirm that recent readings and history arrive under the intended units. Check the synced recipients under **Alert Channels**. Review the [protection checklist](#choosing-shutdown-points) separately.

If verification fails, leave protection disarmed. With stable utility and no active power action, shut down the replacement before returning to the original Pi or card. Check the hardware connections, network address, readings, NUT groups and alert delivery again. An accepted replacement invitation can revoke the old link. Check central reporting and pair again if needed. Data recorded after the backup may differ between installations.

Downloads use `<hostname>-recovery-key-YYYYMMDD.json` and `<hostname>-backup-YYYYMMDD.pnut`. The date is the download date. Both dashboards use the source Pi’s short hostname, falling back to `pecron` if the name is missing or invalid. Filenames are visible even when the backup is encrypted. You can rename existing files without affecting restore. A matching name alone does not prove that a key belongs to a backup.

The backup includes device and NUT keys and saved notification credentials, even for disabled channels. Protect the two files separately. For an existing central dashboard, follow the [replacement invitation steps](DASHBOARD-PAIRING-PLAN.md#replace-a-failed-pi).

### History coverage

Each download captures the local dashboard's retained minute readings (including any cell data), events, daily totals and outage flags for the configured units. The time range in setup covers minute readings. Daily totals can go back further. Local timestamps stay unchanged, so set the replacement to the same time zone. Check Battery History and Events for each unit after restore, then check that new readings appear alongside the old ones.

The dashboard normally syncs once a minute. Readings still waiting for sync and anything recorded after the snapshot are outside the file. Download regularly and keep the last known good copy until you verify its replacement. The encrypted file limit is 32 MiB. Oversize exports fail without trimming history. Use a replacement release with history support for these files.

Only the local dashboard's historical tables are restored. The new monitoring service starts with fresh readings and counters. Audit logs, active incidents, scheduled maintenance, pending actions and live power state stay behind. Normal retention applies immediately.

## Pi usage

On **Overview**, the Pi card shows uptime, CPU activity across all cores, RAM used out of the total visible to Linux, and CPU temperature. Used RAM excludes memory Linux reports as available to applications. CPU usage needs two samples, about 30 seconds apart.

The three graphs share the selected history period and time axis. Each minute stores the average, minimum and maximum. RAM percentages use the memory total at the time of measurement, even after a move to another Pi. Metrics that older software did not record start with the first available reading after the upgrade.

The badge summarizes the Pi's power and thermal flags. Active undervoltage or throttling takes priority in red. Yellow indicates a CPU frequency cap, a soft temperature limit or a previous issue during this boot. Check **Diagnostics** for the complete flags. Missing readings cannot confirm the Pi is healthy.

## RS485 adapter discovery

During first-run setup, **Autofind** refreshes the USB serial dropdown for every unit. Select the adapter wired to that unit. You can mix RS485 and Bluetooth-only units. Setup never assigns the last adapter by elimination.

### Add or replace an adapter after setup

1. Sign in as a **Pi admin** on the Pi. Under **Admin → Unit Configuration**, find the unit and choose **Bluetooth + RS485**. Leave the existing Bluetooth connection in place.
2. Run **Autofind** and select the adapter. If you have more than one, use **Identify by plugging it in** as described below.
3. Select **Test connection**. The monitor listens for valid pack replies without transmitting. Check the cable and pack count against the intended unit. Pack readings alone cannot identify which unit you connected.
4. Choose **Apply changes** within five minutes and confirm. The Pi checks the connection again before switching. Both controls must be disarmed and grid power must be available. Bluetooth and NUT continue running.
5. Check **Overview** and **Cells** for fresh readings. Adding or replacing an adapter starts a new independent charge estimate. It needs a fresh full-charge reference. The readings cannot fill in earlier cell history.

The dashboard shows the main unit (`FF`) as **HOST** and expansion packs (`00`, `01`, `02`) as **EB 0**, **EB 1**, **EB 2**. Pack numbers stay the same when another pack is missing. The Bluetooth percentage beside each RS485 reading comes from the matching pack number. A dash means there is no unique match or no reading. Diagnostics and CSV exports can still show the original addresses.

If plugging in a second identical adapter changes the list to USB ports, first apply **Bluetooth only** on the unit using the original adapter. Leave both adapters plugged into their own USB ports, then test and assign each port to its unit.

To remove the adapter or move it to another unit, select **Bluetooth only** and apply before unplugging it. Unplugging alone leaves a configured reader fault. Existing history stays with the unit. Download a fresh encrypted backup after changing connections or retiring IDs. On a replacement Pi, confirm adapter assignments during restore.

To identify a cable, choose **Identify by plugging it in** on the corresponding unit. Unplug its **USB end** from the setup Pi and confirm that step. Plug in just that adapter and check again. Confirm the proposed assignment. Leave the first adapter connected and repeat for the second unit. Changing only the cable at the Pecron end does not change the USB list.

The web service reads Linux USB serial metadata without opening a serial port. Other USB serial devices may appear. Only select known adapters and leave unrelated devices alone. If the wiring is uncertain, use Bluetooth only.

Setup prefers a unique serial ID. Without one it uses a persistent USB socket path. Keep those adapters in the same sockets. If plugging in an identical adapter changes the first choice to a socket label, recheck both assignments with both connected. The Pi checks the selections again when saving and rejects unavailable or duplicate ports.

### Pack capacities

On the Pi, open **Admin → Unit Configuration → Pack capacities**. Match HOST and each expansion address to its physical pack. The default is 75 Ah per pack. At 51.2 V, 75 Ah corresponds to 3,840 Wh and 60 Ah to 3,072 Wh. You can choose the matching label rating for each pack.

After three matching, fresh RS485 readings, the Pi shows the likely pack size when it recognizes the value from the battery management system (BMS). For example, an E3800 HOST or expansion in the 3,840 Wh class can report 3,650 Wh. A 3,072 Wh expansion can report 3,070 Wh. The difference alone tells you nothing about battery wear. Check the label if you need to confirm the exact pack.

An F5000 HOST has reported 4,900 Wh for the 5,120 Wh class. On any host, an expansion reporting exactly 4,900 Wh gets the same size hint marked **unconfirmed**. This assumes the EB5000 follows the F5000 HOST. A physical EB5000 reading is still needed to verify the match. When you select this expansion's BMS value, Admin warns if the setup total differs from the charge estimate, even if the setup total matches the suggested label sizes.

Autofill uses the exact BMS reading for each pack, so a pack reporting 3,650 Wh fills in 3,650 Wh. You can mix those choices with manual ratings. Nothing changes until you confirm and save. A changed reading needs review and cannot silently replace a saved choice. Measured and migrated calibrations take priority and show these readings for comparison only.

The BMS value is an energy weight. It may differ from the label and from energy delivered to AC loads. The counter converts a saved BMS value to equivalent Ah at 51.2 V. With RS485 and any BMS choice, the smaller of the pack total and setup energy limits the shutdown point editor. Check both active and pending points if a smaller capacity is refused.

**Experimental BMS readings** shows the possible charge flag and counter from page 03. Compare the counter change with discharge in Ah over the same window of up to ten minutes. A gap over ten seconds, a change in reported capacity or a counter decrease starts a new window. The scale and rollover behavior are unconfirmed. Neither field affects charge estimates, shutdown or AC control.

With every pack reporting, both controls disarmed, normal utility power and no NUT clients logged in to this unit, review the total and confirm the change. The Pi keeps the accumulated amp-hours and recalculates the percentages, including the counted charge shown to NUT. Earlier history stays unchanged.

If a pack stops reporting, check its connection first. If you deliberately removed a pack, apply **Bluetooth only**, then add the adapter again. This starts a new count that needs a fresh full charge. Check the saved ratings against the current pack addresses and save the corrected list. Ratings stay in settings and encrypted backups even while Bluetooth only is selected. They have no effect on Bluetooth-only estimates.

The total in setup is the usable energy for the whole unit. It can be lower than the sum of the ratings. Bluetooth-only estimates use that total. In standalone practice mode it also caps the energy estimate with RS485. Changing pack ratings leaves the setup value and shutdown points alone.

Download a new encrypted backup after saving. Restoring a backup with per-pack ratings requires software that supports those settings. Reconfirm adapter assignments on the replacement Pi.

For the pack limits of each [e-paper layout](#optional-e-paper-display), count the main unit as one pack. Open **Cells** on the dashboard to see every pack.

## Check usable capacity before production

Use **Admin → Unit Configuration → Capacity test** on the local Pi. Each main unit needs its own RS485 adapter and fresh Bluetooth readings. Check that HOST and every connected expansion pack are listed under the right unit. A pack address identifies a position and cannot prove that the physical battery is unchanged.

**Run this only on a supervised bench.** Allow several hours. Use an isolated test load and independent power for the Pi and network. Keep both controls disarmed and disconnect NUT clients. Anything on the unit's AC outlets will lose power during a full test. The dashboard only observes the test. It cannot disconnect or restore utility power, even if you press Stop.

1. With utility and AC output on, select the unit and start a **Reserve check** or **Full test**. Confirm the bench conditions. Wait for Ready. Each pack must maintain an average cell voltage of at least 3.50 V with less than 0.5 A of current in either direction for a minute.
2. Use the normal bench input controls to remove utility power from that unit. Leave the AC output on. Check that the test shows Running and that the unit is supplying the load.
3. For a **Reserve check**, restore utility when the lowest discharging cell reaches 3.10 V. The screen shows the Ah and Wh delivered to that point. Those figures exclude the remaining reserve and cannot be saved as full capacity.
4. For a **Full test**, observe the unit until it switches its own AC output off. The Pi needs a recent discharging cell reading of 2.85 V or lower and two Bluetooth readings with utility absent, AC off and zero output watts. A lost connection alone cannot verify cutoff.
5. Restore utility when the test ends, fails or is stopped. Check AC output and monitoring. If you lost visibility, recover the bench first. Never continue a discharge just to obtain a reading.
6. Wait for normal monitoring to resume. A simulated shutdown can keep the recovery timer running after utility returns. Only save a completed full test if you witnessed automatic cutoff and power is stable again. Review each pack's Ah and Wh first. Save uses the measured Ah for that unit's charge counter. The energy estimate uses 50.9 V or the migrated plan's nominal voltage and remains limited by the configured usable Wh. Shutdown points and the reserve stay unchanged. If a point exceeds the measured limit after the safety margin, review that plan before saving. Download a fresh encrypted backup.

The Pecron reference values describe the monitoring software. They do not change the unit's own protection settings. The full graph ranges are 45–57 V for the pack and 2.85–3.65 V for cells, with room for readings outside those ranges.

Unsaved tests are held in monitoring memory. A monitoring restart loses the run. Missing readings, a changed pack list, a return to charging or an early return of utility can invalidate it. Keep the same physical packs and an assigned RS485 adapter after saving a measurement. On a replacement Pi, review the measured capacities and reassign the adapter before restoring. A fresh full charge establishes the new charge count.

Before changing packs, clear the measured capacities for that unit in **Capacity test**. This returns a standard installation to its original ratings and makes manual ratings and Bluetooth-only mode available again. A migrated load-based plan returns to its preserved calibration and still requires its original pack inventory and RS485 adapter.

## Check your setup

- On **Overview**, confirm each power station has a fresh Bluetooth reading. If you use RS485, check that the pack readings belong to the correct unit.
- For multiple units, check that readings stay fresh on all of them as you add each one. There is no established maximum number of units per Pi.
- Check the NUT identifiers against the shutdown groups on each client. Keep the system in practice mode while testing.

The installer adds the web service to the Bluetooth group only when the packaged BlueZ policy explicitly denies default access and allows that group. This group grants broader Bluetooth access than discovery alone. An unrecognized policy leaves permissions unchanged.

See [third-party notices](../THIRD_PARTY.md) for the Bluetooth dependency and bundled assets.
