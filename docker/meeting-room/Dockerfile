# ─────────────────────────────────────────────────────────────────
# Hermes Meeting Room — standalone container
# Runs only the meeting-room HTTP server (port 8790).
# No dashboard, no gateway, no TUI, no npm.
#
# Build (from hermes-agent repo root):
#   docker build -f docker/meeting-room/Dockerfile -t hermes-meeting-room .
#
# Run:
#   docker run -d --name hermes-meeting-room \
#     --env-file docker/meeting-room/.env \
#     -p 127.0.0.1:8790:8790 \
#     hermes-meeting-room
# ─────────────────────────────────────────────────────────────────

FROM python:3.11-slim

# ── System deps ───────────────────────────────────────────────────
RUN apt-get update && apt-get install -y --no-install-recommends \
        gcc libffi-dev \
    && rm -rf /var/lib/apt/lists/*

# ── Non-root user ─────────────────────────────────────────────────
RUN useradd -u 1000 -m -s /bin/sh hermes
WORKDIR /app

# ── Python deps (cached layer) ────────────────────────────────────
COPY docker/meeting-room/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

# ── Source: only the adapters package ─────────────────────────────
# We copy the whole adapters/ tree so internal imports resolve
# (adapters.meeting_room.council.* etc.)
COPY adapters/ ./adapters/

# ── Runtime ───────────────────────────────────────────────────────
ENV PYTHONUNBUFFERED=1
ENV PYTHONPATH=/app
ENV AZZCO_DATA_ROOT=/app/data
ENV MEETING_ROOM_REQUIRE_TOKEN=true

USER hermes
EXPOSE 8790

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8790/health', timeout=3).read()" || exit 1

CMD ["uvicorn", "adapters.meeting_room.server:app", \
     "--host", "0.0.0.0", "--port", "8790", \
     "--workers", "1", "--log-level", "info"]
