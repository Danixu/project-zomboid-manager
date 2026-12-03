# TODO — Cobertura de `entry.sh` del servidor PZ

Origen revisado: [`Danixu/project-zomboid-server-docker/scripts/entry.sh`](https://github.com/Danixu/project-zomboid-server-docker/blob/main/scripts/entry.sh)
y `scripts/search_folder.sh`.

Contexto: este proyecto usa `ENTRYPOINT []` (`Dockerfile:56`), por lo que el
`entry.sh` de la imagen base **no se ejecuta**. Todo lo que hacía debe estar
implementado en la aplicación.

## Veredicto

La app cubre casi todas las **variables de configuración**, pero **no sustituye
completamente a `entry.sh`**. Faltan funcionalidades de lógica (presets, mapas,
apagado ordenado, usuario/permisos), no solo opciones de la UI.

## Cobertura actual

| Funcionalidad de `entry.sh` | Estado | Implementación actual |
|---|---|---|
| `FORCESTEAMCLIENTSOUPDATE` | ✅ | `pz_server._apply_pre_start_actions()` |
| `FORCEUPDATE` + `STEAMAPPBRANCH` | ✅ | `pz_server._apply_pre_start_actions()` |
| `MIN_MEMORY` / `MAX_MEMORY` | ✅ | `pz_config.cli_args()` |
| `MEMORY` (alias único) | ⚠️ | no soportado; solo Min/Max |
| `SOFTRESET` | ✅ | `pz_config.cli_args()` → `-Dsoftreset` |
| `COOP`, `NOSTEAM`, `DEBUG` | ✅ | `pz_config.cli_args()` |
| `CACHEDIR` | ✅ | CLI `-cachedir` + entorno |
| `MODFOLDERS` | ✅ | `pz_config.cli_args()` |
| `ADMINUSERNAME`, `ADMINPASSWORD` | ✅ | `pz_config.cli_args()` |
| `SERVERNAME`, `IP`, `PORT` | ✅ | `pz_config.cli_args()` |
| `STEAMVAC`, `STEAMPORT1`, `STEAMPORT2` | ✅ | `pz_config.cli_args()` |
| `PASSWORD`, `RCONPASSWORD`, `PUBLIC`, `DISPLAYNAME`, `UDPPORT` | ✅ | `pz_config.write_server_ini()` |
| `MOD_IDS`, `WORKSHOP_IDS` | ⚠️ | se escriben siempre; no respetan `SELF_MANAGED_MODS` |
| `SERVERPRESET` / `SERVERPRESETREPLACE` | ❌ | solo UI + `disarm_server_preset()`; no copia el preset |
| `search_folder.sh` (detectar/copiar mapas) | ❌ | no implementado |
| `Map=` + `_spawnregions.lua` | ❌ | no implementado |
| `LD_LIBRARY_PATH` | ✅ | `pz_server._start_attempts()` |
| Aviso de `LANG` no generado | ⚠️ | la UI solo lista locales generados; no avisa de un valor guardado inválido |
| `chown -R steam:steam` + `chmod 755 Zomboid` | ❌ | no se hace |
| `runuser -u steam` | ❌ | PZ se ejecuta como `root` |
| Apagado ordenado con FIFO + `quit` | ✅ | FIFO `run/pz-console.fifo`; `stop_server()` espera 60 s antes de SIGKILL |
| Separador `--` entre argumentos JVM y del juego | ⚠️ | no se emite |

## Tareas pendientes (por prioridad)

### 1. Apagado ordenado (crítico: pérdida de mundo) — ✅ implementado

- [x] Enviar `quit` a la consola de PZ para que guarde antes de salir,
      equivalente a la FIFO de `entry.sh` (`run/pz-console.fifo`).
- [x] `pz_server._launch_once()` usa la FIFO como `stdin` (ya no `DEVNULL`).
- [x] `pz_server.stop_server()` espera **60 s** (`PZ_STOP_TIMEOUT`) antes de
      `SIGKILL`; si la FIFO no está disponible, intenta `quit` por **RCON**
      (mismas órdenes de consola) y, si tampoco, usa `SIGTERM` como fallback.
- [x] Parar/reiniciar desde la UI usan `stop_server_async()` /
      `restart_server_async()` (la petición HTTP no se bloquea).
- [x] `SIGTERM`/`SIGINT` del contenedor llaman al apagado ordenado
      (`install_shutdown_handlers()` en `AppConfig.ready`).
- [x] `docker-compose.yaml` sube `stop_grace_period` a **120 s**.
- [ ] Verificación manual con un mundo grande: reiniciar PZ una vez para que
      arranque con la FIFO y comprobar que `docker compose stop` guarda antes
      de salir.

### 2. Presets de mundo

- [ ] Copiar `media/lua/shared/Sandbox/<SERVERPRESET>.lua` a
      `<CACHEDIR>/Server/<SERVERNAME>_SandboxVars.lua` cuando no exista o
      cuando `SERVERPRESETREPLACE` esté activo.
- [ ] Validar que el preset existe y abortar/avisar si no.
- [ ] Ejecutar `dos2unix` y `chmod 644` sobre el archivo copiado.
- [ ] Mantener `disarm_server_preset()` para que el reemplazo no se repita en
      cada arranque.
- [ ] Añadir tests de esta preparación previa al arranque.

### 3. Mapas de mods y spawnregions

- [ ] Implementar el equivalente a `search_folder.sh`: escanear
      `steamapps/workshop/content/108600/*/mods/*/media/maps`.
- [ ] Copiar solo los mapas que falten a `media/maps`.
- [ ] Fusionar `Map=` conservando el orden actual, sin duplicados y dejando
      `Muldraugh, KY` al final.
- [ ] Añadir los `spawnpoints.lua` de los mapas nuevos a
      `<SERVERNAME>_spawnregions.lua` si el archivo ya existe.
- [ ] Añadir tests para mapas duplicados, mapas nuevos y archivo de
      spawnregions inexistente.

### 4. `SELF_MANAGED_MODS`

- [ ] Cuando `SELF_MANAGED_MODS=1`, no escribir `Mods` ni `WorkshopItems` en
      el INI.
- [ ] Mantener el comportamiento actual cuando esté desactivado.
- [ ] Añadir test para evitar que se sobrescriba la configuración manual.

### 5. Usuario y permisos

- [ ] Decidir si PZ debe ejecutarse como `steam` en lugar de `root`.
- [ ] Si aplica, usar `runuser`/equivalente al lanzar el proceso.
- [ ] Replicar `chown -R steam:steam` sobre workshop y `Zomboid`.
- [ ] Replicar `chmod 755` sobre `Zomboid`.
- [ ] Revisar propietarios de `./data` y `./workshop-mods` en Docker Compose.

### 6. Diferencias menores

- [ ] Emitir el separador `--` entre argumentos JVM y argumentos del juego.
- [ ] Soportar el alias `MEMORY` además de `MIN_MEMORY`/`MAX_MEMORY`.
- [ ] Avisar si `LANG` no está generado en la imagen.
- [ ] Revisar si merece la pena alinear el orden de argumentos con `entry.sh`.

## Referencias de código

- `code/server/pz_server.py`
  - `_apply_pre_start_actions()` — Steam client / force update.
  - `_start_attempts()` — argumentos, entorno, `LD_LIBRARY_PATH`, arranque.
  - `_launch_once()` — `stdin` = FIFO de consola, `start_new_session`.
  - `send_console_command()` — escribe comandos en `run/pz-console.fifo`.
  - `stop_server()` — `quit` + espera 60 s + SIGKILL; `SIGTERM` fallback.
  - `install_shutdown_handlers()` — SIGTERM/SIGINT del contenedor.
- `code/server/pz_config.py`
  - `SECTIONS`, `APP_SECTIONS`, `DEFAULTS`, `APP_DEFAULTS`.
  - `cli_args()`, `env()`.
  - `INI_KEYS`, `write_server_ini()`.
  - `disarm_server_preset()`.
- `code/server/templates/server/server_config.html` — selector de presets.
- `Dockerfile` — `ENTRYPOINT []`, `CMD` de Django.
