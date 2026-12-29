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
3. After the Pi restarts, open the saved HTTPS address on a trusted LAN. Compare the certificate fingerprint with your saved copy before entering credentials. Stop if it differs. Sign in as `admin`, replace the password, sign back in, enroll an authenticator and save the recovery codes. The Pi stores a password hash. The setup endpoint requires a global administrator who has completed this process.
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

   Standalone opens Overview. Managed and Hybrid open Admin to finish pairing. A replacement restore opens Admin for the recovery checklist.

   **Initializing monitoring** appears for up to one minute after setup while the Pi collects its first readings. The grid status needs two matching Bluetooth readings. An outage or a fault such as a stopped NUT server still appears during startup. Monitoring and notification timers run throughout this period.
10. With NUT enabled, open **Admin → Shutdown Points** as a global administrator. Enter the full load per unit and the safety margin. Set a trigger for each group and a reserve. **Shutdown time required** is how many minutes the group needs to finish shutting down after receiving the signal. Allow enough time for its slowest client.

## Names and NUT connection IDs

Overview shows the UPS name and short code together. In **Admin → Unit Configuration**, copy the complete ID for each enabled shutdown group. For example, a unit with code `SRU1` and the original groups offers `SRU1-hosts` and `SRU1-infra`. The central dashboard shows a read-only inventory for sites you administer.

On a standalone Pi, a global administrator can edit the location name and code, UPS names and UPS short codes. Review the old and new IDs and confirm within ten minutes. If the settings changed during review, reload them and check again. Wait until the monitor picks up the changes before configuring clients with a new ID.

Existing clients keep working with previous IDs. NUT discovery lists the current IDs once. Move each client to the new ID for its shutdown group, including clients that are temporarily offline.

In the Pi's **Admin → Unit Configuration**, choose **Remove** beside a previous NUT ID once all clients have moved. The Pi blocks removal while a client is logged in with that ID. It cannot detect disconnected clients or software that only reads status without logging in. Removing one ID leaves the other groups alone. The old code stays reserved for that unit. Making it the current short code again reactivates its IDs. Up to 32 previous codes can serve clients at once.

The original location and unit IDs still identify history, outages, data directories and API routes. Renaming keeps the same physical units, shutdown groups, thresholds and monitor credentials. Include `configured/identity.json` in backups after editing names or codes.

## Bluetooth switch readings

During Pecron sign-in, verification and setup request the selected product's AC and DC switch field numbers. Only the two read-only numbers are retained with the unit. The encrypted settings backup includes them. File imports and older installations can use generic field numbers until a product map is available.

For an existing unit, open **Admin → Unit Configuration** on the local Pi. Select **Get product map** or **Refresh map** for that unit and sign in to Pecron once. The Pi checks the full device key. A successful refresh takes effect during ordinary Bluetooth polling. An unsuccessful lookup leaves the previous mapping intact. The account password is never saved. Refreshing leaves device keys, NUT IDs, history and power settings alone.

If a switch reports off while its output meter shows positive power or voltage, the interface flags a conflict. Treat the outlets as live. Check the unit directly before relying on its switch state. A verified Bluetooth connection only confirms communication. While AC readings disagree, the Pi blocks AC commands and withholds switch confirmation. Grid monitoring and NUT staging continue. A zero-watt reading alone does not indicate an off switch.

## Choosing shutdown points

Each group and the reserve has its own unit selector. You can use different units in different rows.

* **Runtime remaining** opens by default. It estimates minutes to empty at the configured full load, including the energy kept in reserve. The estimate assumes 90% efficiency. At 900 W, a 60-minute point represents 1,000 Wh. With 500 Wh in reserve, that leaves about 30 minutes before the simulated AC cut at that load.
* **Battery %** uses the smallest configured unit's full usable capacity. On a 5,000 Wh system, 20% represents 1,000 Wh. The Pi subtracts the safety margin from Bluetooth charge readings when it lacks a counted estimate, so the percentage shown on the unit can be higher when a point is reached.
* **Wh** sets the remaining energy directly.

Saving stores fixed points rounded to whole Wh. Switching views preserves the exact stored values. Actual runtime varies with load. NUT reports time until the individual group's trigger. Points must decrease in setup order, stay above reserve and fit within the smallest unit's capacity after margin. Each unit evaluates the same points against its own energy. Until configured, NUT provides status without group runtime estimates.

**Reserve** sets aside battery energy to keep the Pi running from the Pecron's DC output after the AC outlets turn off. Other DC loads share that energy. The minutes shown for the reserve assume full load. How long the Pi can keep running depends on actual DC use.

With automatic AC control armed, a Pi that stays powered and connected can restore AC once grid power has stayed stable for the configured interval and the minimum off time has elapsed. If the battery runs down completely and the Pi loses power, you may need to restore DC and start the Pi manually.

These points are for **practice only**. The Pi records when each group would be told to shut down. Saving points cannot send forced shutdown signals or switch AC. During normal operation the running monitor picks up edits when grid power and AC are on and the system is idle. This setup flow is for fresh installations. It does not rewrite existing installations or migrate previous sizing plans.

## Alert channels

Sign in to the HTTPS interface as a global administrator and open **Admin → Alert channels**. Each dashboard stores its own settings for all sites it monitors. The standalone Pi also offers these controls during first run. A dashboard with every channel off still shows incidents in the browser. Account email addresses are optional when email delivery is off.

* **Microsoft Graph** uses the existing application registration and sender mailbox. Enter the directory and application IDs, client secret value, optional expiration date and sender address. The application must already have permission to send from that mailbox. Existing Graph configurations load automatically.
* **SMTP** works without Microsoft 365. Enter the server, port, sender and either STARTTLS or implicit TLS. Supply the username and password if the relay requires authentication. The certificate must be trusted. The client stops if it cannot establish TLS.
* **Pushover** uses an application token and delivery group key. Acknowledge pending emergency alerts before changing the keys.
* **Webhook** sends JSON to a trusted HTTPS receiver, such as a Home Assistant notification automation. Each payload includes `event`, `site`, `kind`, `incident`, `title`, `message` and `time` (Unix seconds). The sender attempts each incident level once and does not follow redirects. Configure the receiver for notifications only. A test makes a real POST with `event` set to `test`.

**Dashboard link** is optional in Setup and **Admin → Alert Channels**. Pushover and email can deliver alerts with no dashboard address. Choose **Automatic** to use a configured or discovered address, **Custom address** to enter an HTTPS address, or **No link** to omit it. **Use this address** fills in the current HTTPS address. Save separately. Use just the address and optional port, without a path, login, query or fragment. Recipients can see this address and need a network route to open it. Saving a local address does not enable remote access. The setting stays on this dashboard and takes effect on the next message.

Choose one email provider per dashboard. Switching replaces the previous provider settings. Turning a channel off keeps its saved settings for reuse. Protect the dashboard data directory and backups as they contain delivery credentials. The browser cannot retrieve saved secrets or webhook URLs.

Check recipients under **Users and site access** for each site. Use **Send test** for each enabled channel, then check the actual destination. An accepted message confirms the provider took the request. It does not confirm delivery to a person. Allow 20 seconds between tests of the same channel.

A standalone Pi cannot send alerts while it is powered down. To cover that case, keep an independently powered central dashboard with its own delivery channel and network path. It can alert after five minutes without a report and send recovery when reporting resumes. Configuring both dashboards for the same events can produce duplicate notifications.

## What runs

The node handles Bluetooth, optional RS485, per-unit storage and NUT independently of the local web service. The web service reuses the dashboard's HTTPS UI, accounts, two-factor authentication, alerts and history on the same Pi. Its node connection is loopback-only. A web service interruption leaves the node running. Notifications still require separately configured delivery providers.

The installer runs the services without elevated capabilities and blocks adapter resets by the upstream client. The application lives under `/opt/pecron-nut`. Private state under `/var/lib/pecron-nut` includes device keys, NUT credentials, dashboard data, certificates and per-unit history. Protect this directory and its backups. Only the generated configuration directory is published at the end of setup. A systemd path unit starts the node on initial publication and on subsequent boots.

Bluetooth-only units use fresh reported charge. A configured estimate of remaining Wh subtracts the margin in percentage points before multiplying by usable capacity. No cell protection or independently counted charge is available. NUT reports the actual reported percentage, with runtime derived from the conservative plan when available. Stale Bluetooth invalidates the grid and charge readings. During a known outage the existing NUT on-battery latch remains in effect. RS485 is strongly recommended for per-cell visibility and independent current counting. Losing a configured reader remains a fault.

## Optional e-paper display

The installer includes the Waveshare 3.97 inch black-and-white e-Paper HAT+ driver, 800 × 480 renderer, fonts and libraries. One panel serves all units on the Pi. Leave **Turn on the display** unchecked unless this exact panel is fitted. Monitoring works without a panel.

1. With power disconnected, fit the panel according to its instructions. Check that SPI0 CE0 and GPIO 17, 18, 24 and 25 are free.
2. In Setup or the Pi's **Admin → E-paper Display**, turn it on, choose Standard or Rotated 180° and save. Only a global administrator on that Pi can change this setting. If SPI is unavailable, the display service requests it again on first use.
3. Check the status in Admin. If a later restart is needed, schedule it when monitoring and NUT can pause. Changing display settings does not reboot the Pi. Compare the physical display with **Local Display** after the first refresh.

**Local Display** distinguishes the generated image, the last write attempt and the last confirmed refresh. **Working** means the panel's BUSY signal went from idle to busy and back during the update. Only a visual check can confirm the image is readable. An unchanged image can remain on the panel for some time between writes.

**Display not detected** means the service could not confirm a response. It retries after a minute. If no panel is fitted, turn it off in Admin. **Display error** indicates a timeout or service fault. Earlier software that only recorded writes cannot verify the panel response.

Disabling the display stops the panel process and leaves shared SPI enabled. E-paper can retain its last image without power. A settings backup saves the orientation. If the display was on, restore asks whether the HAT+ is fitted before starting the panel.

## Moving to a replacement Pi

1. On the original Pi, open **Admin → Dashboard mode → Settings and history backup**. Enable backups and store the recovery key separately. After the last settings change, check that recent readings are visible on the dashboard and download a fresh encrypted backup. An existing recovery key still works. Earlier backup files contain no history.
2. Install this release or a compatible newer version on the replacement Pi. Complete the new admin password, authenticator enrollment and recovery codes. Choose **A replacement Pi** before completing unit setup. There is no need to set up the other users first.
3. Open the backup with the separate key. Check the units, history counts and date range, NUT access network, clock, display orientation and alert channels. Reassign the RS485 adapters if fitted. Disconnect the original Pi before applying. Two monitors could compete for the same Bluetooth units.
4. Check the readings and keep shutdown and AC control disarmed. Check the local address used by NUT clients and the dashboard address used in alerts. Alert delivery can resume immediately. Verify the recipients and send a test when appropriate.
5. In Admin, set a new password for each additional user who needs access. They must set up two-factor sign-in again if previously enrolled or required by their role. Sign-in passwords, hashes, authenticator seeds, recovery codes, sessions and previous pairing credentials never enter the export. The replacement keeps its own certificate and owner sign-in.

The backup includes device and NUT keys and saved notification credentials, even for disabled channels. Protect the two files separately. For an existing central dashboard, follow the [replacement invitation steps](DASHBOARD-PAIRING-PLAN.md#replace-a-failed-pi).

### History coverage

Each download captures the local dashboard's retained minute readings (including any cell data), events, daily totals and outage flags for the configured units. The time range in setup covers minute readings. Daily totals can go back further. Local timestamps stay unchanged, so set the replacement to the same time zone. Check Battery History and Events for each unit after restore, then check that new readings appear alongside the old ones.

The dashboard normally syncs once a minute. Readings still waiting for sync and anything recorded after the snapshot are outside the file. Download regularly and keep the last known good copy until you verify its replacement. The encrypted file limit is 32 MiB. Oversize exports fail without trimming history. Use a replacement release with history support for these files.

Only the local dashboard's historical tables are restored. The new monitoring service starts with fresh readings and counters. Audit logs, active incidents, scheduled maintenance, pending actions and live power state stay behind. Normal retention applies immediately.

## RS485 adapter discovery

During first-run setup, **Autofind** refreshes the USB serial dropdown for every unit. Select the adapter wired to that unit. You can mix RS485 and Bluetooth-only units. Setup never assigns the last adapter by elimination.

### Add or replace an adapter after setup

1. Sign in as a global administrator on the Pi. Under **Admin → Unit Configuration**, find the unit and choose **Bluetooth + RS485**. Leave the existing Bluetooth connection in place.
2. Run **Autofind** and select the adapter. If you have more than one, use **Identify by plugging it in** as described below.
3. Select **Test connection**. The monitor listens for valid pack replies without transmitting. Check the cable and pack count against the intended unit. Pack readings alone cannot identify which unit you connected.
4. Choose **Apply changes** within five minutes and confirm. The Pi checks the connection again before switching. Both controls must be disarmed and grid power must be available. Bluetooth and NUT continue running.
5. Check **Overview** and **Cells** for fresh readings. Adding or replacing an adapter starts a new independent charge estimate. It needs a fresh full-charge reference. The readings cannot fill in earlier cell history.

The dashboard shows the main unit (`FF`) as **HOST** and expansion packs (`00`, `01`, `02`) as **EB 0**, **EB 1**, **EB 2**. Pack numbers stay the same when another pack is missing. The Bluetooth percentage beside each RS485 reading comes from the matching pack number. A dash means there is no unique match or no reading. Diagnostics and CSV exports can still show the original addresses.

The e-paper display has space for three cell charts. With more packs, it prioritizes the main unit and the packs containing the lowest and highest cell voltages. Open **Cells** on the dashboard to see every pack.

If plugging in a second identical adapter changes the list to USB ports, first apply **Bluetooth only** on the unit using the original adapter. Leave both adapters plugged into their own USB ports, then test and assign each port to its unit.

To remove the adapter or move it to another unit, select **Bluetooth only** and apply before unplugging it. Unplugging alone leaves a configured reader fault. Existing history stays with the unit. Download a fresh encrypted backup after changing connections or retiring IDs. On a replacement Pi, confirm adapter assignments during restore.

To identify a cable, choose **Identify by plugging it in** on the corresponding unit. Unplug its **USB end** from the setup Pi and confirm that step. Plug in just that adapter and check again. Confirm the proposed assignment. Leave the first adapter connected and repeat for the second unit. Changing only the cable at the Pecron end does not change the USB list.

The web service reads Linux USB serial metadata without opening a serial port. Other USB serial devices may appear. Only select known adapters and leave unrelated devices alone. If the wiring is uncertain, use Bluetooth only.

Setup prefers a unique serial ID. Without one it uses a persistent USB socket path. Keep those adapters in the same sockets. If plugging in an identical adapter changes the first choice to a socket label, recheck both assignments with both connected. The Pi checks the selections again when saving and rejects unavailable or duplicate ports.

## Check your setup

- On **Overview**, confirm each power station has a fresh Bluetooth reading. If you use RS485, check that the pack readings belong to the correct unit.
- For multiple units, check that readings stay fresh on all of them as you add each one. There is no established maximum number of units per Pi.
- Check the NUT identifiers against the shutdown groups on each client. Keep the system in practice mode while testing.

The installer adds the web service to the Bluetooth group only when the packaged BlueZ policy explicitly denies default access and allows that group. This group grants broader Bluetooth access than discovery alone. An unrecognized policy leaves permissions unchanged.

See [third-party notices](../THIRD_PARTY.md) for the Bluetooth dependency and bundled assets.
