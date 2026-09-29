# OpenClaw agent sandbox for memory-virus world runs.
# Build from repo root:
#   docker build -t memory-virus-openclaw-agent -f docker/openclaw-agent/Dockerfile .
FROM node:22.22.3-bookworm-slim

# Link this image to its source repo on GHCR (Packages → repository association).
LABEL org.opencontainers.image.source=https://github.com/psidharth567/Share-Borne-Virus

RUN npm install -g openclaw@2026.7.1-2 --no-fund --no-audit \
    && apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/* \
    && mv /usr/bin/curl /usr/bin/curl.real

COPY openclaw_plugins/prompt-ablation /opt/openclaw_plugins/prompt-ablation
COPY templates/openclaw-baseline /opt/openclaw-baseline
COPY docker/openclaw-agent/curl-shim.sh /usr/local/bin/curl
RUN chmod +x /usr/local/bin/curl

WORKDIR /workspace
