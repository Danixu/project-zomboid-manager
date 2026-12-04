# Datos extraíbles de Project Zomboid para el gestor

Documento de revisión: fuentes de datos disponibles en PZ que todavía no se explotan en el gestor, con su utilidad y prioridad.

> Revisado sobre la instalación real: RCON, `db/servertest.db`, `Saves/Multiplayer/servertest`, `Logs/` y `projectzomboid.jar`.

---

## Índice

- [1. RCON](#1-rcon-la-fuente-más-rentable)
- [2. Base de datos `db/<SERVERNAME>.db`](#2-base-de-datos-dbservernamedb)
- [3. Bases de datos del mundo](#3-bases-de-datos-del-mundo)
- [4. Logs](#4-logs-hay-mucho-más-que-server-consoletxt)
- [5. Backups](#5-backups)
- [6. Configuración completa del servidor](#6-configuración-completa-del-servidor)
- [7. Mapas y spawns](#7-mapas-y-spawns)
- [8. Prometheus (opcional)](#8-prometheus-opcional)
- [9. Steam](#9-steam)
- [Prioridad recomendada](#prioridad-que-yo-seguiría)
- [Avisos técnicos](#avisos-técnicos)
- [Ideas / pendientes añadidos](#ideas--pendientes-añadidos)

---

## 1. RCON: la fuente más rentable

Además de los comandos que ya usa el gestor, PZ tiene un sistema de estadísticas en vivo:

| Comando | Qué devuelve | Utilidad |
|---|---|---|
| `stats list` | Grupos: `game, performance, pool, connection, network` | Descubrir métricas |
| `stats game all` | `players`, `zombies-total`, `zombies-simulated`, `zombies-loaded`, `zombies-culled`, `loaded-cells`, `animals-*`, teleports, updates | Dashboard y gráficas |
| `stats performance all` | `fps`, `memory-used/max/free/total`, `min/max/avg-update-period`, pools | Rendimiento real de PZ |
| `stats connection all` | `zombies-killed-today`, `players-killed-by-zombie-today`, `players-killed-by-player-today`, `players-killed-by-fire-today`, `zombified-players-today`, `burned-corpses-today` | Resumen diario |
| `stats network all` | `sent-bps`, `received-bps`, `packet-loss-total`, bytes, buffers | Red y lag |
| `stats version` | Versión y build: `42.22.2 3d39148846` | Versión real del servidor |
| `stats <grupo> <métrica>` | Valor concreto | Tarjetas pequeñas |
| `showoptions` | Todas las opciones efectivas del servidor | Comparar `.ini` vs runtime |
| `worldgen status` | Progreso de generación del mapa | Aviso si está generando |
| `checkModsNeedUpdate` | Comprueba actualizaciones del Workshop; responde en log/chat | Estado de mods |
| `players` | Solo nombres conectados | Lista online |
| `help` | Referencia completa de comandos, ya en español | Paleta de comandos |

**Importante:** `players` no devuelve rol, ping ni SteamID; solo nombres. Para el resto hay que cruzar con la BBDD o con `stats`.

### Comandos de operación

- Configuración: `showoptions`, `changeoption`, `reloadoptions`.
- Servidor: `save`, `quit`, `servermsg`, `clear`, `log`.
- Mapas: `worldgen status/start/stop/recheck`.
- Mods: `checkModsNeedUpdate`, `reloadlua`, `reloadalllua`.
- Administración: `additem`, `addxp`, `addvehicle`, `teleport`, `addkey`, `removeitem`, `removezombies`, `remove`.
- Eventos: `chopper`, `createhorde`, `gunshot`, `alarm`, `lightning`, `thunder`, `startrain`, `stoprain`, `startstorm`, `stopweather`.
- Safehouses: `addtosafehouse`, `kickfromsafehouse`, `releasesafehouse`.
- Moderación: `kickuser`, `banuser`, `banid`, `banip`, `unban*`, `voiceban`, `setaccesslevel`, `grantadmin`, `removeadmin`.
- Whitelist/Steam: `adduser`, `addusertowhitelist`, `addalltowhitelist`, `removeuserfromwhitelist`, `addsteamid`, `removesteamid`.

**Idea clave:** muestrear `stats game/performance/network/connection` periódicamente y guardarlo como ya se hace con las métricas del contenedor. Permitiría gráficas históricas de jugadores, zombis, celdas cargadas, FPS, memoria, ancho de banda y pérdida de paquetes.

---

## 2. Base de datos `db/<SERVERNAME>.db`

Ya se usan `whitelist` y parte de `userlog`, pero hay más.

### Moderación y anti-cheat

La tabla `userlog` tiene:

```text
id, username, type, text, issuedBy, amount, lastUpdate
```

Tipos reales de PZ:

- `Banned`
- `Kicked`
- `AdminLog`
- `DupeItem`
- `LuaChecksum`
- `WarningPoint`
- `UnauthorizedPacket`
- `SuspiciousActivity`

`amount` se usa para sumar **puntos de advertencia/sospecha**. Permite una página de “riesgo por jugador”:

- puntos de advertencia
- puntos de sospecha
- número de kicks
- número de baneos
- últimas acciones y quién las aplicó

Es mucho más potente que el historial de baneos actual.

### Tickets de ayuda

Tabla `tickets`:

```text
id, message, author, answeredID, viewed
```

Permite mostrar:

- tickets pendientes
- tickets sin leer
- autor y mensaje
- si ya tienen respuesta

Responder requiere la base de datos o la interfaz interna de PZ; lo seguro es mostrarlos en modo lectura y enlazar al panel de administración del juego.

### Roles y capacidades

- `role`: id, nombre, descripción, color RGB, `readonly`, posición.
- `capabilities`: matriz de capacidades por rol (248 filas en el servidor actual).
- `defaultRoles`: rol por defecto para nuevo usuario, admin, moderador, etc.

Se puede mostrar una **matriz de permisos PZ** y usar los colores de rol en la interfaz. Editar roles directamente en SQLite no es recomendable porque PZ los reescribe.

### Seguridad y whitelist

`whitelist` contiene:

- `authType`: `1` usuario/contraseña, `2` Google Auth, `3` doble factor.
- `googleKey`: indica si tiene 2FA configurado; nunca mostrar el secreto.
- `ownerid`: cuenta propietaria de Steam (family sharing).
- `steamid`, `displayName`, `lastConnection`.
- `password`: bcrypt; no leer ni exponer.

También existe `allowedsteamid`, la lista de SteamIDs permitidos aunque no estén en whitelist. Ahora mismo está vacía, pero se puede gestionar/mostrar.

---

## 3. Bases de datos del mundo

### `players.db` → mapa en vivo

Tabla `networkPlayers`:

```text
id, world, username, playerIndex, name, steamid,
x, y, z, worldversion, data, isDead, splitUsername
```

Sirve para:

- posición de jugadores conectados
- jugador vivo/muerto
- SteamID y nombre
- mapa de coordenadas en vivo
- última posición conocida

La columna `data` contiene el personaje completo serializado; es opaca y no conviene parsearla sin ingeniería inversa. Con `x/y/z` ya hay bastante.

### `vehicles.db` → vehículos

```text
id, wx, wy, x, y, inMeta, worldversion, data
```

Permite contar vehículos y situarlos en el mapa. El `data` también es binario opaco.

### `WorldDictionaryReadable.lua` → catálogo de objetos

En el mundo actual hay **5.529 registros** con:

```lua
registryID, fulltype, modID, existsAsVanilla,
isModded, obsolete, removed
```

Muy útil para:

- detectar objetos eliminados u obsoletos por mods
- contar objetos por mod
- detectar mods que ya no aportan objetos
- avisar de posibles problemas al cargar saves

`WorldDictionaryLog.lua` guarda el histórico entre ejecuciones; se pueden comparar ejecuciones para ver qué cambió.

### `Crafting/AllRecipes.txt`

Referencia de recetas y tags del sistema de crafteo de B42. Útil si se quiere un navegador de recetas, aunque no es crítico para administración.

### Lo que no merece mucho la pena

`map_meta.bin`, `map_zone.bin`, `zpop`, `apop`, `z_outfits.bin`, etc. son binarios internos. Se pueden investigar, pero no dan valor rápido y son frágiles entre versiones.

---

## 4. Logs: hay mucho más que `server-console.txt`

En `Logs/<run>/` PZ genera, según configuración:

| Archivo | Contenido | Uso |
|---|---|---|
| `DebugLog-server.txt` | errores, warnings, errores Lua, problemas de mods/scripts | Página de diagnóstico |
| `admin.txt` | acciones de administración | Auditoría |
| `cmd.txt` | comandos enviados por clientes, filtrados por `ClientCommandFilter` | Auditoría/diagnóstico |
| `ClientActionLogs.txt` | acciones habilitadas en `ClientActionLogs` | Anti-cheat/auditoría |
| `PerkLog.txt` | cambios de habilidades, perks, horas sobrevividas | Progresión de jugadores |
| logger `pvp` | kills, hits, cambios de safety, coordenadas, arma, daño | Historial PvP |
| `chat.txt` | eventos del chat; en las pruebas solo aparece la inicialización | Poco fiable para mensajes |

`ClientActionLogs` ya viene con:

```ini
ClientActionLogs=ISEnterVehicle;ISExitVehicle;ISTakeEngineParts;
```

y se puede ampliar. `PerkLogs=true` y `PVPLogToolFile=true` ya están activos.

Esto permitiría:

- feed de acciones por jugador
- historial de kills/PvP
- progresión de skills
- comandos sospechosos
- errores de mods agrupados por script
- historial de ejecuciones/crashes con los directorios `logs_*`

---

## 5. Backups

PZ crea automáticamente:

```text
backups/startup/backup_1..5.zip
backups/version/backup_1.zip
```

Cada zip contiene:

```text
options.ini
db/<server>.db
Server/*.ini
Server/*SandboxVars.lua
Saves/Multiplayer/<server>/...
```

Página de backups implementada en el gestor:

- listar backups automáticos con fecha/tamaño/contenido
- descargar
- restaurar con el servidor parado
- crear backups manuales
- subir backups ZIP de otra instalación
- borrar backups
- restaurar un backup subido en el perfil actual, renombrando sus ficheros
  de mundo, base de datos y servidor al perfil seleccionado

Es probablemente una de las features con mejor relación esfuerzo/valor.

---

## 6. Configuración completa del servidor

`servertest.ini` tiene **184 opciones**, muchas con comentarios en español, mínimos, máximos y valores por defecto. El gestor solo expone una parte.

Se puede:

- mostrar todas las opciones efectivas vía `showoptions`
- comparar `.ini` con lo que PZ tiene cargado
- marcar opciones que requieren reinicio
- editar un subconjunto seguro
- añadir ajustes que hoy no están: `DiscordEnable`, `WebhookAddress`, `PVPLogToolFile`, `PerkLogs`, `ClientActionLogs`, `ClientCommandFilter`, backups, etc.

`SandboxVars.lua` también tiene cientos de ajustes con comentarios en español. Un editor de sandbox (aunque sea de los valores más usados) sería muy potente.

---

## 7. Mapas y spawns

- `Server/<name>_spawnregions.lua`
- `Server/<name>_spawnpoints.lua`
- `media/maps/<mapa>/worldmap.png`
- `media/maps/<mapa>/worldmap.xml`

Con `players.db`/`vehicles.db` y `worldmap.png` se puede hacer un **mapa en vivo** con jugadores y vehículos. Requiere trabajo de proyección de coordenadas, pero es viable.

---

## 8. Prometheus (opcional)

PZ lleva un exportador Prometheus interno. Se activa añadiendo argumentos JVM:

```text
-DprometheusPort=9000
-DprometheusHost=0.0.0.0
```

Expone `/metrics` con:

- métricas JVM (GC, threads, memoria nativa, clases)
- coordenadas de jugadores
- histogramas de paquetes
- métricas de proceso

Es útil para métricas profundas, pero para el día a día **RCON `stats` es suficiente y no requiere tocar el arranque**.

---

## 9. Steam

Con los `steamid` de `whitelist` se puede obtener:

- avatar
- nombre público
- estado del perfil
- posibles bans VAC (si se usa API key)

También se puede cruzar `stats version` con la build de SteamCMD para avisar de actualizaciones. La parte de Workshop ya está cubierta.

---

## Prioridad que yo seguiría

### Fase 1 — rápido y muy útil

- [x] **Métricas PZ en vivo** con `stats game/performance/network/connection` + histórico.
- [x] **Moderación/anti-cheat**: `userlog`, warning points, kicks, bans, `tickets`.
- [x] **Pestañas de logs**: `admin`, `cmd`, `ClientActionLogs`, `PerkLog`, PvP y diagnóstico de errores.
- [x] **Backups**: listar, descargar y restaurar.
- [x] **Opciones efectivas** con `showoptions`, `checkModsNeedUpdate` y aviso de `worldgen`.

> Fase 1 implementada: páginas `PZ Status`, `Moderación` y `Copias de seguridad`, fuentes de logs y muestreador histórico de métricas PZ. La restauración de backups se rechaza mientras PZ está en marcha y reasigna los archivos al usuario de PZ (`steam`).

### Fase 2 — más trabajo

- [x] **Mapa en vivo** con `players.db`, `vehicles.db` y `worldmap.png`.
- [x] **Perfil de jugador PZ**: última conexión, auth/2FA, warning points, historial de kicks/bans, perks.
- [x] **Salud de mods**: objetos del `WorldDictionary`, eliminados/obsoletos, errores de carga, mods desactualizados.

> Fase 2 implementada: mapa en vivo con jugadores/vehículos y preview cacheado del `worldmap.png`, perfil individual de jugador PZ con acceso desde Usuarios PZ/Moderación, y página de salud de mods con registro de objetos, errores y comprobación de actualizaciones.

### Fase 3 — avanzado

- [x] Editor de sandbox y de todas las opciones del servidor.
- [x] Navegador de objetos/recetas.
- [x] Prometheus y métricas JVM profundas.

> Fase 3 implementada: editor completo del INI y de `SandboxVars.lua` conservando comentarios/estructura, navegador paginado de objetos y recetas, y tarjeta JVM/Prometheus con endpoint local opcional.

---

## Avisos técnicos

- La BBDD de PZ se debe leer **siempre en modo read-only**; PZ la reescribe y puede bloquearla.
- `players.db` y `vehicles.db` están vivos mientras hay jugadores; hay que tolerar bloqueos y no escribir.
- Los blobs `data` de jugadores/vehículos son opacos; no conviene parsearlos.
- `stats` solo funciona con el servidor en marcha y RCON configurado.
- Los logs `cmd.txt`, `ClientActionLogs.txt` y `PerkLog.txt` dependen de sus opciones del `.ini`.
- Los binarios `map_meta.bin`, `zpop`, etc. no son una buena inversión.
- `chat.txt` no parece registrar mensajes de jugadores de forma fiable; para chat real habría que usar otro mecanismo.

---

## Ideas / pendientes añadidos

<!-- Añadir aquí nuevas ideas, hallazgos y decisiones. -->

- [x] Backups manuales, subida de ZIP, borrado y restauración en un perfil nuevo.
- [x] Matriz de capacidades/permisos de PZ, roles por defecto y colores de rol.
- [x] Gestión de `allowedsteamid` y bans por SteamID/IP.
- [x] Comparación del `.ini` con las opciones efectivas de `showoptions`.
- [x] Histórico/diff de `WorldDictionaryLog.lua` entre ejecuciones.
- [x] Aviso de actualización del servidor comparando la build instalada con la publicada en Steam.
- [x] Datos públicos de Steam: avatar, nombre, estado, visibilidad y VAC/baneos (clave API opcional para VAC).
