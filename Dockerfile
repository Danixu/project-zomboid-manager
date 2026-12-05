# syntax=docker/dockerfile:1

# ---------------------------------------------------------------------------
# Project Zomboid Manager — production image
#
# Built on top of the official PZ dedicated server image so the manager can
# launch and control the real Project Zomboid server that ships in the base.
#
# The base image tag is configurable at build time:
#
#   docker build \
#     --build-arg PZ_BASE_TAG=latest \
#     -t projectzomboidmanager .
#
#   docker build \
#     --build-arg PZ_BASE_IMAGE=danixu86/project-zomboid-dedicated-server \
#     --build-arg PZ_BASE_TAG=1.2.3 \
#     -t projectzomboidmanager .
# ---------------------------------------------------------------------------
ARG PZ_BASE_IMAGE=danixu86/project-zomboid-dedicated-server
ARG PZ_BASE_TAG=latest

FROM ${PZ_BASE_IMAGE}:${PZ_BASE_TAG}

LABEL org.opencontainers.image.title="Project Zomboid Manager" \
      org.opencontainers.image.description="Django manager for a Project Zomboid dedicated server" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.source="https://github.com/Danixu/ProjectZomboidManager"

# ---------------------------------------------------------------------------
# Python toolchain
#
# The base is Debian, not Alpine, so apt is used. A virtualenv keeps Debian's
# PEP 668 "externally managed" guard from blocking pip installs.
# ---------------------------------------------------------------------------
ARG DEBIAN_FRONTEND=noninteractive

# postgresql-client/default-mysql-client provide pg_dump and mysqldump for the
# automatic manager database backups (SQLite uses Python's sqlite3 module).
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
        python3 \
        python3-pip \
        python3-venv \
        python3-dev \
        build-essential \
        pkg-config \
        default-libmysqlclient-dev \
        postgresql-client \
        default-mysql-client \
        libjpeg-dev \
        zlib1g-dev \
        ca-certificates; \
    rm -rf /var/lib/apt/lists/*

ENV VIRTUAL_ENV=/opt/venv
RUN python3 -m venv "$VIRTUAL_ENV"
ENV PATH="$VIRTUAL_ENV/bin:$PATH"

# ---------------------------------------------------------------------------
# Application
# ---------------------------------------------------------------------------
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DJANGO_SETTINGS_MODULE=ProjectZomboidManager.production_settings \
    PZ_SERVER_DIR=${STEAMAPPDIR:-/home/steam/pz-dedicated} \
    APP_PORT=8000

WORKDIR /app

COPY code/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -U pip \
    && pip install --no-cache-dir -r /app/requirements.txt

COPY code /app

# Collect static files once at build time; WhiteNoise serves them at runtime.
# production_settings requires DJANGO_SECRET_KEY and DJANGO_ALLOWED_HOSTS at
# import time, so provide throwaway build-only values. They are not persisted
# in the image: the real values come from the environment at runtime.
RUN PZ_METRICS_ENABLED=0 \
    DJANGO_SECRET_KEY=build-only-not-a-secret \
    DJANGO_ALLOWED_HOSTS=localhost \
    python manage.py collectstatic --noinput

EXPOSE 8000

# Migrations run on every start (idempotent). Gunicorn uses ONE worker with
# multiple threads on purpose: the app owns a single PZ subprocess, pidfile
# and background samplers, so multiple processes would fight over them.
# `exec` keeps Gunicorn as PID 1 so `docker stop` reaches the app's SIGTERM
# handler, which sends `quit` to PZ and waits for the world to be saved.
ENTRYPOINT []
CMD ["sh", "-c", "python manage.py migrate --noinput && exec gunicorn ProjectZomboidManager.wsgi:application --bind 0.0.0.0:${APP_PORT:-8000} --workers ${GUNICORN_WORKERS:-1} --threads ${GUNICORN_THREADS:-32} --timeout ${GUNICORN_TIMEOUT:-300} --graceful-timeout ${GUNICORN_GRACEFUL_TIMEOUT:-120} --access-logfile - --error-logfile -"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=45s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('APP_PORT', '8000') + '/login/', timeout=4)"
