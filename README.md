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
- **Live Server Logs.** `pz-server.log` = PZ subprocess **stdout+stderr**,
  **truncated on each start**; page `/logs/`, **real-time** (`/logs/feed/` +
  `setInterval`), last **50** + **load more**, permission-gated.
- **System performance card** (home page, `server.view_server_status`):
  **CPU / RAM / disk / network** with **last-hour sparklines**; live updates.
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

- **Python 3.13+**, **Django 6.1.3**, **SQLite** (`code/db.sqlite3`).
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
- A persistent place for `code/db.sqlite3` + `code/run/` + `code/media/`.

---

## Run with Docker

```bash
docker compose up -d --build
# first time:
docker compose exec web python manage.py migrate
docker compose exec web python manage.py createsuperuser
# open http://localhost:8000
```

`docker-compose.yaml`: `web` → `python manage.py runserver 0.0.0.0:8000`,
`0.0.0.0:8000:8000`, `./code:/app`, env below.

- **8000** = Django. **PZ**: `16261/udp`,`16262/udp`,`8766/udp`,`8767/udp`,
  `27015/tcp`,`16262-16272/tcp`. `ADMINPASSWORD`/`RCONPASSWORD`… are **PZ server
  options in this app** (`_ENV_NAMES`, app perfil, INI/CLI), not Django; `ADMINPASSWORD`
  perfil (first start; `-adminpassword` if set); `RCONPASSWORD`→INI; not env.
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

`start-server.sh` passes `"$@"`; `PZ_SERVER_ARGS` are appended. **PZ admin
and server options are configured in this app** (`ADMINUSERNAME`/`ADMINPASSWORD`,
`RCONPASSWORD`, `SERVERNAME`, `NOSTEAM`, … per-server `_ENV_NAMES` + INI, app
380870 base); this app passes matching CLI + INI itself. With `ENTRYPOINT []`
the base image's `entry.sh` isn't run. `PZ_SERVER_BINARY`→wrapper still works. 

`PZ_SERVER_ARGS` = `shlex.split`. `LD_LIBRARY_PATH` prepended; `cwd`=binary
dir; `stdin=DEVNULL`; `start_new_session`; **`env=os.environ.copy()`, then sanitized**: `_ENV_NAMES | {CACHEDIR,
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
| `PZ_SERVER_DIR` | `/home/steam/pz-dedicated` (Docker) | PZ install dir; `_setting`; `Dockerfile`; app-DB wins; `list_server_presets` `os.environ`; `_start_attempts` pops |
| `PZ_SERVER_ARGS` | `''` | extra args `shlex.split`; `_setting`; app-DB wins; `.env` no; popped child |
| `PZ_AUTOSTART` | `0` (app-level `AppSetting`; **not** env; `_ENV_NAMES` no) | app `app_flag('PZ_AUTOSTART', default=False)`; set in app-settings; default OFF; skipped `test`/`migrate`/`check`/…, reloader; `_start_attempts` pops |
| `PZ_START_RETRIES` | `5` | extra attempts; total `1+N`; `0`=no retry; `_setting`; app-DB; `.env` no; not popped |
| `PZ_RETRY_DELAY` | `5` | seconds between attempts; cancellable; `_setting`; app-DB; `.env` no; not popped |
| `PZ_RUN_DIR` | `<repo>/code/run` | `pz-server.pid`, `pz-server.log`; `_setting`; app-DB; `.env` no; not popped |
| `PZ_VERSION` | — | version override (`unknown` otherwise); `_setting`; app-DB; `.env` no; not popped |
| `DJANGO_SETTINGS_MODULE` | `ProjectZomboidManager.settings` | |

Django **settings** `SECRET_KEY`, `DEBUG`, `ALLOWED_HOSTS`, `DATABASES`,
`MEDIA_ROOT`, `LOCALE_PATHS`, `LANGUAGE_CODE`, `LANGUAGES`, … are **hardcoded
in `settings.py`, not read from env**; `.env` cannot override them. Only
`DJANGO_SETTINGS_MODULE` + `RUN_MAIN`.

---

## PZ process control + retries

`server.pz_server`. `Popen` background; **pidfile** `run/pz-server.pid`
(`pid starttime`, PID-reuse/zombie/self safe); `_already_running`; **log
truncated once per start**. A start attempt fails on `OSError` **or** early
exit (`SETTLE_TIME=0.5`); `_terminate_quietly`; `_clear_pidfile`;
**`PZ_START_RETRIES=5`,`PZ_RETRY_DELAY=5`**; `_cancel_start`
(`threading.Event`,`stop_server`→cancel; `Event.wait`); `start_server_async`
(daemon thread, `is_starting`); `stop_server` SIGTERM→SIGKILL+reap;
`restart_server`. UI permission `server.change_server_status`. 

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
- `GET /server-metrics/history/?minutes=60` — last-hour series
  `[{t,cpu,mem,disk,rx,tx}]`, oldest→newest (`minutes` clamped 1..1440).

A **background daemon thread** (`server.metrics_sampler`, started in
`ServerConfig.ready`; one process samples via a `run/metrics-sampler.lock`
flock; skipped for `migrate`/`test`/etc. + reloader parent + `PZ_METRICS_ENABLED=0`)
samples every **`PZ_METRICS_SAMPLE_INTERVAL`** s (default **10**), stores
`SystemMetricSample` rows, prunes beyond **`PZ_METRICS_RETENTION`** s (default
**7200**); never crashes the app; table missing → empty. Nothing external:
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

- `POST /rcon/exec/` (CSRF + perm) `command` → `{ok,command,output}` /
  `{ok:false,error}` (empty→400, not running→409, RCON off→400,
  auth→401, RCON error→502); single line, NUL-stripped, length-capped.
- `GET /rcon/status/` → `{host,port,endpoint,rcon_enabled,pz_running,
  pz_starting,connected,error}` (no secrets).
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
`code/db.sqlite3`, `code/run/`, `code/media/`. 

---

## Project structure

```
.
├── Dockerfile  docker-compose.yaml  .dockerignore  .gitignore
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
