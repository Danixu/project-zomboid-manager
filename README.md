# Project Zomboid Manager

**Creado por [Danixu](https://github.com/Danixu).** © 2026 Danixu.

A small **Django 6.1** web app to manage a **Project Zomboid dedicated server**:
launch/stop/restart the PZ process, watch its **real-time logs**, see its
**status + version**, and manage **users / groups / permissions** — without
going through Django admin. Optional PZ admin via the base image, multi-language
(Spanish source → English, etc.), light/dark theme, per-user profile + avatar.

> Not affiliated with The Indie Stone. "Project Zomboid" is a trademark of
> The Indie Stone. This project is **MIT licensed** — see [LICENSE](LICENSE).

---

## Table of contents

- [Features](#features)
- [Stack](#stack)
- [Requirements](#requirements)
- [Run with Docker](#run-with-docker)
- [Project Zomboid (real PZ)](#project-zomboid-real-pz)
- [Configuration (env)](#configuration-env)
- [PZ process control + retries](#pz-process-control--retries)
- [Server version detection](#server-version-detection)
- [Server logs](#server-logs)
- [Users, groups & permissions](#users-groups--permissions)
- [Roles](#roles)
- [Profile](#profile)
- [Language / i18n](#language--i18n)
- [Theme (light/dark)](#theme-lightdark)
- [Running without Docker](#running-without-docker)
- [Project structure](#project-structure)
- [Tests & checks](#tests--checks)
- [License & attribution](#license--attribution)

---

## Features

- **PZ process manager.** Start / stop / restart the Project Zomboid server
  (`pz_server`), **non-blocking** start, **retry on startup failure**
  (default **5 retries, 5 s delay**, `PZ_START_RETRIES`/`PZ_RETRY_DELAY`),
  cancel retries, robust **pidfile** (no duplicate instance across reloads /
  restarts / containers, PID-reuse + zombie + self checks), **`PZ_AUTOSTART`** (app-level DB; **not** env),
  not launched for `migrate`/`test`/etc., `PZ_SERVER_ARGS` passthrough.
  PZ/Java runs as **`steam`** (`PZ_RUN_USER`) when the manager is root; the
  app chowns `Zomboid`/workshop and grants traverse access to the cache path.
- **Visible launch command.** The settings page shows the exact PZ command
  line (admin password hidden) and the same line is written to the PZ log on
  start. JVM args (`-Xms`/`-Xmx`/`-Dsoftreset`) stay before the required `--`
  separator; game args stay after it.
- **PZ language selector.** `LANG` offers the intersection of the languages
  shipped by the local PZ install (`media/lua/shared/Translate/*`) and the
  locales generated in the image (`locale -a`), so every listed option works.
- **Live Server Logs.** `pz-server.log` = PZ subprocess **stdout+stderr**,
  **truncated on each start**; page `/logs/`, **real-time** (`/logs/feed/`),
  last **300** + **load more**, permission-gated. Fixed-height card with an
  **internal scroll**, live/pause, text/level filters, follow-tail, wrap,
  copy, refresh and raw-file download.
- **Home dashboard** `/` (login): live server **status/version/uptime**,
  **players online** (RCON), **registered PZ users + bans**,
  Workshop/mod/map counts, log size and quick links. Cards are
  permission-filtered and refreshed from `/home/stats/`.
- **System performance card** (home page, `server.view_server_status`):
  **CPU / RAM / disk / network** with live values, **15 min / 1 h / 6 h /
  24 h** ranges, gradient sparklines, **min/avg/max** stats and a hover
  tooltip; live updates.
  **Works inside a container AND natively on Linux** — in containers it reads
  **cgroup v1/v2** (container-scoped CPU time + memory vs the container's own
  limits, quota/cpuset-aware) and the container network namespace, falling
  back to host `/proc`; natively it reads whole-system `/proc`. Stdlib only.
  See `server/metrics.py`, `server/metrics_sampler.py`, `server/templates/server/_system_metrics.html`.
- **Server status in the header** on every screen: tri-state
  (**Starting / Running / Stopped**), **version**, toggle **Start/Stop** +
  **Restart**, **real-time**, permission-gated.
- **Version detection.** `unknown` → `PZ_VERSION` → `version.txt` →
  parse `pz-server.log` (`version=X.Y.Z`, `versionNumber=`, `key='version'
  value='…'`, `ZNet … version`, Build 41 `41.78.x` / Build 42 `42.x`); **never
  mistakes `java.*`/`os.version`, `version:` OS, `fmod`, `version=7`**.
- **Project Zomboid users** `/pz-users/` (menu **PZ Users**; permission
  **`server.manage_pz_users`**, not granted by default): PZ **user/role/ban
  management** — **read-only** list from PZ's own SQLite, mutations via
  **RCON**. **Locked** unless the app-selected *Server name* (`SERVERNAME`)
  equals the **server actually in use** (`-servername` of the live PZ
  process, read from `/proc/<pid>/cmdline`) **and PZ is running**: changing
  profile locks it until restart on the new profile. See `server/pz_users.py`.
- **Steam Workshop search** `/workshop/` (menu **Workshop**; permission
  **`server.change_server_config`**): search by **name, Workshop ID or URL**,
  show metadata/preview, expand collections, detect **Mod IDs** from
  `mod.info` (already downloaded) or the description (best effort), and use
  **SteamCMD** to download + inspect an item when the IDs must be reliable.
  Adds/removes `WorkshopItems`/`Mods` in the selected profile, marking
  items that are already installed. See `server/workshop.py`.
- **RCON console** `/rcon/` (menu **RCON Console**; special permission
  **`server.use_rcon`**, not granted by default): full-height terminal to run
  Project Zomboid server commands directly over **Source RCON** (`RCONPort`,
  `RCONPassword`, localhost; `PZ_RCON_HOST/PORT/PASSWORD/TIMEOUT`). RCON
  password is server-side only, never sent to clients. See `server/rcon.py`,
  `server/rcon_config.py`. **Requires `migrate`** (new `use_rcon` permission).
- **Users & groups** `/users/` (no Django admin): CRUD `auth.User`, **groups**,
  assign members, `is_active`/`is_staff`/`is_superuser`, `set_password`, **two
  tabs**, **multi-select delete**, **popups** (`<dialog>`), **icon buttons**,
  no self-delete, **keep last superuser**, **permissions per group**.
- **Roles = `auth.Group`.** `Role=Group`; **custom permissions**; no extra model.
- **Profile** `/profile/`: `username`, `first_name`, `last_name`, `email`, **avatar**
  (`ImageField`, live preview, clear), **theme**, **default language**.
- **Permissions.** `@permission_required`, `@login_required`, `Role=Group`,
  menu hiding, `raise_exception=False`. **No Django admin** mounted.
- **i18n.** Spanish source → `es`/`en`, `LocaleMiddleware`, `set_language`,
  per-user default, browser fallback, `django_language`. **Permission names
  translated.**
- **Theme.** dark default + **light**, `<html data-theme>`, persisted
  `UserProfile.theme`, icon toggle, live. 
- **Real PZ image.** optional build on `danixu86/project-zomboid-dedicated-server`.
- **Self-contained** frontend (no JS framework, no external assets/fonts),
  **responsive**, `aria`, `POST`+CSRF, `messages`, i18n.

---

## Stack

- **Python 3.13+**, **Django 6.1.3**, **SQLite** (`code/data/db.sqlite3`).
- **Pillow** (avatars), `django-crontab`, `asgiref`, `sqlparse`.
- Base app `server`, project `ProjectZomboidManager`. Custom app
  `server.middleware.UserLocaleMiddleware`. `UserProfile`.
- **Docker**: `python` (app) OR **`danixu86/project-zomboid-dedicated-server`**
  (PZ bundled) + `docker-compose`.

---

## Requirements

- **Docker + docker compose** (recommended), **or**
- **Python 3.13+** + `pip`, and (for real PZ) a **Project Zomboid dedicated
  server** (Build 41 `41.78.x` / Build 42 `42.x`; **`start-server.sh`** on
  Linux / `ProjectZomboidServer` from the Steam *Dedicated Server* tool /
  `ProjectZomboidServer.bat` on Windows). **Java** is bundled by PZ.
- `gettext` (`msgfmt`,`xgettext`) only to **regenerate translations**.
- A persistent place for `code/data/db.sqlite3` + `code/run/` + `code/media/`.

---

## Run with Docker

```bash
docker compose up -d --build
# first time:
docker compose exec web python manage.py createsuperuser
# open http://localhost:8000
```

`docker-compose.yaml` builds the production `Dockerfile`, publishes
`0.0.0.0:8000:8000` and mounts these persistent folders:

| Host | Container | Contents |
|------|-----------|----------|
| `./data` | `/home/steam/Zomboid` | PZ world saves, INIs, PZ DB, logs |
| `./workshop-mods` | `/home/steam/pz-dedicated/steamapps/workshop` | Steam Workshop mods |
| `./app-data` | `/app/data` | SQLite database (`db.sqlite3`) |
| `./app-media` | `/app/media` | Profile avatars / uploaded media |

Migrations run automatically when the container starts. `./app-data` is only
used when `DB_ENGINE=sqlite` (the default); `./app-media` is always needed for
uploaded avatars. `Dockerfile.dev` remains available for local development.

### Production image

`Dockerfile` builds the final image on top of
`danixu86/project-zomboid-dedicated-server` (base tag configurable):

```bash
docker build -t projectzomboidmanager .
docker build --build-arg PZ_BASE_TAG=<tag> -t projectzomboidmanager .
```

It installs Gunicorn + WhiteNoise, runs `collectstatic` at build time and
`migrate` on every start. Django listens on `8000` (`APP_PORT`). Configure it
with `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`, `DJANGO_CSRF_TRUSTED_ORIGINS`
and, behind an HTTPS proxy, `DJANGO_USE_X_FORWARDED_PROTO=1`.
When running this image with Compose, keep `stop_grace_period: 120s` so PZ
can save the world before the container is stopped.

- **8000** = Django. **PZ**: `16261/udp`,`16262/udp`,`8766/udp`,`8767/udp`,
  `27015/tcp`,`16262-16272/tcp`. `ADMINPASSWORD`/`RCONPASSWORD`… are **PZ server
  options in this app** (`_ENV_NAMES`, app perfil, INI/CLI), not Django; `ADMINPASSWORD`
  perfil (first start; `-adminpassword` if set); `RCONPASSWORD`→INI; not env.
- **Secure credentials are generated automatically.** New server profiles get a
  random 24-character admin password and RCON password. The default
  `servertest` profile gets them on the first app start. Existing values are
  never overwritten; both can be revealed/edited in *Server settings → Admin &
  access*.
- **`.dockerignore` / `.gitignore`.**

---

## Project Zomboid (real PZ)

Point at the launcher (no need for a fake):

```yaml
# app-level (app-settings / AppSetting); NOT .env env vars:
PZ_SERVER_BINARY: /home/steam/pz-dedicated/start-server.sh   # real PZ in image
PZ_SERVER_DIR: /home/steam/pz-dedicated
PZ_AUTOSTART: "1"   # app-level DB; NOT env
```

`start-server.sh` passes `"$@"`; `PZ_SERVER_ARGS` are appended as **game**
args (after the `--` separator). **PZ admin and server options are configured
in this app** (`ADMINUSERNAME`/`ADMINPASSWORD`, `RCONPASSWORD`, `SERVERNAME`,
`NOSTEAM`, … per-server `_ENV_NAMES` + INI, app 380870 base); this app passes
matching CLI + INI itself. With `ENTRYPOINT []` the base image's `entry.sh`
isn't run. `PZ_SERVER_BINARY`→wrapper still works. Docker mounts `./data` at
`/home/steam/Zomboid`, the default `CACHEDIR`.

`PZ_SERVER_ARGS` = `shlex.split`. `LD_LIBRARY_PATH` prepended; `cwd`=binary
dir; `stdin`=console FIFO (`run/pz-console.fifo`); `start_new_session`;
**`env=os.environ.copy()`, then sanitized**: `_ENV_NAMES | {CACHEDIR,
`PZ_SERVER_BINARY`, `PZ_SERVER_DIR`, `PZ_SERVER_ARGS`, `PZ_AUTOSTART`}` are
**popped**, `_config_env()` re-injects app values + `-cachedir`, `CACHEDIR`
re-applied, `LD_LIBRARY_PATH` prepended. `ADMINPASSWORD`, `PZ_AUTOSTART`,`CACHEDIR`,
`PZ_SERVER_*`, `_ENV_NAMES`… not propagated from `.env`.

---

## Configuration

**Project Zomboid server config is app-managed, NOT `.env`.** `_ENV_NAMES`
(per-server `ServerProfile` + `_from_ini`, `INI_KEYS`, `_config_env`, `cli_args`,
`_ENV_NAMES` popeadas, `_apply_pre_start_actions`) + app-level `AppSetting`.
`pz_config.load()` **does not merge `os.environ`**; `.env` cleaned. `_setting`…

App-level `PZ_*` (app `_setting`, **app-level `AppSetting` DB → `os.environ` → Django setting → default**; app-DB wins; app `_setting` still reads `os.environ` in code but `.env` no longer sets these; **`PZ_AUTOSTART` & `CACHEDIR` not env**; `PZ_AUTOSTART` app `app_flag`, not `_setting`):

| Var | Default | Notes |
|-----|---------|-------|
| `PZ_SERVER_BINARY` | `start-server.sh`/`ProjectZomboidServer(64)`/`PZ_SERVER_DIR`/`PATH` | launcher path; app `_setting` app-DB→env→…; app-DB wins; `.env` no; `_start_attempts` pops child |
| `PZ_SERVER_DIR` | `/home/steam/pz-dedicated` (Docker) | PZ install dir; `_setting`; `Dockerfile.dev`; app-DB wins; `server_install_dir()`/`list_server_presets` (`STEAMAPPDIR`→env→app-DB); `_start_attempts` pops |
| `PZ_SERVER_ARGS` | `''` | extra args `shlex.split`; `_setting`; app-DB wins; `.env` no; popped child |
| `PZ_AUTOSTART` | `0` (app-level `AppSetting`; **not** env; `_ENV_NAMES` no) | app `app_flag('PZ_AUTOSTART', default=False)`; set in app-settings; default OFF; skipped `test`/`migrate`/`check`/…, reloader; `_start_attempts` pops |
| `PZ_START_RETRIES` | `5` | extra attempts; total `1+N`; `0`=no retry; `_setting`; app-DB; `.env` no; not popped |
| `PZ_RETRY_DELAY` | `5` | seconds between attempts; cancellable; `_setting`; app-DB; `.env` no; not popped |
| `PZ_RUN_DIR` | `<repo>/code/run` | `pz-server.pid`, `pz-server.log`; `_setting`; app-DB; `.env` no; not popped |
| `PZ_RUN_USER` | `steam` | PZ/Java runs as this user when the manager is root (POSIX); `root`/empty = keep current user; `_setting`; app-DB/env |
| `PZ_VERSION` | — | version override (`unknown` otherwise); `_setting`; app-DB; `.env` no; not popped |
| `DJANGO_SETTINGS_MODULE` | `ProjectZomboidManager.settings` | |

Most Django settings remain in `settings.py`. The production image uses
`ProjectZomboidManager.production_settings`, which also reads
`DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`, `DJANGO_CSRF_TRUSTED_ORIGINS` and
`DJANGO_USE_X_FORWARDED_PROTO`. `DATABASES` is built from the `DB_*` variables
below in both settings modules.

### Database

SQLite is used when `DB_ENGINE` is not set. It lives in
`<BASE_DIR>/data/db.sqlite3` (i.e. `code/data/db.sqlite3` in development) so
the whole `data/` directory can be mounted as a persistent volume. The
PostgreSQL and MariaDB drivers ship in the image.

| Var | Default | Notes |
|-----|---------|-------|
| `DB_ENGINE` | `sqlite` | `sqlite`, `postgresql`/`postgres`, `mariadb`/`mysql` |
| `DB_NAME` | — | Required for PostgreSQL and MariaDB |
| `DB_USER` | `''` | Database user |
| `DB_PASSWORD` | `''` | Database password |
| `DB_HOST` | `127.0.0.1` | Database host |
| `DB_PORT` | `5432` / `3306` | PostgreSQL / MariaDB default |
| `DB_CONN_MAX_AGE` | `0` | Persistent connections, in seconds |
| `DB_CHARSET` | `utf8mb4` | MariaDB/MySQL charset |
| `SQLITE_PATH` | `<BASE_DIR>/data/db.sqlite3` | Absolute, or relative to `BASE_DIR` |
| `SQLITE_TIMEOUT` | `20` | SQLite busy timeout, in seconds |

```bash
# PostgreSQL
DB_ENGINE=postgresql DB_NAME=pzmanager DB_USER=pz DB_PASSWORD=secret DB_HOST=db

# MariaDB
DB_ENGINE=mariadb DB_NAME=pzmanager DB_USER=pz DB_PASSWORD=secret DB_HOST=db
```

When upgrading an existing SQLite install, move `code/db.sqlite3` to
`code/data/db.sqlite3` (or point `SQLITE_PATH` at the old file).

---

## PZ process control + retries

`server.pz_server`. `Popen` background; **pidfile** `run/pz-server.pid`
(`pid starttime`, PID-reuse/zombie/self safe); `_already_running`; **log
truncated once per start**. A start attempt fails on `OSError` **or** early
exit (`SETTLE_TIME=0.5`); `_terminate_quietly`; `_clear_pidfile`;
**`PZ_START_RETRIES=5`,`PZ_RETRY_DELAY=5`**; `_cancel_start`
(`threading.Event`,`stop_server`→cancel; `Event.wait`); `start_server_async`
(daemon thread, `is_starting`); `stop_server` writes **`quit`** to the PZ
console FIFO (`run/pz-console.fifo`), waits up to **60 s** (`PZ_STOP_TIMEOUT`)
for the world save, then SIGKILL; falls back to `quit` over **RCON** (same
console commands, when `RCONPassword` is set) and then SIGTERM;
`stop_server_async`/`restart_server_async`; SIGTERM/SIGINT handlers installed
at startup. UI permission `server.change_server_status`.

**`is_running` = process alive**, not `*** SERVER STARTED ***`.

---

## Server version detection

`get_pz_version()` → `PZ_VERSION` → `version.txt`/`media/version.txt`/
`game/version.txt` → parse `pz-server.log` → **`unknown`**. `version=X.Y.Z`,
`versionNumber=`, `key='version' value='X'`, `Version X`, PZ-own only; **not**
`java.version`,`java.specification.version`,`java.vm.version`,`java.runtime.
version`,`java.vendor.version`,`os.version`,`OS: … version: …`, `fmod`,
`version=7`. No `--version` on real PZ. 

---

## System performance (CPU / RAM / disk / network)

Home-page card `_system_metrics.html` + `system_metrics.js` (no JS framework,
inline SVG sparklines). JSON API (`@login_required` + `server.view_server_status`):

- `GET /server-metrics/` — current snapshot: `cpu.percent` (+`count`/`effective`
  /`load_average`), `memory` (`percent`,`used`,`total`,`available`,`source`),
  `disk` (`percent`,`used`,`total`,`free`,`path`), `network`
  (`rx_bytes_per_sec`,`tx_bytes_per_sec`, totals), `container` flag,
  `sample_interval_seconds`.
- `GET /server-metrics/history/?minutes=60&points=180` — downsampled series
  `[{t,cpu,mem,disk,rx,tx}]` plus raw-row `stats` (min/avg/max per metric),
  `samples`, oldest→newest (`minutes` 1..1440, `points` 20..1000).

A **background daemon thread** (`server.metrics_sampler`, started in
`ServerConfig.ready`; one process samples via a `run/metrics-sampler.lock`
flock; skipped for `migrate`/`test`/etc. + reloader parent + `PZ_METRICS_ENABLED=0`)
samples every **`PZ_METRICS_SAMPLE_INTERVAL`** s (default **10**), stores
`SystemMetricSample` rows, prunes beyond **`PZ_METRICS_RETENTION`** s (default
**86400 = 24 h**); never crashes the app; table missing → empty. Nothing external:
pure stdlib `/proc` + cgroup + `statvfs`, no `psutil`.

**Container vs native** (`metrics.in_container()`): Docker/`/run/.containerenv`/
`$container`/cgroup markers/overlay-root. Inside a container, CPU% = container
cgroup usage vs `cpu.max`/cfs-quota/cpuset-limited CPU count; memory = cgroup
usage vs cgroup limit (`memory.current` − `inactive_file`, v1 `memory.*`),
host `/proc` fallback; network = container netns. Native = whole-system
`/proc/stat`, `/proc/meminfo` (`MemAvailable`), `/proc/net/dev` (non-loopback
sum), `statvfs`, `os.getloadavg`. Disk path `/`, `PZ_METRICS_DISK_PATH`.
CPU%/network rates need two samples; first sample after start is 0.

---

## Project Zomboid user management

`/pz-users/`; menu **PZ Users**; `@login_required` + **`server.manage_pz_users`**
(custom, migration `0011`, not granted by default). Builds on RCON.

**State (read-only).** PZ users live in PZ's **own** SQLite
`<CACHEDIR>/db/<SERVERNAME>.db` (`CACHEDIR`→app `CACHEDIR`/`$HOME/Zomboid`;
**not** the app's `code/data/db.sqlite3`). Opened `mode=ro&immutable=1`; **never
writes**; **`password` (bcrypt `$2a$12$…`) is never read/exposed** (only
`has_password`). Tables read: `whitelist`, `role`, `capabilities`,
`bannedid`, `bannedip`, `allowedsteamid`. `list_users/roles/bans`.
**Bans list** (`list_bans`, `/pz-users/data` + after each action) combines
**all 3 sources**: `banned_usernames` (whitelist `role=banned` — what PZ
`banuser` sets; it does **not** add to `bannedid`/`bannedip`),
`bannedid` (SteamID bans — `banid`; `banuser -ip`/`banip` IP variants), and
`bannedip`. `banned_users` = len(banned_usernames). UI renders grouped;
**single per-row toggle**: Ban ↔ Unban from current state (`role=banned`
or in ban lists).
**Why not edit SQLite directly?** PZ keeps it in memory, reads at startup,
**rewrites** on change/shutdown (clobbering edits), locking/corruption risk,
bcrypt; always mutate via RCON so PZ applies + persists.

**Mutations (RCON).** `POST /pz-users/action/` (CSRF + perm) → native PZ
RCON (`server.rcon`, `RCONPort`/`RCONPassword`, `servername=<active>`):
`adduser "u" "pwd"`, `removeuserfromwhitelist "u"`, `addusertowhitelist`,
`setaccesslevel "u" <role>`, `grantadmin "u"`, `removeadmin "u"`,
`setpassword "u" "new"`, `kickuser "u" [-r]`, `banuser "u" [-ip] [-r]`,
`unbanuser`, `addsteamid/removesteamid`, `banid/unbanid`, `banip/unbanip`.
**Requires PZ running + RCON enabled.** `adduser`/`setpassword` carry a
password to PZ over localhost RCON; it's never echoed/stored; commands are
quoted, NUL-stripped; roles validated against `role` table. Re-reads state
after. `GET /pz-users/data/` → `{lock,users,roles,bans}`. **No passwords.**

**Profile lock** (`pz_users.profile_lock`, re-checked server-side on every
mutation + read; `GET` returns `lock`): **locked** unless `pz_server.is_running()`
AND `active_server_name() == selected_server_name()`. `selected_server_name()`
= `pz_config.load()['SERVERNAME']` ("Server name"/**Nombre del servidor**).
`active_server_name()` (`pz_server.active_server_name()`) = **`-servername`
read from `/proc/<pid>/cmdline`** of the live PZ process (ground truth;
last wins; `-servername=` form; `PZ_SERVER_ARGS` accounted; `None` if not
running). `reason` in `pz-not-running|unknown-active-profile|profile-not-in-use`.
**Changing `SERVERNAME` in Server settings keeps it LOCKED** until PZ is
restarted (`server:pz-restart`) and `-servername` on the live process ==
the new selection (PZ reads `<new>.ini` + `<new>.db`). "Process running"
alone is not enough; "selected profile" alone is not enough. DB reads use
`<active>.db`. **Verification = cmdline of `pz_server._current_pid()`.**
Selecting another profile in the dropdown (`?servername=`) only **previews**
it: the selection is persisted only when **Save settings** is submitted, so
merely browsing profiles does not lock PZ Users.

## RCON console

`/rcon/` full-height console; menu **RCON Console**; `@login_required` +
**`server.use_rcon`** (custom permission, migration `0010`, not granted by
default — assign it to a user/group). **Source RCON** (`server.rcon`,
stdlib sockets; tolerates PZ's split-auth/extra-packet quirks, multi-part
responses, timeouts, auth-fail `id=-1`) to the local PZ `RCONServer`.

Settings (`server/rcon_config.py`, env wins): `RCONPort` + `RCONPassword`
from the selected PZ ini / app `RCONPASSWORD`, **RCON disabled when
`RCONPassword` empty**; `IP`→loopback default; `PZ_RCON_HOST` (def
`127.0.0.1`), `PZ_RCON_PORT` (def ini/`27015`), `PZ_RCON_PASSWORD`,
`PZ_RCON_TIMEOUT`. **Password never exposed** (API returns safe fields only).

PZ's RCON is a remote wrapper over the **same console commands** (`save`,
`quit`, `players`, `adduser`, …). The manager uses the stdin FIFO
(`run/pz-console.fifo`) for lifecycle (`quit`) because it also works when
RCON is disabled. User management prefers RCON (it returns output/errors) and
falls back to the console FIFO when RCON is disabled; the PZ database is only
read, never edited. The console fallback is fire-and-forget: the UI shows
“sent via console, no RCON confirmation”. When RCON is enabled, **PZ Users
stays locked and retries automatically until a real RCON connect+auth succeeds**
(2 s cached probe), so it does not unlock just because the PZ process started.

- `POST /rcon/exec/` (CSRF + perm) `command` → `{ok,command,output}` /
  `{ok:false,error}` (empty→400, not running→409, RCON off→400,
  auth→401, RCON error→502); single line, NUL-stripped, length-capped.
- `GET /rcon/status/` → `{host,port,endpoint,rcon_enabled,pz_running,
  pz_starting,pz_stopping,connected,error}` (no secrets).
- UI: status badges (PZ + RCON), scrollback `textContent`, history ↑/↓,
  clear, live status; i18n; `body.page-rcon` full-height like logs.

## Server logs

`run/pz-server.log`; PZ stdout+stderr; **truncated each start**; `read_log_tail`
(streaming `deque`, `errors=replace`, missing→`[]`); `/logs/?lines=N`
(default **50**, `MAX_LOG_LINES`, load-more `+50`, refresh, scroll-keep,
safe `textContent`, `aria-live`); real-time `/logs/feed/`; `server.view_server_logs`.
**Not** PZ's own `Zomboid/Logs`/`console.txt` unless captured. 

---

## Users, groups & permissions

No Django admin. `/users/` `@login_required`+`@permission_required`; two tabs;
`Role=Group`; `auth.Permission`; `UserProfile` auto-created; migrations. 

**Custom permissions** (`UserProfile.Meta.permissions`): `server.view_server_status`,
`server.change_server_status`, `server.view_server_logs`. 

Safety: no self-delete, keep last superuser, multi-select delete, `@transaction.atomic`, CSRF. 

---

## Roles

**Roles = `django.contrib.auth.models.Group`.** No `Role` model. Assign
`auth.Permission` to a group (popup on create + edit; app.codename + translated
description); users inherit; `@permission_required`. 

---

## Profile

`/profile/` `@login_required`, `enctype=multipart/form-data`, own data only:
`username`, `first_name`, `last_name`, `email`, **avatar** (`upload_to=avatars/`,
`MEDIA_ROOT`, `MEDIA_URL`, live preview `URL.createObjectURL`, `clear_avatar`,
updates sidebar), **theme**, **default language** (`''`=browser). 

---

## Language / i18n

**Spanish source** strings; `{% trans %}`/`{% blocktrans %}`; `gettext_lazy`;
`LANGUAGE_CODE=es`; `LANGUAGES=[es,en]`; `LOCALE_PATHS=code/locale`; **`LANGUAGE_CODE` hardcoded, not env**; PZ `LANG` app `_ENV_NAMES`, not `.env`;
`UserLocaleMiddleware`; `django.views.i18n.set_language`; `django_language`;
**per-user default** + `Accept-Language` fallback. 

```bash
cd code
python manage.py makemessages -l es            # source = English
# edit .po...
python manage.py compilemessages
```
(`makemessages` can't extract `auth.Permission.name`; catalogs filled.) `.po`+`.mo`.

---

## Theme (light/dark)

Dark default; `[data-theme="light"]`; `UserProfile.theme`; `/users/theme/`;
`_theme_toggle`; `prefers-reduced-motion`. (Also `color-scheme`.)

---

## Running without Docker

```bash
cd code
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python manage.py migrate
python manage.py createsuperuser
PZ_SERVER_BINARY=/path/to/start-server.sh python manage.py runserver 0.0.0.0:8000
```
`code/data/db.sqlite3`, `code/run/`, `code/media/`.

---

## Project structure

```
.
├── Dockerfile.dev  docker-compose.yaml  .dockerignore  .gitignore
├── LICENSE  README.md
└── code/
    ├── manage.py  requirements.txt
    ├── ProjectZomboidManager/   settings.py urls.py wsgi.py asgi.py
    ├── locale/{es,en}/LC_MESSAGES/  django.po django.mo
    └── server/
        ├── pz_server.py            PZ process + pidfile + log + version + retries
        ├── accounts_views.py       users/groups/permissions
        ├── context_processors.py   pz_status
        ├── middleware.py           UserLocaleMiddleware
        ├── models.py               UserProfile
        ├── signals.py              auto UserProfile
        ├── views.py                home/logs/status/profile/PZ controls/theme
        ├── urls.py  admin.py  apps.py
        ├── migrations/  0001…
        ├── static/server/css/style.css   (+ no JS framework)
        ├── templates/server/   base + _partials + logs/profile/users/...
        └── tests.py
```

---

## Tests & checks

```bash
python manage.py check
python manage.py test
```
App is not hooked on `manage.py test` (`PZ_AUTOSTART` skips `test`; `PZ` not started; `PZ_AUTOSTART` app-level `AppSetting`, not env).

---

## License & attribution

**MIT License** — see [LICENSE](LICENSE). You may **use, copy, modify, merge,
publish, distribute, sublicense, sell** freely, **provided the copyright +
permission notice is included and you keep attribution**:

> **Project Zomboid Manager — created by Danixu** (© 2026 Danixu)

**"Creado por Danixu."** Not affiliated with The Indie Stone; PZ assets/
trademarks belong to The Indie Stone. Provided **as is**, no warranty.

---

## Contributing

Issues/PRs welcome. Keep `manage.py check` green, i18n `msgfmt`'d, no new
external assets, CSRF + permission checks on state changes. 

**No mass user deletion.**
