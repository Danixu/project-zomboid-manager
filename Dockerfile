# syntax=docker/dockerfile:1
#
# Project Zomboid Manager (Django) ON TOP of a real PZ dedicated server.
#
# Base image already ships a Project Zomboid dedicated server (SteamCMD,
# app 380870) at ${STEAMAPPDIR} (/home/steam/pz-dedicated), runs as `steam`,
# Debian-based. We add Python 3 + pip + a virtualenv, install our Django
# requirements, and layer this app in. We override the base ENTRYPOINT so
# THIS manager decides when to launch PZ (pz_server), instead of the base
# image auto-starting a standalone PZ.
FROM danixu86/project-zomboid-dedicated-server:latest

# --- Python toolchain (base is Debian, NOT Alpine; no apk) --------------
# Use python3-venv + a venv to avoid Debian PEP 668 "externally-managed"
# breakage on `pip install`.
ARG PYTHON_VERSION=3
RUN set -eux; \
    apt-get update; \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        python3 \
        python3-pip \
        python3-venv \
        python3-dev \
        build-essential \
        libjpeg-dev \
        zlib1g-dev \
        ca-certificates; \
    rm -rf /var/lib/apt/lists/*

# Virtualenv on PATH.
ENV VIRTUAL_ENV=/opt/venv
RUN python3 -m venv "$VIRTUAL_ENV"
ENV PATH="$VIRTUAL_ENV/bin:$PATH"

# --- App ---------------------------------------------------------------
RUN mkdir -p /app
WORKDIR /app

COPY code/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -U pip \
    && pip install --no-cache-dir -r /app/requirements.txt

ENV PYTHONUNBUFFERED=1
COPY code /app

# Where the real PZ dedicated server lives in the base image (used by
# pz_server.find_binary; set PZ_SERVER_BINARY/PZ_SERVER_DIR to override).
# Real PZ prints version=X.Y.Z -> our Server Logs + version detection.
ENV PZ_SERVER_DIR=${STEAMAPPDIR:-/home/steam/pz-dedicated}

# We override ENTRYPOINT (base starts standalone PZ). The app starts PZ
# itself via pz_server. Autostart at app startup is controlled in the
# server-config UI (app-level DB; default OFF) — not via this env var.
# CMD can be overridden; default runs Django. NOTE: run migrations:
#   docker compose exec web python manage.py migrate
ENTRYPOINT []
CMD ["python", "manage.py", "runserver", "0.0.0.0:8000"]
