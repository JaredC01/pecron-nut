# pecron-dashboard: build from the pecron-nut folder (it needs node/static too):
#   docker build -f dashboard/Dockerfile -t pecron-dashboard .
FROM python:3.13-slim

RUN apt-get update && apt-get install -y --no-install-recommends openssl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY dashboard/app/ /app/
COPY node/static/ /app/common/
COPY node/spreadstats.py /app/spreadstats.py
COPY node/history_windows.py /app/history_windows.py
COPY node/stamp.py /app/stamp.py
COPY dashboard/config.example.ini /app/config.example.ini

ENV PNUT_DATA=/data PNUT_COMMON=/app/common PYTHONUNBUFFERED=1
VOLUME /data
EXPOSE 8443

# Runs as root inside the container (the usual Unraid setup), so a freshly
# created appdata folder is always writable for the database and certificate.

HEALTHCHECK --interval=60s --timeout=10s --start-period=30s \
  CMD python -c "import ssl,urllib.request; urllib.request.urlopen('https://127.0.0.1:8443/login', context=ssl._create_unverified_context(), timeout=5)" || exit 1

LABEL net.unraid.docker.webui="https://[IP]:[PORT:8443]/"

# First start copies the example config; every start rewrites the icon Unraid shows.
# A script file, not an inline sh -c: Unraid's Tailscale hook re-splits the command on spaces.
COPY dashboard/start.sh /app/start.sh
CMD ["sh", "/app/start.sh"]
