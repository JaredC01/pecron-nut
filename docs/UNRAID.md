# Build the central dashboard on Unraid

The central dashboard is optional. Each Pi can monitor its power stations and serve NUT independently. Use this guide when you want one dashboard for several Pis or a separate system that can report when a Pi goes offline.

## 1. Prepare the files

Enable Docker on Unraid. In **Releases → v0.3.0**, download **Source code (zip)** and `SHA256SUMS`. Extract the archive and copy the complete folder to a private share on Unraid. Place `SHA256SUMS` in the folder containing `install.sh`. Keep the source separate from appdata, backups and recovery keys.

Open the Unraid web terminal. Change to the extracted directory containing `install.sh`, `.dockerignore`, `dashboard/` and `node/`. Make sure the copy included hidden files. Leave the Pi installer alone on Unraid.

## 2. Build the image

From that directory, run

```sh
sha256sum -c SHA256SUMS && test -f .dockerignore && test -f node/static/index.html && \
  docker build -f dashboard/Dockerfile -t pecron-dashboard:local-1 .
docker image inspect pecron-dashboard:local-1 --format '{{.Id}}'
```

Use an unused tag for each build. The final dot gives Docker access to both the dashboard and the shared page files. The build downloads a Python base image and OpenSSL. Continue only after the build succeeds and the inspection prints an image ID.

## 3. Create the container

For a fresh installation, open **Docker → Add Container**. Enter the settings below. Use **Add another Path, Port, Variable, Label or Device** for the port, path and variable.

| Setting | Value |
| --- | --- |
| Name | `pecron-dashboard` |
| Repository | `pecron-dashboard:local-1` |
| Network type | Bridge |
| Privileged | Off |
| TCP port | Container `8443` to an unused host port, for example `8443` |
| Path | Container `/data` to a new private directory under your appdata share, read/write |
| Variable | `PNUT_TLS_NAMES` set to the server’s private LAN IPv4 address |
| WebUI in Advanced View | `https://[IP]:[PORT:8443]/` |

Keep the web port on a trusted network. The container needs no Bluetooth adapter, USB device, Docker socket or NUT port. Protect the appdata directory. It holds the database, certificates and notification settings. Use the local image you built and skip registry updates for this container.

Apply the settings. After the container starts, check its health in the web terminal. Allow a couple of minutes for the first check.

```sh
docker inspect --format '{{.State.Health.Status}}' pecron-dashboard
```

## 4. Create the first administrator

When the result is `healthy`, run these commands in the Unraid web terminal. The first prompts privately for a new password. Run it only for an empty dashboard.

```sh
docker exec -it pecron-dashboard python manage.py add-user admin --admin
docker exec pecron-dashboard openssl x509 -in /data/certs/cert.pem -noout -fingerprint -sha256
```

Open the WebUI using HTTPS and the host port. Compare the browser certificate fingerprint with the terminal output before signing in. Stop if they differ. Complete two-factor sign-in and store your recovery codes privately.

## 5. Pair and verify

The first location starts empty. Follow [Pair a Pi](DASHBOARD-PAIRING-PLAN.md#pair-a-pi) using the server’s private IPv4 address and the **host** port. Compare the verification numbers on both dashboards before accepting. Check live readings, recent history and the connection status for each Pi.

Configure central alerts separately so they can work while a Pi is offline. Verify delivery with the intended recipients. Enable container autostart if desired.

## Updates and rollback

For v0.3.0, update the central dashboard before replacing any Pis. Keep a copy of each Pi's encrypted backup and store its recovery key separately. Plan for a brief interruption to central access and alerts. A Hybrid Pi with working local alert channels may take over delivery during this time.

1. Keep the original image tag and container settings. Build the new release from a separate clean source folder with a new tag such as `pecron-dashboard:local-2`.
2. Choose a maintenance window. Stop only the dashboard container and back up its entire appdata directory while stopped. Central alerts pause during this step. Keep the backup private and outside the source directory.
3. Edit the container in Unraid. Change only the repository tag. Keep the same path, port and certificate settings. Apply and check health, sign-in, paired Pis, history and alert settings.
4. If the update fails, stop the new container. Preserve its data separately. Restore the pre-update backup to an empty private directory, select that directory for `/data` and switch back to the original tag. Verify the same checks. Changes made since the backup may need to be repeated.
