# Improvements — Project Zomboid Manager

Registro de mejoras detectadas para tenerlas controladas. No es una lista
cerrada: sirve para priorizar, asignar y marcar avances.

- **Última revisión:** 2026-12-05
- **Rama de trabajo actual:** `fix/ui_improvements`
- **Referencia:** análisis sobre el estado del repositorio en el commit `5473d57`.

## Cómo usar este documento

1. Cada mejora tiene un identificador (`IMP-XXX`) estable.
2. Cambia la columna **Estado** a `En curso` al empezar y a `Hecho` al terminar.
3. Si una mejora se descarta, márcala como `Descartada` y anota el motivo.
4. Añade nuevas filas al final de la sección correspondiente con el siguiente ID libre.
5. Al cerrar una mejora, enlaza el commit/PR en la columna **Notas**.

### Leyenda

| Campo | Valores |
|---|---|
| Prioridad | `Alta`, `Media`, `Baja` |
| Esfuerzo | `S` (< 2 h), `M` (2–8 h), `L` (> 8 h) |
| Estado | `Pendiente`, `En curso`, `Hecho`, `Descartada`, `Diferida` |

---

## 1. Prioridad alta — seguridad, CI y despliegue

| ID | Mejora | Prioridad | Esfuerzo | Estado | Notas |
|---|---|---|---|---|---|
| IMP-001 | Añadir CI en GitHub Actions: tests, `manage.py check`, migraciones, `check --deploy` y lint; build de imagen manual/tags | Alta | M | Hecho | `.github/workflows/ci.yml`; el build Docker se limita a `workflow_dispatch` y tags por el tamaño de la imagen base |
| IMP-002 | Añadir `ruff` + `pre-commit` y corregir los avisos iniciales | Alta | S | Hecho | `pyproject.toml` y `.pre-commit-config.yaml`; 28 avisos corregidos, incluidas imports y variables sin uso |
| IMP-003 | Añadir `dependabot.yml` para pip y la imagen base | Alta | S | Hecho | `.github/dependabot.yml`: pip, docker y GitHub Actions, semanal y agrupado. Dependabot puede no detectar la base PZ porque el Dockerfile usa `ARG` + `FROM ${PZ_BASE_IMAGE}`; revisar manualmente esas actualizaciones |
| IMP-004 | Endurecer `production_settings.py`: fallar si falta `DJANGO_SECRET_KEY`, exigir `DJANGO_ALLOWED_HOSTS` y no caer en valores inseguros | Alta | S | Hecho | `ImproperlyConfigured` si falta/cae vacío cualquiera de las dos; sin fallback al secreto hardcodeado ni a `['*']`. `.env.example` las marca como obligatorias, README actualizado y Dockerfile usa valores de build solo para `collectstatic`. Tests en `ProductionSettingsTests` |
| IMP-005 | Exponer flags de seguridad por entorno: `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE`, `SECURE_HSTS_SECONDS`, `SECURE_CONTENT_TYPE_NOSNIFF`, `X_FRAME_OPTIONS`, `SECURE_SSL_REDIRECT` | Alta | S | Hecho | Variables `DJANGO_*` en `production_settings.py`; cookies y redirect seguros por defecto tras `DJANGO_USE_X_FORWARDED_PROTO=1`; HSTS opt-in. Añadidos `SECURE_HSTS_INCLUDE_SUBDOMAINS`/`PRELOAD`, validación de valores, `.env.example`, README y `check --deploy` limpio en CI |
| IMP-006 | Cambiar a `CompressedManifestStaticFilesStorage` para cache-busting real de CSS/JS | Alta | S | Hecho | `production_settings.py` usa `whitenoise.storage.CompressedManifestStaticFilesStorage`; `collectstatic` genera nombres hasheados y las plantillas usan `{% static %}`. Test en `ProductionSettingsTests` |
| IMP-007 | Healthcheck más completo: comprobar BD y, opcionalmente, estado de PZ | Media | S | Descartada | Se mantiene el healthcheck simple de `/login/`. No se comprueba PZ porque puede estar legítimamente parado y reiniciar la web por eso no aporta. Tampoco se comprueba la BD: reiniciar el contenedor web porque la BD falle no arregla nada y puede provocar reinicios en cascada |
| IMP-008 | Protección contra fuerza bruta en login (`django-axes` o middleware propio) | Alta | M | Hecho | Implementación propia sin dependencias: `server/brute_force.py` + `RateLimitedLoginView`. Límites por IP+usuario e IP, ventana y bloqueo configurables, HTTP 429 con `Retry-After`, soporte opcional de `X-Forwarded-For` y tests. La respuesta bloqueada no valida el formulario: muestra siempre el mismo mensaje, sin revelar si la contraseña era correcta |

## 2. Operación y protección de datos

| ID | Mejora | Prioridad | Esfuerzo | Estado | Notas |
|---|---|---|---|---|---|
| IMP-010 | Backup automático programado de la BD del manager (usuarios, grupos, perfiles, ajustes) | Alta | M | Hecho | `server/db_backup.py` + scheduler en segundo plano + comando `backup_manager_db`. SQLite usa la API de backup, PostgreSQL `pg_dump --format=custom` y MariaDB/MySQL `mysqldump`/`mariadb-dump` + gzip. Configurable con `DB_BACKUP_*`; la imagen incluye los clientes necesarios |
| IMP-011 | Retención configurable de backups (automáticos, subidos y de la app) | Media | M | Hecho | PZ automáticos: `BackupsCount` (5 por defecto) en el INI. Manuales/subidos del manager y BD del gestor: configurables en **Ajustes de aplicación → Backups** (`PZ_BACKUP_*_KEEP` 10, `DB_BACKUP_KEEP` 7, `0` = sin límite en PZ), persistidos en `AppSetting`; las variables de entorno son solo defaults. Tests añadidos |
| IMP-012 | Snapshot automático `pre-restore` antes de restaurar un backup | Alta | S | Hecho | `restore_backup()` crea un ZIP `pre_restore` del perfil destino antes de modificar nada y aborta si el snapshot falla. El snapshot aparece en la tabla de backups y comparte la retención de los manuales. Tests añadidos |
| IMP-013 | Auditoría de acciones del manager (usuario, acción, fecha, IP) | Media | M | Hecho | Modelo `AuditLog` + helper `server/audit.py`. Registra arranque/parada/reinicio, backups, usuarios/grupos/permisos, ajustes y login. Página `/audit/` con filtros y paginación, permiso `server.view_audit_log` y retención configurable en **Ajustes de aplicación → Audit** (`AUDIT_LOG_RETENTION_DAYS`, 90 por defecto, mínimo 1) |
| IMP-014 | Usar o retirar `django-crontab` (está en `requirements.txt` sin uso) | Baja | S | Descartada | Retirado de `requirements.txt`. Las tareas programadas son hilos internos con lock de proceso (métricas, estadísticas de PZ, backups de BD y retención de auditoría); no se necesita cron ni procesos Django adicionales |
| IMP-015 | Revisar logging de los `except Exception` (79 en la revisión inicial; 88 actuales): asegurar contexto y no ocultar errores reales | Media | M | Hecho | Fase 1: eliminados los 19 `except Exception: pass`; BD/configuración estrechados a `DatabaseError` con log contextual (debug si falta la tabla antes de migrar, warning si es un fallo real); bucles y features opcionales mantienen el catch amplio pero ya registran contexto/traceback. Tests de fallback y logging añadidos. IMP-034 queda para la documentación fina de los `# noqa` restantes |
| IMP-016 | Rotación/retención configurable de muestras de métricas y logs propios | Baja | S | Hecho | Muestras del sistema y de PZ con retención en horas desde **Ajustes de aplicación → Metrics**; rotación de `manager.log` (tamaño y número de ficheros) desde **→ Logs**, aplicada al guardar. Defaults por entorno mantenidos. Tests añadidos |

## 3. UX y accesibilidad

| ID | Mejora | Prioridad | Esfuerzo | Estado | Notas |
|---|---|---|---|---|---|
| IMP-020 | Estado “cargando” en botones AJAX: deshabilitar + spinner para evitar dobles envíos | Media | S | Hecho | `loading.js` global: deshabilita el botón y muestra spinner en formularios POST, start/stop/restart y acciones AJAX de PZ Users (`actionBusy`). Los formularios gestionados por AJAX usan `data-managed-loading`; spinner CSS respeta `prefers-reduced-motion` |
| IMP-021 | `aria-live` en zonas que cambian (estado del servidor, métricas) y `aria-busy` en acciones | Media | S | Hecho | `role="status"` + `aria-live="polite"` en estado del header, home, PZ Status y resumen de métricas; `aria-busy` en botones/formularios de carga y en las tarjetas de métricas mientras refrescan |
| IMP-022 | Respetar `prefers-reduced-motion` en animaciones y transiciones | Baja | S | Hecho | Regla global para desactivar transiciones, animaciones y scroll suave cuando el usuario pide movimiento reducido |
| IMP-023 | Revisar foco al abrir/cerrar modales `<dialog>` | Media | S | Hecho | `dialog_focus.js` parchea `showModal()` para recordar el elemento activo y devuelve el foco al cerrar (salvo que otro modal esté abierto) |
| IMP-024 | Persistir filtros y preferencias en `localStorage` (logs, rango de métricas, pestaña) | Baja | S | Hecho | `prefs.js` global: filtro/nivel/wrap/follow/fuente de logs, rango de métricas del sistema y de PZ, y pestaña del navegador de contenido. Los valores inválidos vuelven a los defaults |
| IMP-025 | Revisar confirmaciones en acciones destructivas (usuarios, grupos, start/stop/restart) | Media | S | Hecho | Usuarios/grupos ya tenían confirmación; añadida a Stop y Restart del header (AJAX) sin afectar a Start. Backups/perfiles mantienen las suyas |
| IMP-026 | Revisar contraste y estados hover/focus en ambos temas tras los últimos cambios | Baja | S | Hecho | Revisado el contraste de ambos temas: `--text-dim` corregido, acentos/estados del tema claro oscurecidos y botón primario claro con texto blanco. Añadido `:focus-visible` global para enlaces, botones, summaries y elementos con `tabindex`. No se pudo ejecutar axe/Lighthouse en este entorno; revisión manual con ratios WCAG |

## 4. Calidad de código y tests

| ID | Mejora | Prioridad | Esfuerzo | Estado | Notas |
|---|---|---|---|---|---|
| IMP-030 | Tests E2E con Playwright: header AJAX, toasts y feed incremental de logs | Alta | M | Hecho | Suite opt-in en `code/tests_e2e`: arranque con toast y feed incremental. Requiere un servidor vivo; job manual `e2e` en CI (`workflow_dispatch`) |
| IMP-031 | Medir cobertura con `coverage` y fijar un objetivo | Media | S | Hecho | `requirements-dev.txt`, configuración en `pyproject.toml`, objetivo **70%** y paso de cobertura en CI. Cobertura local actual: 73% |
| IMP-032 | Dividir archivos grandes por dominio: `views.py` (1817), `pz_config.py` (1545), `tests.py` (4635) | Baja | L | Hecho | `views.py` queda como agregador de `view_core/logs/config/metrics/tools/backups`; `tests.py` como agregador de `tests_core/server/pz/misc`; y los ajustes de aplicación salen de `pz_config.py` a `app_settings.py`. La API pública se conserva mediante re-exports |
| IMP-033 | Añadir type hints progresivos y `mypy` opcional | Baja | L | Hecho | `mypy` en `requirements-dev.txt`, configuración gradual (`follow_imports=skip`) y CI sobre `metrics.py`/`backups.py`; corregidos dos errores de tipado encontrados |
| IMP-034 | Revisar y documentar los `except Exception` intencionados con `# noqa` y logging | Media | M | Hecho | Convención documentada en README; los catches intencionados restantes tienen motivo `# noqa` y logging/fallback explícito. Sin `except Exception: pass` silenciosos |

## 5. Mejoras mayores / funcionalidad

| ID | Mejora | Prioridad | Esfuerzo | Estado | Notas |
|---|---|---|---|---|---|
| IMP-040 | Sustituir polling por SSE/WebSocket para estado, logs y métricas | Baja | L | Hecho | SSE implementado en `server/stream_views.py`: estado del header, dashboard, métricas del sistema, PZ status, mapa en vivo, estado RCON, Prometheus y logs (PZ + aplicación). Con `EventSource` disponible no hay polling periódico; JSON y polling quedan solo como fallback. Cada conexión SSE ocupa un hilo de Gunicorn |
| IMP-041 | Actualización de PZ con un clic desde “Update available” | Media | L | Hecho | Botón **Update server** en PZ Status cuando hay actualización. Lanza `steamcmd +app_update` en segundo plano, exige PZ detenido, muestra progreso/errores, limpia la caché de versión y registra `server.update` en auditoría |
| IMP-042 | Historial de comandos RCON y comandos favoritos | Baja | M | Hecho | Historial persistente (últimos 100) y favoritos en `localStorage`; paneles desplegables con comandos clicables, estrella para favorito y borrado individual. Se mantiene la navegación ↑/↓ |
| IMP-043 | API con token para automatización (más allá del endpoint Prometheus) | Baja | L | Descartada | Sin un caso de uso real de integración externa. La UI, SSE, Prometheus y los backups automáticos cubren la operación actual; una API añadiría gestión de tokens, permisos, rate limiting y superficie de ataque sin ganancia clara |
| IMP-044 | Añadir más idiomas además de es/en | Baja | M | Diferida | No interesa ahora mismo. La infraestructura i18n ya existe; se valorará añadir un idioma si alguien lo pide explícitamente en GitHub |
| IMP-045 | Programar backups automáticos desde la propia UI | Media | M | Hecho | Nueva sección **Backups** en Server settings: activar backups al arrancar/cambio de versión, periodo en minutos y copias a conservar. Se escriben en el INI (`BackupsOnStart`, `BackupsOnVersionChange`, `BackupsPeriod`, `BackupsCount`), con validación 0–1500 y 1–300 |

## 6. Mapa

Contexto actual: `worldmap.png` mide **10234×8314 px** y pesa **~122 MB**; el
preview que se genera y cachea es de **2200 px de ancho en WebP**. El mapa
hace polling cada 5 s y ya envía jugadores, vehículos, `z`, `in_meta`,
coordenadas, celda y estado online. Todo lo de esta sección reutiliza esos
datos o la imagen ya cargada, sin consultas nuevas a PZ.

### 6.1. Mejoras de coste cero en servidor (solo cliente)

| ID | Mejora | Prioridad | Esfuerzo | Estado | Notas |
|---|---|---|---|---|---|
| IMP-060 | Persistir zoom, posición, toggles y filtros en `localStorage` y en el hash de la URL | Media | S | Hecho | Estado en `localStorage` + hash compartible (`z`, `x`, `y`, toggles, filtros, follow, búsqueda) |
| IMP-061 | Pantalla completa y atajos de teclado (`+`, `-`, flechas, `F`, `Esc`) | Media | S | Hecho | Botón Fullscreen y atajos de teclado |
| IMP-062 | Minimapa de contexto con rectángulo del viewport | Baja | M | Hecho | Minimapa clicable con rectángulo del viewport |
| IMP-063 | Zoom hacia el punto pulsado (doble clic y rueda) | Baja | S | Hecho | Rueda y doble clic centran en el punto |
| IMP-064 | Culling de marcadores fuera del viewport | Media | S | Hecho | Marcadores ocultos fuera del viewport con margen |
| IMP-065 | Clustering de vehículos por celda a poco zoom | Media | M | Hecho | Agrupación por celda y expansión al acercarse |
| IMP-066 | Distinguir vehículos con `in_meta` | Baja | S | Hecho | Color propio y filtro “In meta only” |
| IMP-067 | Usar `z` para colorear o marcar la planta del jugador | Baja | S | Hecho | Clases por planta y Z visible en popup/tabla |
| IMP-068 | Mostrar etiquetas permanentemente a partir de cierto zoom | Baja | S | Hecho | Toggle Labels y aparición automática al acercarse |
| IMP-069 | Rastro de movimiento con las últimas N posiciones en memoria | Media | M | Hecho | Trails SVG en memoria (24 posiciones) |
| IMP-070 | Modo “seguir jugador” | Media | S | Hecho | Follow desde popup, centrado entre refrescos |
| IMP-071 | Popup de marcador con datos ya presentes, enlace al perfil y copiar SteamID | Media | S | Hecho | Popup con datos, perfil y copiar SteamID |
| IMP-072 | Buscador por nombre de jugador o SteamID | Media | S | Hecho | Buscador filtra marcadores y tabla |
| IMP-073 | Filtros rápidos (solo online, ocultar muertos, solo `in_meta`), contadores dinámicos y leyenda interactiva | Media | S | Hecho | Filtros, contadores filtrados y leyenda clicable |
| IMP-074 | Herramienta de medición de distancia entre dos puntos | Baja | M | Hecho | Medición en unidades de mundo y celdas |
| IMP-075 | Coordenadas y celda bajo el cursor | Baja | S | Hecho | Coordenadas X/Y y celda en la toolbar |
| IMP-076 | Exportar la tabla de jugadores a CSV desde el navegador | Baja | S | Hecho | Exportación CSV con los filtros activos |
| IMP-077 | Captura PNG del mapa con marcadores | Baja | L | Hecho | Captura canvas con jugadores/vehículos filtrados |
| IMP-078 | Accesibilidad: marcadores focusables con `aria-label`, navegación por teclado, `aria-live` y `prefers-reduced-motion` | Media | M | Hecho | Marcadores con foco/teclado, `aria-live`, popup accesible y reducción de movimiento global |

### 6.2. Cache de imagen y pirámide de resoluciones

| ID | Mejora | Prioridad | Esfuerzo | Estado | Notas |
|---|---|---|---|---|---|
| IMP-080 | Preview pequeño para carga inicial y miniatura (p. ej. 512–1024 px) + preview de fallback (2200 px), cacheado por versión/`mtime` + tamaño | Alta | S | Hecho | Variantes WebP de **768 / 1600 / 2200 px**; 768 inicial/minimapa, 1600 y 2200 al acercar. Sin preview de 4096 |
| IMP-081 | Selección del preview adecuado para carga inicial/miniatura (`srcset`/`sizes` o JS) | Media | S | Hecho | `srcset` inicial + cambio JS de variante según zoom |
| IMP-082 | Pirámide de tiles (`z/x/y`, 256 o 512 px) y capa de tiles en el cliente | Alta | L | Hecho | Pirámide WebP `version/z/x/y` y capa propia en el cliente que carga solo los tiles visibles; preview como fallback |
| IMP-083 | Generación de tiles persistente al arrancar, con concurrencia limitada y reutilización por versión del mapa | Media | L | Hecho | Generación en segundo plano al arrancar, un solo hilo, reutilización por versión y limpieza de versiones antiguas |
| IMP-084 | Usar WebP como formato único para previews y tiles | Alta | S | Hecho | Previews y tiles se generan y sirven en WebP |
| IMP-085 | Cabeceras inmutables por versión (`Cache-Control: immutable`) y limpieza de variantes/tiles antiguos | Alta | S | Hecho | Previews y tiles con `Cache-Control: immutable`; limpieza de variantes y versiones antiguas |
| IMP-086 | Cachear `snapshot()` 2–3 s en servidor y responder con `ETag`/`If-None-Match` | Media | S | Hecho | `ETag` + `Cache-Control: private, max-age=2` y respuesta `304` con `If-None-Match` |

### 6.3. Diseño propuesto: tiles persistentes generados al arrancar

Idea acordada: al arrancar, comprobar si el mapa cambió. Si no hay tiles o la
versión no coincide, generarlos **una sola vez** en una carpeta persistente
(`/app/data/media/map-tiles`). Si el mapa no cambió, no se hace nada.
El pico de CPU solo ocurre tras una actualización del mapa.

Flujo propuesto:

1. Calcular una **clave de versión** con `ruta + mtime_ns + tamaño` de
   `worldmap.png` y `worldmap.xml`. **Sin hash**: cualquier modificación real
   del archivo cambia `mtime` y/o tamaño, y calcular un hash de 122 MB en cada
   arranque es costoso e innecesario.
2. Buscar `map-tiles/<version>/manifest.json`. Si existe y está completo, usar
   esa versión y terminar.
3. Si no existe, generar en `map-tiles/.tmp-<version>/`, escribir el
   `manifest.json` al final y renombrar el directorio de forma atómica.
4. Actualizar un puntero `map-tiles/current.json` (o symlink `current`) y
   borrar versiones antiguas.
5. Mientras se genera, la UI sigue usando el preview actual y muestra un aviso
   de “generando mapa…”. Al terminar, el cliente cambia a tiles sin recargar.

| ID | Mejora | Prioridad | Esfuerzo | Estado | Notas |
|---|---|---|---|---|---|
| IMP-087 | Detección de cambio de mapa y clave de versión (`mtime_ns` + tamaño, sin hash) | Alta | S | Hecho | Clave con nombre/ruta, `mtime_ns`, tamaño de imagen/XML y configuración; sin hash de contenido |
| IMP-088 | Directorio persistente configurable (`MAP_TILES_DIR`, por defecto `/app/data/media/map-tiles`) y estructura `version/z/x/y.webp` | Alta | S | Hecho | `MAP_TILES_DIR` + estructura versionada WebP |
| IMP-089 | Generación atómica: directorio temporal, `manifest.json`, puntero de versión y limpieza de versiones antiguas | Alta | M | Hecho | Generación en `.tmp-*`, `manifest.json`, `current.json` atómico y limpieza de versiones antiguas |
| IMP-090 | Generar en segundo plano al arrancar sin bloquear `AppConfig.ready()`, el autostart de PZ ni el healthcheck | Alta | M | Hecho | Hilo daemon; salta en tests/migrate/collectstatic; `MAP_TILES_ENABLED` |
| IMP-091 | No competir con PZ: un solo worker, `nice`/`ionice` y espera a que PZ no esté arrancando/cargando | Alta | S | Hecho | Un hilo, `os.nice(10)` y espera si PZ está arrancando/parándose |
| IMP-092 | Exponer estado de generación (`pending`/`generating`/`ready`/`error`) y usar el preview como fallback | Media | S | Hecho | Estado en `/pz-map/tiles/` y en el snapshot; preview debajo de la capa de tiles |
| IMP-093 | Servir tiles con permisos y `Cache-Control: immutable`, con versión en la URL | Alta | S | Hecho | Vista con permiso `view_live_map`, versión en URL y cache inmutable |
| IMP-094 | Generación eficiente: `libvips`/`pyvips` o procesado nivel a nivel, WebP (calidad ~80) y límite de zoom máximo (p. ej. 4096/8192 px) | Media | M | Hecho | Pillow, procesado nivel a nivel, WebP calidad 80 y ancho máximo configurable (10240 por defecto). `libvips` queda como optimización futura opcional |
| IMP-095 | Capa de tiles en el cliente (Leaflet `CRS.Simple` o implementación propia) y migración de marcadores | Media | L | Hecho | Capa propia de tiles por nivel, solo tiles visibles, sobre el preview; marcadores y herramientas existentes se mantienen |
| IMP-096 | Comando de gestión `generate_map_tiles` para pregenerar manualmente o en build/CI | Media | S | Hecho | `manage.py generate_map_tiles [--map NOMBRE] [--force]`; genera de forma síncrona y devuelve estado por mapa |
| IMP-097 | Configuración: tamaño de tile (256/512), calidad WebP, zoom máximo y carpeta | Media | S | Hecho | `MAP_TILES_TILE_SIZE`, `MAP_TILES_MAX_WIDTH` (10240), `MAP_TILES_MAX_ZOOM` (12) y `MAP_TILES_DIR`, editables en **Ajustes de aplicación → Map**; WebP calidad 80 |
| IMP-098 | Soportar varios mapas/perfiles y limpiar los que ya no se usan | Baja | M | Hecho | Un directorio y estado por mapa (`maps/<key>/<version>`); descubre los mapas de todos los perfiles y limpia mapas/versiones no usados |

**Decisión recomendada:**

0. **Fase 0:** `IMP-099` a `IMP-104` (unificar todo en `/app/data`). Hecho:
   evita migrar rutas después de generar tiles.
1. **Fase 1:** `IMP-080` + `IMP-081` + `IMP-084` + `IMP-085` con alcance
   reducido: **un preview pequeño** para carga inicial/miniatura, el preview
   actual como fallback y cache inmutable. **No** generar la cadena completa
   de resoluciones ni un preview de 4096 px.
2. **Fase 2:** `IMP-087` a `IMP-093` (generación persistente al arrancar con
   detección por `mtime` + tamaño, generación atómica y preview como fallback).
   Es el enfoque de “solo rehacer si cambia el mapa”.
3. **Fase 3:** `IMP-094` a `IMP-098` (pirámide completa en WebP, cliente de
   tiles y soporte de varios mapas). Aquí se implementa el zoom profundo nítido.

La pirámide de tiles es la **arquitectura principal** del mapa interactivo. El
preview no compite con ella: solo cubre la primera carga, miniaturas y el
periodo en el que los tiles aún se están generando.

Puntos de atención para la fase 2:

- El arranque actual ya lanza PZ desde `AppConfig.ready()`. La generación debe
  ir **después y en un hilo aparte**, nunca de forma síncrona antes.
- El `worldmap.png` es enorme: con Pillow, procesar por niveles y liberar cada
  nivel; con `libvips` el consumo de memoria baja mucho. Limitar el nivel
  máximo evita decenas de MB de tiles y picos largos de CPU.
- Los tiles se servirán desde `/app/data/media/map-tiles`; para cientos de
  peticiones conviene una vista dedicada con cabeceras de cache o servirlos
  con Nginx/Traefik, en lugar de la ruta genérica de media.
- Si se interrumpe la generación (reinicio del contenedor), el directorio
  temporal debe descartarse y regenerarse; el `manifest.json` final es la
  señal de “versión completa”.

### 6.4. Unificación de la persistencia en `/app/data`

Implementado el 2026-12-05: se dejó de montar `/app/media` y se usa **un único
volumen persistente** (`./app-data:/app/data`) para todo lo que debe
sobrevivir a reconstrucciones:

```text
/app/data/
├── db.sqlite3          # Base de datos del manager (si se usa SQLite)
└── media/              # Única carpeta expuesta en /media/
    ├── avatars/        # Avatares de usuario (antes /app/media/avatars)
    ├── map-previews/   # Preview WebP generado del mapa
    └── map-tiles/      # Pirámide de tiles del mapa
```

Cambios aplicados:

| ID | Mejora | Prioridad | Esfuerzo | Estado | Notas |
|---|---|---|---|---|---|
| IMP-099 | Cambiar `MEDIA_ROOT` a `BASE_DIR / 'data' / 'media'` y mantener `upload_to='avatars/'` | Alta | S | Hecho | Los avatares quedan en `/app/data/media/avatars` sin cambiar el modelo |
| IMP-100 | Añadir `MAP_TILES_DIR` con valor por defecto `MEDIA_ROOT / 'map-tiles'` (`/app/data/media/map-tiles`) | Alta | S | Hecho | Configurable por entorno (`MAP_TILES_DIR`) |
| IMP-101 | Quitar el volumen `./app-media:/app/media` de `docker-compose.yaml` y actualizar README/.env.example | Alta | S | Hecho | Un solo montaje persistente |
| IMP-102 | Migración de avatares existentes de `app-media/avatars` a `app-data/media/avatars` y aviso en README | Alta | S | Hecho | Documentado en README; en esta instalación `app-media` estaba vacío |
| IMP-103 | Asegurar creación de directorios y permisos al arrancar (`media/avatars`, `media/map-tiles`) | Media | S | Hecho | `storage_setup.ensure_directories()` crea al arrancar `media`, `avatars`, `map-previews`, `map-tiles` y `map-tiles/maps` con modo 755; un fallo de permisos solo se registra |
| IMP-104 | Actualizar `.gitignore` (`/app-media/`, `/app-data/`) y documentar la estructura persistente | Baja | S | Hecho | `.gitignore` ya cubría ambas carpetas |
| IMP-105 | Exponer solo `/app/data/media` por HTTP, nunca `/app/data` | Alta | S | Hecho | `db.sqlite3` queda fuera de `MEDIA_ROOT` |
| IMP-106 | Mover la caché de previews de `/app/run` a `/app/data/media/map-previews` | Media | S | Hecho | Persiste entre reconstrucciones y queda bajo media |

Ventajas:

- Un solo volumen que backupear y mover.
- El backup de la app puede incluir BD y media de forma coherente.
- `MEDIA_ROOT` es una subcarpeta dedicada (`/app/data/media`), así que se
  puede servir entera sin exponer la base de datos.
- Previews, avatares y tiles quedan juntos bajo `media/`.

Puntos de atención:

- `MEDIA_ROOT=/app/data/media` hace que `MEDIA_URL='media/'` siga funcionando:
  avatares en `/media/avatars/...` y tiles en `/media/map-tiles/...`.
  Las URLs públicas no cambian.
- **Importante:** `db.sqlite3` queda *fuera* de `MEDIA_ROOT` (`/app/data`), por
  lo que `/media/db.sqlite3` no existe. No se publica todo `/app/data`, solo
  `/app/data/media`.
- Si alguien ya tiene avatares en `./app-media`, hay que copiarlos a
  `./app-data/media/avatars` antes de retirar el volumen o los perderá.
- Los previews y tiles son regenerables; no es crítico incluirlos en backups,
  pero al estar en `/app/data/media` se incluirán si se hace un backup completo.
- Los tiles servidos bajo `/media/map-tiles/` son accesibles sin pasar por el
  permiso `view_live_map`. Si eso importa, habrá que servirlos con una vista
  dedicada en lugar de la ruta genérica de media.

### 6.5. Decisión: preview pequeño + pirámide de tiles

Decisión tomada el 2026-12-05:

1. **Preview pequeño** para la primera carga, miniatura y fallback. Ancho
   orientativo **512–1024 px**, en WebP. Se puede conservar el preview actual
   de 2200 px como fallback, pero **no** se genera la cadena completa de
   resoluciones ni un preview de 4096 px para el mapa interactivo.
2. **Pirámide de tiles `z/x/y`** como mapa principal. Tamaño de tile a decidir
   entre **256 px o 512 px** (IMP-097).
3. El preview se muestra inmediatamente y se sustituye por los tiles visibles
   en cuanto están disponibles. Después solo se usa como fallback mientras se
   regeneran tiles o para miniaturas.
4. El cliente pide únicamente los tiles del viewport y precarga el nivel
   siguiente alrededor de la vista actual. Al hacer zoom no se descarga una
   imagen completa: se cambia de nivel y se piden los tiles nuevos.

Ejemplo con el mapa actual (`worldmap.png`, 10234×8314):

| Tamaño de tile | Rejilla a resolución nativa | Tiles totales aprox. |
|---|---:|---:|
| 256 px | 40×33 | ~1.320 |
| 512 px | 20×17 | ~340 |

Los niveles con 4×4, 8×8 o 16×16 tiles son niveles intermedios de la pirámide,
no la resolución máxima. La resolución máxima y el número de niveles se
ajustarán en IMP-097.

**Reparto de mejoras:**

- **IMP-080/081:** solo preview pequeño/fallback y su selección. No compiten
  con el mapa interactivo.
- **IMP-082/083/095:** pirámide de tiles, generación persistente y cliente.
- **IMP-085:** cache inmutable y limpieza para previews y tiles.
- **IMP-092:** preview como fallback mientras la pirámide se está generando.

## 7. Diferido / decisiones tomadas

| ID | Tema | Prioridad | Estado | Notas |
|---|---|---|---|---|
| IMP-050 | Memoria sin límite de contenedor: no mostrar porcentaje engañoso | Baja | Diferida | Decidido dejar el comportamiento actual por ahora. Opciones: buscar límite en cgroups padres o mostrar “sin límite” sin porcentaje |
| IMP-051 | Múltiples workers de Gunicorn | — | Descartada | El diseño usa un solo proceso porque gestiona un único PZ, pidfile y samplers |

---

## Historial de cambios

| Fecha | Cambio |
|---|---|
| 2026-12-05 | Creación del documento con la revisión inicial. |
| 2026-12-05 | Añadida la sección 6 (mapa): mejoras de coste cero y cache multirresolución/tiles. |
| 2026-12-05 | Añadida la sección 6.3: diseño de tiles persistentes generados al arrancar solo si cambia el mapa. |
| 2026-12-05 | Añadida la sección 6.4: unificar persistencia en `/app/data` (`avatars`, `map-tiles`) y usar WebP. Detección por `mtime`+tamaño, sin hash. |
| 2026-12-05 | Implementada la unificación en `/app/data`: media en `/app/data/media` (avatares, previews y tiles), solo esa carpeta expuesta, y preview del mapa en WebP. |
| 2026-12-05 | Implementados IMP-001 (CI) e IMP-002 (ruff + pre-commit), con los avisos iniciales corregidos. |
| 2026-12-05 | Implementado IMP-003: Dependabot para pip, Docker y GitHub Actions. Actualizadas las actions a versiones Node 24. |
| 2026-12-05 | Implementado IMP-004: `DJANGO_SECRET_KEY` y `DJANGO_ALLOWED_HOSTS` obligatorios en producción, sin fallbacks inseguros; `.env.example`, README y Dockerfile actualizados. |
| 2026-12-05 | Implementado IMP-005: flags de seguridad por entorno (cookies seguras, SSL redirect, HSTS, nosniff y `X-Frame-Options`), con defaults seguros detrás de HTTPS y `check --deploy` limpio en CI. |
| 2026-12-05 | Implementado IMP-006: `CompressedManifestStaticFilesStorage` para cache-busting de CSS/JS con nombres hasheados. |
| 2026-12-05 | Implementado IMP-008: protección propia contra fuerza bruta en login (IP+usuario e IP, ventana/bloqueo configurables, HTTP 429). IMP-007 descartada: se mantiene el healthcheck simple. |
| 2026-12-05 | Implementado IMP-010: backups automáticos programados de la BD del manager con método nativo por motor (SQLite, PostgreSQL y MariaDB/MySQL), retención básica y comando `backup_manager_db`. |
| 2026-12-05 | Corregido IMP-008: al estar bloqueado, la respuesta ya no valida credenciales ni revela mediante el mensaje si la contraseña era correcta o incorrecta. |
| 2026-12-05 | Implementado IMP-012: snapshot automático `pre_restore` antes de cada restauración, con aborto si no se puede crear y retención compartida con los backups manuales. |
| 2026-12-05 | Implementado IMP-013: auditoría de acciones con usuario, acción, destino, IP y fecha; página filtrable, permiso propio y retención finita configurable. |
| 2026-12-05 | IMP-014 descartada: retirado `django-crontab`; las tareas periódicas siguen en hilos internos con lock de proceso. |
| 2026-12-05 | Implementada IMP-015 (fase 1): eliminados los `pass` silenciosos, errores de BD/configuración con log contextual y tests de fallback. |
| 2026-12-05 | Añadida sección **Application logs** con permiso propio y fichero rotado `manager.log`; el visor reutiliza la infraestructura de `pz_logs`. |
| 2026-12-05 | Implementada IMP-016: retención de métricas del sistema/PZ y rotación de `manager.log` configurables desde Ajustes de aplicación, con defaults por entorno. |
| 2026-12-05 | Decisión de mapa (sección 6.5): preview pequeño para carga inicial/miniatura/fallback + pirámide de tiles como mapa interactivo; se descarta el preview completo de 4096 px. |
| 2026-12-05 | Implementada IMP-020: estado de carga con spinner y botón deshabilitado en formularios y acciones AJAX; prevención de dobles envíos en PZ Users. |
| 2026-12-05 | Implementadas IMP-021 e IMP-022: regiones `aria-live` para estado/métricas, `aria-busy` durante cargas y soporte global de `prefers-reduced-motion`. |
| 2026-12-05 | Implementadas IMP-023 e IMP-024: devolución de foco al cerrar diálogos y persistencia en `localStorage` de filtros de logs, rango de métricas y pestaña de contenido. |
| 2026-12-05 | Implementadas IMP-025 e IMP-026: confirmación en Stop/Restart y revisión de contraste/foco en ambos temas. |
| 2026-12-05 | Punto 4 (calidad): añadidos tests E2E Playwright opt-in (IMP-030), cobertura mínima 70% (IMP-031), mypy gradual (IMP-033) y convención de logging (IMP-034). IMP-032 (split de archivos grandes) queda diferida a una PR de refactor. |
| 2026-12-05 | IMP-032 completada: separación de `views.py` por dominios, tests por áreas y ajustes de aplicación fuera de `pz_config.py`, manteniendo imports públicos y los 380 tests. |
| 2026-12-05 | Implementada IMP-040: SSE para estado, dashboard, métricas, PZ status y logs, con polling como fallback. |
| 2026-12-05 | IMP-011 implementada: retención configurable para ZIPs manuales/subidos del manager (`PZ_BACKUP_*_KEEP`, 10 por defecto); PZ sigue gestionando sus automáticos con `BackupsCount` y la BD con `DB_BACKUP_KEEP`. Los ajustes de backups se movieron a **Ajustes de aplicación → Backups**. |
| 2026-12-05 | Implementada IMP-041: actualización de PZ con un clic desde PZ Status, con progreso en segundo plano, comprobación de servidor detenido y auditoría. Corregida además la etiqueta de “Up to date”/sin actualización en PZ Status. |
| 2026-12-05 | Implementada IMP-042: historial persistente y favoritos de comandos RCON en la consola. |
| 2026-12-05 | IMP-043 descartada: no hay caso de uso real para una API con tokens; la UI, SSE, Prometheus y los backups cubren la operación. |
| 2026-12-05 | IMP-044 diferida: no se añaden idiomas sin una petición explícita; se valorará si alguien lo solicita en GitHub. |
| 2026-12-05 | Implementada IMP-045: programación de backups automáticos de PZ desde Server settings (arranque, cambio de versión, periodo y retención). |
| 2026-12-05 | Sección 6.1 completada: persistencia/URL, minimapa, zoom, culling, clustering, filtros, búsqueda, popup, trails, follow, medición, coordenadas, CSV/PNG, atajos y accesibilidad del mapa. |
| 2026-12-05 | Fase 1 de 6.2 completada: previews WebP 768/1600/2200 con selección por zoom, cache inmutable, limpieza de variantes antiguas y ETag/304 en el snapshot del mapa. |
| 2026-12-05 | Fase 2 del mapa completada: pirámide WebP persistente por versión, generación atómica en segundo plano, estado/fallback, servicio de tiles con permisos y caché, y capa de tiles en el cliente. |
| 2026-12-05 | Corregida la orientación de los tiles (se guardaban como `z/y/x` en vez de `z/x/y`) y ampliado el zoom máximo del mapa a 12x con tiles hasta 8192 px. |
| 2026-12-05 | Añadidos ajustes de mapa en Ajustes de aplicación: tiles activos, tamaño, ancho máximo (10240) y zoom máximo configurable. |
| 2026-12-05 | Actualizado el estado del backlog: IMP-082, IMP-083, IMP-084, IMP-085 e IMP-094 reflejan la pirámide de tiles ya implementada. |
| 2026-12-05 | Implementadas IMP-096 e IMP-098: comando `generate_map_tiles`, pirámides por mapa y limpieza de mapas/versiones no usados. |
| 2026-12-05 | Implementada IMP-103: creación al arrancar de los directorios persistentes de media (avatares, previews y tiles) con permisos 755. |
