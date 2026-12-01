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
- [Development (no real PZ)](#development-no-real-pz)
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
  restarts / containers, PID-reuse + zombie + self checks), **`PZ_AUTOSTART`**,
  not launched for `migrate`/`test`/etc., `PZ_SERVER_ARGS` passthrough.
- **Live Server Logs.** `pz-server.log` = PZ subprocess **stdout+stderr**,
  **truncated on each start**; page `/logs/`, **real-time** (`/logs/feed/` +
  `setInterval`), last **50** + **load more**, permission-gated.
- **Server status in the header** on every screen: tri-state
  (**Starting / Running / Stopped**), **version**, toggle **Start/Stop** +
  **Restart**, **real-time**, permission-gated.
- **Version detection.** `unknown` → `PZ_VERSION` → `version.txt` →
  parse `pz-server.log` (`version=X.Y.Z`, `versionNumber=`, `key='version'
  value='…'`, `ZNet … version`, Build 41 `41.78.x` / Build 42 `42.x`); **never
  mistakes `java.*`/`os.version`, `version:` OS, `fmod`, `version=7`**.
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
  `27015/tcp`,`16262-16272/tcp`; `ADMINPASSWORD` (first start) / `RCONPASSWORD`
  etc. belong to **PZ**, not Django.
- **`.dockerignore` / `.gitignore`.**

---

## Project Zomboid (real PZ)

Point at the launcher (no need for a fake):

```yaml
PZ_SERVER_BINARY: /home/steam/pz-dedicated/start-server.sh   # real PZ in image
PZ_SERVER_DIR: /home/steam/pz-dedicated
PZ_AUTOSTART: "1"
```

`start-server.sh` passes `"$@"`; `PZ_SERVER_ARGS` are appended. **Admin user
for PZ is a PZ concern** (`ADMINUSERNAME`/`ADMINPASSWORD`, `RCONPASSWORD`,
`SERVERNAME`, `NOSTEAM`, … — base image `danixu86`, app 380870); this app just
execs `start-server.sh`. With `ENTRYPOINT []` the base image's `entry.sh`
isn't run, so **your own wrapper script** that injects those args (or
`PZ_SERVER_ARGS`) is the way. `PZ_SERVER_BINARY`→ wrapper. 

`PZ_SERVER_ARGS` = `shlex.split`. `LD_LIBRARY_PATH` prepended; `cwd`=binary
dir; `stdin=DEVNULL`; `start_new_session`; **`env` inherits `os.environ`**
(**`PZ_*`, `ADMINPASSWORD`, etc. propagate to the subprocess**) — **not**
`env=…` stripped.

---

## Configuration (env)

App (`PZ_*`, env wins → Django setting → default):

| Var | Default | Notes |
|-----|---------|-------|
| `PZ_SERVER_BINARY` | `start-server.sh`/`ProjectZomboidServer(64)`/`PZ_SERVER_DIR`/`PATH` | launcher path; set `/app/scripts/fake-pz-server.sh` for testing |
| `PZ_SERVER_DIR` | `/home/steam/pz-dedicated` (Docker) | PZ install dir |
| `PZ_SERVER_ARGS` | `''` | extra args, shell-style |
| `PZ_AUTOSTART` | `1` | `0/false/no/off` disables; skipped on `test`/`migrate`/`check`/…, reloader parent |
| `PZ_START_RETRIES` | `5` | extra attempts; total `1+N`; `0`=no retry |
| `PZ_RETRY_DELAY` | `5` | seconds between attempts; cancellable |
| `PZ_RUN_DIR` | `<repo>/code/run` | `pz-server.pid`, `pz-server.log` |
| `PZ_VERSION` | — | version override (`unknown` otherwise) |
| `DJANGO_SETTINGS_MODULE` | `ProjectZomboidManager.settings` | |

Django standards also apply (`SECRET_KEY`, `DEBUG`, `ALLOWED_HOSTS=*`,
`DATABASES`, `MEDIA_ROOT`, `LOCALE_PATHS`, `LANGUAGE_CODE`, `LANGUAGES`, …).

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
`LANGUAGE_CODE=es`; `LANGUAGES=[es,en]`; `LOCALE_PATHS=code/locale`;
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

## Development (no real PZ)

`PZ_SERVER_BINARY=/app/scripts/fake-pz-server.sh` (`PZ_AUTOSTART=1`). 
`code/scripts/fake-pz-server.sh` POSIX `sh`, **never stops** (`exec tail -f
/dev/null`), prints `version=X`, `--version`. 

**Simulated failure** to test retries: `PZ_FAKE_ALWAYS_FAIL=1`, `PZ_FAKE_FAIL_RATE=0..1`
(`awk` `srand`), `PZ_FAKE_FAIL_EXIT_CODE`, `PZ_FAKE_VERSION`; or
`PZ_AUTOSTART=0`. **`PZ_START_RETRIES`/`PZ_RETRY_DELAY`.** 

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
    ├── scripts/fake-pz-server.sh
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
App is not hooked on `manage.py test` (`PZ_AUTOSTART` skips `test`; `PZ` not started).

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
