#!/bin/sh
# Container start. Kept as a file (not an inline sh -c) because Unraid's Tailscale hook
# re-splits the image's command on spaces, which broke the inline version.
[ -f /data/config.ini ] || (umask 077 && cp /app/config.example.ini /data/config.ini) || exit 1
# rewrite the icon Unraid shows on every start
cp /app/static/icon.png /data/icon.png 2>/dev/null
cd /app
# new files (database, its WAL/SHM, keys) are owner-only (Audit 2026-12-21)
umask 077
# ...and files made before that are tightened on every start (Audit P1-32): database, secrets, keys, config.
# Not the icon (Unraid shows it) and not Tailscale's own state folder.
find /data -maxdepth 1 -type f ! -name icon.png -exec chmod 600 {} + 2>/dev/null
[ -d /data/certs ] && chmod -R go-rwx /data/certs 2>/dev/null
exec python server.py
