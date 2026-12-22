<p align="center">
  <img src="code/server/static/server/img/logo.svg" alt="Project Zomboid Manager" width="112" height="112">
</p>

<h1 align="center">Project Zomboid Manager</h1>

<p align="center">
  <a href="https://github.com/Danixu/project-zomboid-manager/actions/workflows/ci.yml"><img src="https://github.com/Danixu/project-zomboid-manager/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
</p>

A web manager for a **Project Zomboid dedicated server**. Start and stop the server, check its status, read logs, manage users and bans, run RCON commands, view the live map, handle backups and edit PZ settings from the browser — without touching a console or editing files by hand.

**Created by [Danixu](https://github.com/Danixu).** © 2026 Danixu.

> This project is not affiliated with The Indie Stone. “Project Zomboid” is a trademark of The Indie Stone. Licensed under MIT; see [LICENSE](LICENSE).

---

## Contents

- [What it does](#what-it-does)
- [Screenshots](#screenshots)
- [Quick start with Docker](#quick-start-with-docker)
- [First steps](#first-steps)
- [Persistent data](#persistent-data)
- [Database](#database)
- [Project Zomboid configuration](#project-zomboid-configuration)
- [Users, groups and permissions](#users-groups-and-permissions)
- [Main pages](#main-pages)
- [Production image](#production-image)
- [Development without Docker](#development-without-docker)
- [Tests and translations](#tests-and-translations)
- [Project structure](#project-structure)
- [Troubleshooting](#troubleshooting)

---

## What it does

### Server control

- Start, stop and restart PZ from the header.
- Live status: starting, running, stopping or stopped.
- Version detection and uptime.
- Steam update check and one-click server update (PZ must be stopped).
- Restart retries and cancellation of a start in progress.
- Graceful shutdown: sends `quit` to PZ and waits for the world to save.

### Configuration

- Server settings with independent profiles.
- Automatically generated secure admin and RCON passwords.
- Full server INI editor.
- `SandboxVars.lua` editor that preserves comments and structure.
- Translated preset selector with the official PZ description.
- Separate application settings and PZ server settings.

### Players and moderation

- PZ users read from PZ's own database, read-only.
- Role, whitelist, SteamID and IP ban management.
- Allowed SteamID list.
- Moderation history and help tickets.
- Individual player profile with position and last known data.
- Role/capability matrix and role colours.

### World and content

- Live map with players and vehicles.
- Mouse wheel zoom and drag to pan.
- Real positions and Online / Last known / Unknown status.
- PZ item and recipe browser with real names.
- Workshop search and Mod ID detection.
- Mod health: obsolete/removed items and loading errors.

### Logs, backups and metrics

- Real-time server logs with filters, pause and download.
- Automatic, manual and uploaded backups.
- Create, download, restore, delete and upload backups.
- Restore an uploaded backup into a new profile, renaming its files.
- Container metrics: CPU, RAM, disk and network.
- PZ metrics over RCON: players, zombies, FPS, memory, network and cells.
- Optional Prometheus/JVM metrics.
- Server update check: compares the installed Steam build with the published build for the selected branch (`public` or `pre-release`) and shows **Up to date / Update available** next to the header status and version. The badge links to PZ Status, and server controls are locked while an update is running. SteamCMD results are cached for 6 hours.
- Application version and update check: shows the manager version separately in the sidebar and links to the latest GitHub release/tag when a newer version is available. Results are cached for 6 hours.
- Spanish and English UI, light/dark theme, user profile and avatar.

---

## Screenshots

### Dashboard

![Dashboard: server overview](docs/screenshots/01-home.webp)

*Server overview with live status, registered users, Workshop and mod counts, and CPU, RAM, disk and network graphs.*

### PZ Status

![PZ Status: live server statistics](docs/screenshots/02-pz-status.webp)

*Live Project Zomboid statistics from RCON: players, zombies, loaded cells, FPS, heap memory, network, daily kills and history charts.*

### Live map

![Live map: players and vehicles](docs/screenshots/03-live-map.webp)

*Interactive world map with the real positions of online players and vehicles, zoom, pan and last-known positions.*

### Content browser

![Content browser: items and recipes](docs/screenshots/04-content-browser.webp)

*Searchable catalog of world items and recipes, including mod ID, registry ID, status and removed or obsolete counts.*

### Workshop

![Workshop: search and add mods](docs/screenshots/05-workshop-finder.webp)

*Steam Workshop search by name, ID or URL, with mod ID detection and direct add or remove from the selected server profile.*

### Mod health

![Mod health: configured and installed mods](docs/screenshots/06-mod-health.webp)

*Compares configured and installed Workshop items, detects unconfigured mods, removed or obsolete world items and recent script errors.*

### RCON console

![RCON console](docs/screenshots/07-rcon-console.webp)

*Direct Source RCON console to run server commands, with command history and live connection status.*

### PZ users

![PZ users management](docs/screenshots/08-pz-users-management.webp)

*Read-only view of the PZ user database with roles, SteamID, last connection, whitelist, bans and allowed SteamIDs; changes are applied through RCON or the server console.*

### Moderation

![Moderation and anti-cheat](docs/screenshots/09-moderation.webp)

*Warning and suspicion points, kick and ban history, moderation events and help tickets read from PZ's `userlog` and `tickets` tables.*

### Server settings

![Server settings](docs/screenshots/10-basic-server-settings.webp)

*Guided server configuration for public access, memory, network, admin and RCON credentials, presets, mods, language and updates.*

### Advanced options

![Advanced server options](docs/screenshots/11-advanced-options.webp)

*Editor for the complete server INI, with translated help, filtering and comment and order preservation.*

### Sandbox

![Sandbox settings](docs/screenshots/12-sandbox-customization.webp)

*Editor for the full `SandboxVars.lua` table, preserving comments and nested structures.*

### Backups

![Backups management](docs/screenshots/13-backups-management.webp)

*Automatic and manual ZIP backups with contents, download, restore, upload and delete actions.*

### Server logs

![Server logs viewer](docs/screenshots/14-logs-viewer.webp)

*Live log viewer with level filters, search, wrap, follow, pause, copy, download and pagination.*

---

## Quick start with Docker

Requirements:

- Docker and Docker Compose.
- A copy of `.env.example` named `.env`, with `DJANGO_SECRET_KEY` and
  `DJANGO_ALLOWED_HOSTS` filled in. Both are **required**: the production
  image refuses to start if either is missing or empty.

```bash
cp .env.example .env
# Generate a secret key and paste it into DJANGO_SECRET_KEY in .env:
python -c "import secrets; print(secrets.token_urlsafe(64))"
# Then set DJANGO_ALLOWED_HOSTS to the hostname(s)/IP(s) you will use,
# for example: DJANGO_ALLOWED_HOSTS=localhost,192.168.1.10
docker compose up -d --build
```

Migrations create a default administrator account for the first access:

| Username | Password |
|---|---|
| `pjadmin` | `pjadmin` |

> [!CAUTION]
> **Change the default `pjadmin` password immediately after your first login.** You can do it from **Users** in the web interface or with `docker compose exec web python manage.py changepassword pjadmin`.

Open:

```text
http://localhost:8000
```

Migrations run automatically when the container starts. You do not need to run `migrate` manually.

The `servertest` profile is created automatically on the first app start, with generated admin and RCON passwords. You can then start PZ from the **Start** button in the header or enable autostart in **Application settings**.

### Ports

| Port | Purpose |
|---|---|
| `8000/tcp` | Web interface |
| `16261/udp` | Main PZ port |
| `16262/udp` | PZ secondary UDP port |
| `27015/tcp` | RCON |

PZ listens inside the container; the manager talks to it over `127.0.0.1`.

---

## First steps

1. Log in with the default administrator `pjadmin` / `pjadmin` and change that password immediately in **Users**.
2. Open **Server settings**.
3. Check the profile and ports.
4. Check the **Admin** and **RCON** passwords. They are generated automatically; use the eye button to reveal them.
5. Save your changes.
6. Start PZ.
7. Wait until the status is **Running** and RCON is available.

While PZ is starting, user management stays locked and retries automatically. It does not unlock just because the process exists: it waits until RCON actually responds.

---

## Persistent data

`docker-compose.yaml` mounts these folders:

| Host folder | Container path | Contents |
|---|---|---|
| `./data` | `/home/steam/Zomboid` | World, INIs, PZ database, logs and PZ backups |
| `./workshop-mods` | `/home/steam/pz-dedicated/steamapps/workshop` | Steam Workshop mods |
| `./app-data` | `/app/data` | Manager database, automatic DB backups (`db-backups/`), application logs (`logs/`) and public media (`media/`: avatars, map tiles) |

Do not delete these folders if you want to keep the world, users or backups.

### Where things live

```text
./data/Saves/Multiplayer/servertest/   PZ world
./data/Server/servertest.ini           Server configuration
./data/db/servertest.db                PZ users, roles and bans
./app-data/db.sqlite3                  Manager database
./app-data/db-backups/                 Automatic manager database backups
./app-data/logs/manager.log            Rotating manager application log
./app-data/media/avatars/              User avatars
./app-data/media/map-tiles/            Generated map tile cache
```

Only `./app-data/media` is exposed over HTTP (`/media/...`); the SQLite
database stays outside that directory.

If you are upgrading from an older version that used `./app-media`, move the
avatars once before starting the new container:

```bash
mkdir -p app-data/media/avatars
cp -a app-media/avatars/. app-data/media/avatars/ 2>/dev/null || true
```

The `./app-media` folder can then be removed. Map tiles and previews are
regenerated automatically and do not need to be migrated.

---

## Database

SQLite is used by default:

```text
/app/data/db.sqlite3
```

PostgreSQL and MariaDB are also supported through environment variables.

### SQLite

```env
DB_ENGINE=sqlite
SQLITE_PATH=data/db.sqlite3
```

### PostgreSQL

```env
DB_ENGINE=postgresql
DB_NAME=pzmanager
DB_USER=pz
DB_PASSWORD=secret
DB_HOST=db
DB_PORT=5432
DB_CONN_MAX_AGE=60
```

### MariaDB

```env
DB_ENGINE=mariadb
DB_NAME=pzmanager
DB_USER=pz
DB_PASSWORD=secret
DB_HOST=db
DB_PORT=3306
DB_CHARSET=utf8mb4
DB_CONN_MAX_AGE=60
```

| Variable | Default | Purpose |
|---|---|---|
| `DB_ENGINE` | `sqlite` | `sqlite`, `postgresql` or `mariadb` |
| `DB_NAME` | — | Database name |
| `DB_USER` | empty | Database user |
| `DB_PASSWORD` | empty | Database password |
| `DB_HOST` | `127.0.0.1` | Database host |
| `DB_PORT` | `5432` / `3306` | Database port |
| `DB_CONN_MAX_AGE` | `0` | Persistent connections, in seconds |
| `DB_CHARSET` | `utf8mb4` | MariaDB/MySQL charset |
| `SQLITE_PATH` | `data/db.sqlite3` | SQLite path |
| `SQLITE_TIMEOUT` | `20` | SQLite busy timeout |

If you are upgrading from an older version with `code/db.sqlite3`, move it to `code/data/db.sqlite3` or point `SQLITE_PATH` at the old file.

### Automatic manager database backups

The app creates a scheduled backup of its own database (users, groups, user
profiles, server profiles and app settings). The mechanism depends on the
configured engine:

| Engine | Method | Output |
|---|---|---|
| SQLite | Python's online backup API (consistent even with WAL) | `manager_db_*.sqlite3` |
| PostgreSQL | `pg_dump --format=custom` | `manager_db_*.dump` |
| MariaDB/MySQL | `mysqldump`/`mariadb-dump` + gzip | `manager_db_*.sql.gz` |

Backups are written to `DB_BACKUPS_DIR` (default `/app/data/db-backups` inside
the container, so they persist in the `./app-data` volume). The Docker image
includes `pg_dump` and `mysqldump`; for non-Docker deployments install the
matching client or point `DB_BACKUP_PG_DUMP`/`DB_BACKUP_MYSQL_DUMP` at it.

| Variable | Default | Purpose |
|---|---|---|
| `DB_BACKUP_ENABLED` | `1` | Set to `0` to disable automatic backups |
| `DB_BACKUP_INTERVAL` | `86400` | Seconds between backups (daily by default) |
| `DB_BACKUP_KEEP` | `7` | Number of backups to keep; older ones are deleted |
| `DB_BACKUPS_DIR` | `<BASE_DIR>/data/db-backups` | Backup directory |
| `DB_BACKUP_PG_DUMP` | `pg_dump` | PostgreSQL dump executable |
| `DB_BACKUP_MYSQL_DUMP` | auto-detect | MariaDB/MySQL dump executable |

The enable flag, interval and keep count are also editable from
**Application settings → Backups** (persisted in the app database). The
environment variables above are only the initial defaults; the directory and
dump-tool paths remain environment-only because they are deployment details.

You can also create one manually:

```bash
docker compose exec web python manage.py backup_manager_db
docker compose exec web python manage.py backup_manager_db --list
```

Restore notes:

- **SQLite:** stop the container and replace `/app/data/db.sqlite3` with the
  backup file (keep a copy of the current database first).
- **PostgreSQL:** `pg_restore --clean --if-exists -d <db> manager_db_*.dump`.
- **MariaDB/MySQL:** `gunzip -c manager_db_*.sql.gz | mysql <db>`.

This retention applies only to the manager database. Project Zomboid already
limits its own automatic ZIPs (`startup`, `version`, `period`) through
`BackupsCount` in the server INI, which defaults to 5.

Manual and uploaded PZ ZIPs created from the manager have their own retention:
the newest **10** of each kind are kept and older ones are removed when a new
backup is created or the Backups page is loaded. Change the counts in
**Application settings → Backups** (`0` keeps them forever). The
`PZ_BACKUP_MANUAL_KEEP` / `PZ_BACKUP_UPLOADED_KEEP` environment variables are
only the initial defaults.

Before every restore, the manager creates a **pre-restore** snapshot of the
current target profile. If that snapshot cannot be created, the restore is
aborted, so there is always a rollback ZIP available. Pre-restore snapshots
share the manual-backup retention limit and appear in the Backups table.

---

## Project Zomboid configuration

There are two different areas:

### Application settings

Changed in **Application settings**. These affect the manager, not the PZ server. Examples:

- PZ autostart.
- Server paths.
- Metric intervals.
- Prometheus.
- Backup schedule and retention.
- Map tile generation, tile resolution and maximum zoom.
- Audit log retention (default 90 days).
- Optional Steam API key.

### Steam public data (optional)

Public Steam avatars, names and profile state are read from Steam Community without a key. Add a **Steam API key** in **Application settings** only when you also want VAC/game ban details.

### Server settings

Changed in **Server settings** and saved per profile:

- Server name.
- Ports, IP and memory.
- Admin user and admin/RCON passwords.
- Mods and Workshop.
- PZ language.
- World preset.

These options are **not configured in `.env`**: they are stored in the manager database and applied when PZ starts. PZ itself runs as the `steam` user inside the container.

The language selector only lists languages supported by the image and by the available PZ translations.

Restart PZ after saving to apply changes.

### Passwords

- **Admin password**: passed to PZ on start.
- **RCON password**: written to the INI and used by the manager for remote administration.

Both are required. If they are cleared, the form will not save. They are generated automatically when a profile is created and for `servertest` on the first start.

### Presets

Presets are read from the real PZ files:

```text
media/lua/shared/Sandbox/*.lua
```

Their names and descriptions come from PZ's translation files. They are not hardcoded in the manager.

### Advanced editors

- **Advanced options** edits the full INI.
- **Sandbox** edits `SandboxVars.lua`.

Both preserve comments, order and keys that are not modified.

---

## Users, groups and permissions

Django user management is under **Users and groups**. Roles are Django groups.

### Manager permissions

| Permission | Allows |
|---|---|
| `server.view_server_status` | View status, metrics and dashboard |
| `server.change_server_status` | Start, stop and restart PZ |
| `server.view_server_logs` | View and download logs |
| `server.change_server_config` | Edit configuration, backups, Workshop and content |
| `server.use_rcon` | Use the RCON console |
| `server.manage_pz_users` | Manage PZ users, roles and bans |
| `server.view_live_map` | View the live map |
| `server.view_audit_log` | View the manager audit log |
| `server.view_application_logs` | View and download the manager application log |

Superusers have all permissions automatically.

Assign permissions from **Users and groups → group → Permissions**.

### Audit log

The **Audit log** page records manager actions with the user, action, target,
date and client IP: server start/stop/restart, backup create/upload/delete/
restore, user and group changes, permission changes, settings updates and
logins.

Entries are kept for **90 days** by default. Change
`AUDIT_LOG_RETENTION_DAYS` in **Application settings → Audit**; the minimum is
1 day. Old entries are pruned automatically as new ones are written.

Manager logs (the Python/Django loggers, including the errors shown in the
Application logs view) are written to `/app/data/logs/manager.log` and rotated at **5 MB,
keeping 5 files** by default. The size and number of rotated files are editable
in **Application settings → Logs** and apply immediately. They are available
under **Application logs**, with its own `server.view_application_logs`
permission. `APP_LOG_DIR`, `APP_LOG_LEVEL`, `APP_LOG_MAX_MB` and
`APP_LOG_BACKUP_COUNT` provide environment defaults.

Metric sample retention is editable in **Application settings → Metrics**
(default 24 hours for both system metrics and PZ stats). This keeps the two
sample tables bounded without an environment change.

---

## Main pages

- **Home**: server summary, players, users, mods and metrics.
- **PZ status**: live statistics, history and effective options.
- **Live map**: players, vehicles, search/filters, minimap, trails, follow mode, distance measurement and CSV/PNG export.
- **Content browser**: items and recipes.
- **Workshop**: search, Mod ID detection and download.
- **Mod health**: obsolete/removed items and errors.
- **RCON console**: direct commands to PZ, with persistent history and favorites.
- **PZ users**: whitelist, roles, bans, SteamIDs and history.
- **Moderation**: events, warning points, tickets and profiles.
- **Server settings**: main settings per profile, including the automatic PZ backup schedule.
- **Advanced options**: full INI editor.
- **Sandbox**: `SandboxVars.lua` editor.
- **Backups**: create, upload, download, restore and delete.
- **Audit log**: user actions with date, target, IP and bounded retention.
- **Application logs**: live manager log with levels, download and rotation.
- **Server logs**: real-time PZ logs.

---

## Production image

The `Dockerfile` builds the final image on top of:

```text
danixu86/project-zomboid-dedicated-server
```

The base tag can be changed:

```bash
docker build -t projectzomboidmanager .
docker build --build-arg PZ_BASE_TAG=<tag> -t projectzomboidmanager .
```

The image includes:

- Gunicorn as the application server.
- WhiteNoise for static files.
- Automatic migrations on startup.
- `collectstatic` at build time.
- A healthcheck.

### Production variables

| Variable | Purpose |
|---|---|
| `DJANGO_SECRET_KEY` | **Required.** Django secret key. Generate one with `python -c "import secrets; print(secrets.token_urlsafe(64))"` |
| `DJANGO_ALLOWED_HOSTS` | **Required.** Comma-separated hostnames/IPs; there is no wildcard fallback |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | Trusted origins |
| `DJANGO_USE_X_FORWARDED_PROTO` | `1` behind an HTTPS proxy; also enables secure cookies and SSL redirect by default |
| `DJANGO_SESSION_COOKIE_SECURE` | `1` to mark the session cookie secure (default: same as `DJANGO_USE_X_FORWARDED_PROTO`) |
| `DJANGO_CSRF_COOKIE_SECURE` | `1` to mark the CSRF cookie secure (default: same as `DJANGO_USE_X_FORWARDED_PROTO`) |
| `DJANGO_SECURE_SSL_REDIRECT` | `1` to redirect HTTP to HTTPS (default: same as `DJANGO_USE_X_FORWARDED_PROTO`) |
| `DJANGO_SECURE_HSTS_SECONDS` | HSTS max-age in seconds, `0` disables it (default `0`; e.g. `31536000`) |
| `DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS` | `1` to include subdomains in HSTS (default `0`) |
| `DJANGO_SECURE_HSTS_PRELOAD` | `1` to request HSTS preload (default `0`) |
| `DJANGO_SECURE_CONTENT_TYPE_NOSNIFF` | `0` to disable `X-Content-Type-Options: nosniff` (default `1`) |
| `DJANGO_X_FRAME_OPTIONS` | `DENY` or `SAMEORIGIN` (default `DENY`) |
| `APP_PORT` | Django port, default `8000` |
| `GUNICORN_WORKERS` | Workers, default `1` |
| `GUNICORN_THREADS` | Threads, default `32` (each SSE stream uses one) |
| `GUNICORN_TIMEOUT` | Timeout, default `300` |
| `GUNICORN_GRACEFUL_TIMEOUT` | Graceful shutdown, default `120` |
| `MAP_TILES_ENABLED` | Generate the persistent map tile pyramid, default `1` |
| `MAP_TILES_TILE_SIZE` | Tile size, `256` or `512`, default `256` |
| `MAP_TILES_MAX_WIDTH` | Maximum generated map width, default `10240` |
| `MAP_TILES_MAX_ZOOM` | Maximum client zoom, default `12` |

Pregenerate the map tile pyramid manually (avoids the first-start CPU spike):

```bash
docker compose exec web python manage.py generate_map_tiles
docker compose exec web python manage.py generate_map_tiles --map "Muldraugh, KY" --force
```

Plain HTTP deployments (including `http://localhost:8000`) keep the secure
cookies and SSL redirect off by default. Behind an HTTPS reverse proxy set
`DJANGO_USE_X_FORWARDED_PROTO=1` and, once HTTPS is confirmed, enable HSTS with
`DJANGO_SECURE_HSTS_SECONDS=31536000`.

### Login brute-force protection

| Variable | Purpose |
|---|---|
| `LOGIN_MAX_FAILURES` | Failed attempts allowed per IP + username before lockout (default `5`) |
| `LOGIN_MAX_IP_FAILURES` | Failed attempts allowed per IP across usernames (default `20`) |
| `LOGIN_FAILURE_WINDOW` | Seconds during which failures are counted (default `900`) |
| `LOGIN_LOCKOUT_SECONDS` | Seconds a locked IP/username must wait (default `900`) |
| `LOGIN_TRUST_X_FORWARDED_FOR` | `1` to use the first `X-Forwarded-For` entry; only behind a trusted reverse proxy that overwrites it |

When the limit is reached the login form returns HTTP `429` with a
`Retry-After` header. A successful login clears the pair's failures but not the
per-IP counter.

Only **one worker** is used because the manager controls a single PZ process, one PID file and several samplers. Multiple workers would compete with each other.

Periodic work (system metrics, PZ stats, manager DB backups and audit retention)
runs in internal daemon threads protected by process locks. The image does not
need a cron daemon and does not use `django-crontab`.

Live header status, dashboard, system metrics, PZ status, live map, RCON
status, Prometheus/JVM metrics and log viewers use Server-Sent Events (SSE).
When `EventSource` is available they do not run periodic polling; the JSON
endpoints remain only as a fallback. Each open stream holds one Gunicorn
thread, so raise `GUNICORN_THREADS` if many dashboards/log viewers are expected
to stay open simultaneously.

With Docker Compose, keep:

```yaml
stop_grace_period: 120s
```

so PZ has time to save before Docker stops it.

---

## Development without Docker

```bash
cd code
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python manage.py migrate
python manage.py runserver 0.0.0.0:8000
```

The migrations also create the default `pjadmin` / `pjadmin` administrator; change its password before exposing the app.

During development, data is stored in:

```text
code/data/db.sqlite3
code/data/media/avatars/
code/data/media/map-tiles/
code/run/
```

`Dockerfile.dev` is still available for building a development image.

---

## Tests and translations

Tests:

```bash
docker compose exec web python manage.py test
```

Coverage (minimum 70%):

```bash
cd code
pip install -r requirements-dev.txt
coverage run manage.py test server.tests
coverage report
```

Optional gradual type check:

```bash
cd code
mypy server/metrics.py server/backups.py
```

Browser tests (Playwright, opt-in):

```bash
cd code
pip install -r requirements-e2e.txt
python -m playwright install chromium
E2E_BASE_URL=http://localhost:8000 \
E2E_USERNAME=pjadmin E2E_PASSWORD=pjadmin \
pytest tests_e2e -q
```

Error handling convention: catch broad `Exception` only for best-effort
operations that must not break a page, startup or background loop. Log with
context (`debug` for expected/pre-migration cases, `warning`/`exception` for
real failures) and use a narrow exception type when the operation has a known
failure mode. Silent `except Exception: pass` is not allowed.

Translations:

```bash
cd code
python manage.py makemessages -l es
python manage.py compilemessages
```

`makemessages` requires `gettext` in the environment where it runs.

---

## Project structure

```text
.
├── Dockerfile                  Production image
├── Dockerfile.dev              Development image
├── docker-compose.yaml
├── LICENSE
├── README.md
└── code/
    ├── manage.py
    ├── requirements.txt
    ├── requirements-dev.txt    coverage + mypy
    ├── requirements-e2e.txt    Playwright/pytest
    ├── ProjectZomboidManager/  settings, URLs, WSGI/ASGI
    ├── locale/                 es/en translations
    ├── tests_e2e/              Opt-in Playwright browser tests
    └── server/
        ├── pz_server.py        Process, PID file, logs and restarts
        ├── pz_config.py        PZ configuration
        ├── app_settings.py     Application settings catalog/storage
        ├── views.py            Aggregator for the view_core/logs/config/metrics/tools/backups modules
        ├── stream_views.py     SSE endpoints for status, metrics and logs
        ├── tests.py            Aggregator for the tests_core/server/pz/misc modules
        ├── pz_ini_editor.py    INI editor
        ├── pz_sandbox.py       SandboxVars editor
        ├── pz_users.py         Users, roles and bans
        ├── pz_map.py           Live map, previews and bounds
        ├── pz_tiles.py         Persistent map tile pyramid generation
        ├── pz_content.py       Items and recipes
        ├── backups.py          PZ world backups
        ├── db_backup.py        Manager DB backups (SQLite/PostgreSQL/MariaDB)
        ├── audit.py            Manager action audit trail and retention
        ├── app_logs.py         Rotating manager application log reader
        ├── rcon.py             RCON client
        └── templates/ static/  Web interface
```

`data/`, `workshop-mods/` and `app-data/` are created at runtime and excluded from Git. `app-media/` only exists in installations upgraded from older versions.

---

## Troubleshooting

### The server is running but user management is still locked

RCON is not responding yet. The page unlocks automatically when PZ accepts the connection and authentication succeeds. If it never happens, check the RCON password and port `27015`.

### The map shows a player as “Last known”

PZ keeps the last known position of disconnected players in `players.db`. The manager only marks **Online** when RCON confirms the player is connected.

### A player profile has no position

If the player does not exist in `players.db`, there is no position to show. This is expected for an account that has never entered the world.

### A backup will not restore

PZ must be stopped. When restoring an uploaded backup, the manager may rename its files to the currently selected profile.

### Status data takes a while to update

The background sampler polls PZ every 10 seconds and stores a shared cache. Right after starting, it may take one sample; if no cache exists, the first request takes about one second over RCON.

### PZ will not start

Check **Server logs**, the server path in **Application settings**, and that the selected profile has valid configuration. The exact launch command is shown in **Server settings**.

---

## License and attribution

MIT. See [LICENSE](LICENSE).

Project Zomboid is a trademark of The Indie Stone. This project is not affiliated with or endorsed by The Indie Stone.
