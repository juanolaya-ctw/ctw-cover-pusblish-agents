# Metricool Sync Posts

Repositorio: [juanolaya-ctw/ctw-cover-pusblish-agents](https://github.com/juanolaya-ctw/ctw-cover-pusblish-agents)

Automatización **sin costo de LLM** para la Parrilla de Contenido (Notion → Metricool → redes). Tres jobs independientes invocables por cron o manualmente.

Marcas: **Colombia Tech** (`METRICOOL_BLOG_ID=5822365`, Instagram/TikTok/YouTube) e **IG Nico** (`METRICOOL_IG_NICO_BLOG_ID=7412927`, Instagram `@nicolascruzf`). Ambas usan el mismo `METRICOOL_USER_TOKEN` y `METRICOOL_USER_ID`. Zona `America/Bogota`.

## Requisitos

- Python 3.11+
- `ffmpeg` / `ffprobe` en PATH (procesamiento de video/reels)
- Tokens: Notion integration, Metricool API (`X-Mc-Auth`), opcional Slack webhook
- **No hace falta** `DROPBOX_ACCESS_TOKEN` para programar: Archivo Final usa enlaces públicos/share de Dropbox (`dl=1`) o Google Drive (archivo o carpeta + service account)

## Instalación

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
# editar .env
python -m metricool_sync_posts.cli.validate_env
```

Guía paso a paso en Windows: Project store `docs/windows-local-setup.md`.

### Validar credenciales

```bash
python -m metricool_sync_posts.cli.validate_env
python -m metricool_sync_posts.cli.validate_env --skip-network   # solo placeholders
```

Sale con código **0** si Notion (`users/me` + data source) y Metricool (GET scheduler en ventana corta) responden bien.

Comprobar que el token de Dropbox tiene `sharing.read` y puede listar una carpeta compartida (no imprime el token ni el `rlkey`):

```bash
python -m metricool_sync_posts dropbox-check "https://www.dropbox.com/scl/fo/…"
```

### Descubrir `NOTION_DATABASE_ID`

```bash
metricool-discover --query "Parrilla"
# o
python -m metricool_sync_posts.cli.discover --query "Parrilla"
```

Copia el `id` de la base **Parrilla de Contenido - CTW** a `NOTION_DATABASE_ID`.

## Jobs

| Job | Comando | Descripción |
|-----|---------|-------------|
| **schedule** | `notion-aprobado-metricool` | Aprobado → Metricool → Notion **Programado** (semana calendario Bogotá). Máx. `SCHEDULE_MAX_PER_RUN` creaciones; omisiones y duplicados no gastan cupo. **Apagado por defecto** (`ENABLE_SCHEDULE=false`). |
| **confirm_published** | `notion-publicado-metricool` | **Programado** ±7d → **Publicado** solo si cada provider de Metricool está `PUBLISHED`, o si el post ya no está en el scheduler y la hora pasó. `ERROR` no cambia el estado (bloqueo). `PENDING` se queda. |
| **sync_dates** | `notion-sync-fechas-metricool` | Notion es la fecha fuente. Empareja por id/uuid guardado o por caption/título dentro de ±7 días (aunque la hora haya cambiado) y actualiza Metricool. |

Cada job acepta `--dry-run`.

```bash
# Ejemplos
notion-aprobado-metricool --dry-run
notion-aprobado-metricool --enable          # ignora ENABLE_SCHEDULE=false una vez
notion-aprobado-metricool --enable --only-date 2026-10-06 --exclude-channel "Newsletter"
notion-publicado-metricool --dry-run
notion-sync-fechas-metricool --dry-run
```

Equivalente con módulos:

```bash
python -m metricool_sync_posts.cli.schedule --dry-run
python -m metricool_sync_posts.cli.confirm_published
python -m metricool_sync_posts.cli.sync_dates
```

## Cron sugerido (UTC)

Ajusta a tu infraestructura; intervalos configurables en la doc de operación del Project store.

| Minuto (UTC) | Job |
|--------------|-----|
| `:00` | schedule (solo cuando `ENABLE_SCHEDULE=true`) |
| `:10` | confirm_published |
| `:30` | sync_dates |

Ejemplo crontab (cada hora):

```cron
0 * * * * cd /path/to/repo && .venv/bin/notion-aprobado-metricool >> .data/cron-schedule.log 2>&1
10 * * * * cd /path/to/repo && .venv/bin/notion-publicado-metricool >> .data/cron-published.log 2>&1
30 * * * * cd /path/to/repo && .venv/bin/notion-sync-fechas-metricool >> .data/cron-sync.log 2>&1
```

Por defecto en documentación interna se sugiere cada **6 h** si no necesitas granularidad horaria.

## Variables de entorno

Ver [.env.example](.env.example). Principales:

- `NOTION_TOKEN`, `NOTION_DATABASE_ID`
- `METRICOOL_USER_TOKEN`, `METRICOOL_USER_ID`, `METRICOOL_BLOG_ID`
- `METRICOOL_IG_NICO_BLOG_ID` (default `7412927`; vacío desactiva IG Nico), `IG_NICO_START_DATE` (default `2026-12-22`)
- `ENABLE_SCHEDULE=false` (usa `--enable` para un run; o `true` en cron)
- `SCHEDULE_EXCLUDE_CHANNELS=Newsletter`. Al empezar, cada job abre un cliente Metricool por marca y lee `GET /admin/simpleProfiles` de ese blog. Colombia Tech (`5822365`) publica Instagram, TikTok y YouTube. IG Nico (`7412927`) publica solo Instagram. Si esa lectura falla, Colombia Tech usa Instagram, TikTok y YouTube; IG Nico usa Instagram. `Canal Ig` es el feed de Instagram (`colombiatechoficial`), mapeado por el nombre completo. LinkedIn se ignora aunque `linkedinCompany` esté conectado. `fbBusinessId` es el id de negocio de Instagram, no una página de Facebook. Luma, WhatsApp, Comunidades, Terceros, Mailing, Content hub- web, GovTech web, Newsletter y cualquier LinkedIn se quitan de la fila y se registran; no bloquean el resto. Si no queda ninguna red conectada, la fila se omite con `no_connected_network`. Una fila `IG Nico` va al blog `7412927`. Si la misma fila mezcla `IG Nico` con un canal de Colombia Tech, se omite con `mixed_brand_channels` y no se publica en ninguna marca. Solo se automatizan piezas IG Nico cuya `Publicación` es el `2026-12-22` o posterior; las anteriores se omiten sin aviso de fecha vencida. `Youtube Shorts` sale como YouTube short. No usar los blogs `7255578` ni `7272512`.
- `SCHEDULE_MAX_PER_RUN` cuenta posts creados. Una fila pasada, duplicada, sin media, de tipo Miniatura, o de un canal excluido no consume cupo.
- Fechas de publicación ya pasadas no se mueven a «ahora + 5 min»: se omiten y, si hay Slack, se avisan. Una fecha de Notion sin hora (solo `YYYY-MM-DD`) no se programa a medianoche: se omite con `missing_time`.
- Un 4xx/5xx de `create_scheduled_post` o `update` registra el cuerpo de Metricool (recortado a 2 KB) y la forma del request sin secretos (redes, tipo de `instagramData`/`tiktokData`/`youtubeData`, cantidad y extensiones de media, `publicationDate`). Ese mensaje entra en el aviso de Slack. `httpx` y `httpcore` quedan en WARNING para no imprimir la URL del webhook.
- Si Metricool ya tiene la pieza, no se crea otra. El match es caption/título muy parecidos (Jaccard o ratio ≥ 0.6 tras quitar stopwords, hashtags, emojis y URLs; o un prefijo/substring largo) dentro de ±2 días, y casi el mismo texto si las fechas están a más de 2 días. La misma red y la misma hora (±15 min) cuenta como la misma pieza solo si el caption/Titulo normalizado se parece al menos 0.5 (`CONFIDENT_TEXT_SIMILARITY`). Tokens sueltos en común o el mismo archivo de media ya no bastan: ese post queda como ocupante (`slot_conflict`), Notion no cambia y se avisa. Cada decisión deja en el log `text_score` y `threshold`. Un CTA repetido (comenta, enviamos, información) no identifica la pieza. El parecido de caracteres entre captions largos no basta. Si ese horario ya lo ocupa otra pieza de la misma red y el mismo grupo de formato, esa red no se crea y se avisa con `slot_conflict`. Si la pieza va a varias redes y solo una choca, las otras sí se programan. Un feed de Instagram a la misma hora no bloquea TikTok. Historias de Instagram solo chocan con Historias; el feed (POST/carrusel, REEL y TRIAL_REEL) solo con feed; TikTok solo con TikTok; YouTube solo con YouTube. Otra red u otro formato a la misma hora no es conflicto. La ventana de un conflicto real sigue siendo ±15 min, también frente a posts ya creados en Metricool (su red y `instagramData.type`) y frente a otras filas de la misma corrida. Un ocupante del mismo grupo con texto vacío o muy corto (una Historia de Instagram no lleva caption) también es `slot_conflict`, igual que una fila Historia en un horario ocupado por otra Historia, salvo que el media de ambos lados sea un URL directo claramente distinto. Una carpeta de Drive frente a un jpeg de Metricool no cuenta como distinto: no se crea un segundo post en un horario cuyo texto está vacío. Cada fila candidata deja una línea `Slot Notion … reason=none occupants=0` cuando no hay nadie del mismo grupo de formato en esos ±15 min, con la hora de Notion y el post más cercano (`nearest`, `nearest_thin`, `delta_min`). Un story al día siguiente no es el mismo horario. Un post ya ligado a otra fila de Notion no se reutiliza. Palabras sueltas en común no alcanzan. Varios candidatos: se omite y se reporta, sin crear. Notion pasa a **Programado** si sigue pendiente, o a **Publicado** si ya se publicó. Un provider en `ERROR` no cambia Notion. Un caption con placeholder (`[X]`, `{...}`, `TODO`, `TBD`, `XXX`, `lorem ipsum`) no se programa.
- Tipos en español: `Piezas estática` / `estático` / `estatica` y `Carrusel` salen como `instagramData.type` `POST`. Un carrusel es varias URLs de media; Metricool no acepta el valor `CAROUSEL` (válidos: `POST`, `REEL`, `TRIAL_REEL`, `STORY`). Si el tipo incluye `Historias` (aunque también diga pieza estática), Instagram sale como `STORY`. `Miniaturas` no se programa como post. Sin Archivo Final no se programa.
- YouTube no acepta imágenes. Si el media son solo imágenes, YouTube se quita de ese post y se registra; Instagram y TikTok (foto, `photoCoverIndex` 0) siguen. La fila se omite con `no_video_for_network` solo cuando no queda ninguna red. Todo post de TikTok, video o imagen, manda `autoPublish: true` y `tiktokData` con `privacyOption: PUBLIC_TO_EVERYONE` (`disableComment`, `disableDuet` y `disableStitch` en false). Sin eso Metricool deja TikTok en aviso manual: el estado dice Published y no hay id ni enlace de TikTok. `confirm_published` no pasa esa pieza a Publicado y avisa en Slack.
- `--dry-run` no escribe: no crea ni actualiza Metricool, no cambia Notion, no sube media pública y no llama a Slack.
- `GET /v2/scheduler/posts` usa `start` y `end` (swagger `getCalendarReport`). `from`/`to` se ignoran y la API devuelve solo el día de hoy.
- `GOOGLE_DRIVE_SERVICE_ACCOUNT_FILE` para carpetas Drive **y** descarga autenticada de archivos (API `alt=media`; no usar `uc?export=download` HTML). Compartir carpetas/archivos con el email de la SA.
- Media en Metricool: cada imagen, video y portada se sube con `PUT/PATCH /v2/media/s3/upload-transactions` (`resourceType: planner`) y el post guarda `convertedFileUrl` (`https://static.metricool.com/...`). Un URL externo no se renderiza en la UI. No se usan litterbox, uguu, transfer.sh, S3 propio ni enlaces de Drive/Dropbox en el cuerpo del post. Un enlace de carpeta Dropbox (`/scl/fo/` o `/sh/` con `dl=1`) es un ZIP: se lista con `shared_link` y un archivo de otra cuenta se baja con `sharing/get_shared_link_file` (ruta relativa a esa carpeta; un espacio de no separación o comillas curvas no cambian el match). Un archivo nuestro, con `path_lower`, se sigue bajando por id. Un archivo suelto (`/scl/fi/`, `/s/`) se descarga por el enlace público. Sin `sharing.read` el aviso de Slack lo dice (`python -m metricool_sync_posts dropbox-check <enlace>`). Carrusel: imágenes (máx. 10). Reel: el video más grande. El tipo sale de magic bytes y del mimeType de Drive: nunca `.bin`. YouTube existente sigue siendo el URL del video, sin subir bytes. Si la subida falla, la fila se omite con `media_host_failed` y Slack. Un video de Instagram se re-codifica (≈14 Mbps, se conservan resolución, fps y duración) solo si el bitrate pasa de 25 Mbps, el archivo de 300 MB, o el ancho de 1920 px. TikTok o YouTube solos conservan el original. `confirm_published` revisa los posts PENDING de las próximas 24 h y avisa `media_expired` si algún media no responde 200. Un `update` de Metricool cambia el id y conserva el uuid: el match y el claim usan el uuid.
- ffmpeg: sistema `ffmpeg`/`FFMPEG_BIN`, o `pip install "metricool-sync-posts[ffmpeg]"` (imageio-ffmpeg), o Windows `winget install --id Gyan.FFmpeg -e`. Sin ffmpeg, `.mov` se intenta sin remux (log de aviso).
- Al arrancar, el schedule loguea `metricool_sync_posts build: <sha|version>` — si no aparece, el zip no se aplicó.
- El título público de YouTube (`youtubeData.title`, shorts y videos largos) es `Titulo` (`NOTION_PROP_COVER_TEXT`), recortado a 100 caracteres. No usa `Titulo de la publicación` ni el caption. Si la fila incluye YouTube y `Titulo` está vacío, no se programa (`missing_hook`).
- Portadas de **Instagram REEL y TRIAL_REEL** (también si el Canal trae más redes): el texto es la propiedad rich text `Titulo` (`NOTION_PROP_COVER_TEXT`), no `Titulo de la publicación`. Si `Titulo` está vacío la fila no se programa (`missing_hook`). `CTW_COVER_AGENT_PATH` llama a `prepare_cover_before_metricool`; si no queda lista (`missing_frame`, `unreadable_folder`, `unsupported_link`, `render_failed`, `error`) tampoco se programa. `REQUIRE_COVER_FOR_SCHEDULE=true` por defecto; `false` permite el reel sin portada. El agente deja `cover-final.png`; se convierte a JPEG y se sube a Metricool. El post lo recibe en `videoThumbnailUrl` (no hay campo de portada en `instagramData`). Si esa subida falla, la fila se omite con `media_host_failed`; no se guarda un URL de Dropbox o Drive. `--dry-run` no sube: si el agente acepta un modo sin escritura se llama así; si no, se registra `would prepare cover (titulo=...)`. Cada reel deja una línea INFO con status, source (`dropbox` / `drive` / `existing`) y reason.
- `SLACK_WEBHOOK_URL` (opcional). El schedule manda **un solo resumen por corrida**, en español, con link a Notion y el campo exacto que falta; solo incluye avisos nuevos o cuyo texto cambió. El mismo aviso se repite como recordatorio cada `SLACK_DEDUPE_HOURS` (24 h por defecto) en `.data/slack-dedupe.json`. Cada envío exitoso deja `Slack sent ok` en el log.
- Ventana del schedule: móvil, de hoy − `SCHEDULE_LOOKBACK_DAYS` (7) a hoy + `SCHEDULE_LOOKAHEAD_DAYS` (10). Ya no es la semana lunes–domingo.
- Fecha vencida: una pieza en Aprobado cuya hora ya pasó recibe un aviso con el motivo por el que no salió antes y cómo arreglarlo (poner una fecha y hora futura en «Publicación»; la siguiente corrida la programa).
- Se avisa por todo motivo de salto, incluido Caption vacío (`missing_caption`) e intento previo bloqueado (`prior_attempt`). Las Historias de Instagram se programan sin Caption y sin Titulo.
- `NOTION_PROP_METRICOOL_ID` (por defecto `Metricool ID`, propiedad de texto): tras crear o reconciliar, se guardan ahí los ids de Metricool (separados por coma si hubo split IG/YouTube). Si la propiedad no existe, se registra un warning y la corrida sigue. `NOTION_PROP_METRICOOL_UUID` opcional para el uuid (estable tras un update).
- `confirm_published` ya no marca Publicado una pieza Programado sin post en Metricool: avisa `missing_in_metricool` y la deja como está.

Go-live hoy (pasos Juan Windows): Project store `docs/go-live-today.md`.

## Estructura

```
src/metricool_sync_posts/
  config.py
  notion/          # consultas y propiedades Notion
  metricool/       # cliente REST y matching
  media/           # Dropbox/Drive, ffmpeg, subida a Metricool
  jobs/            # schedule, confirm_published, sync_dates
  slack/           # notificaciones + dedupe
  cli/             # entrypoints
tests/
docs/              # en Project store (Cursor Context)
```

## API Metricool

Resumen en `docs/metricool-api.md` (Project store). Swagger oficial: https://app.metricool.com/resources/apidocs/index.html

## Pruebas

```bash
pytest -q
ruff check src tests
```

CI en GitHub Actions (opcional): requiere un PAT con scope `workflow`. Plantilla: `docs/ci-lint-workflow.yml` → copiar a `.github/workflows/lint.yml`.

## Pendiente de piloto con credenciales reales

- Validar nombres exactos de propiedades Notion (Estado vs select)
- Capturar cuerpo JSON real por tipo de post (reel, carrusel, TRIAL_REEL) vía inspector del planner
- Probar normalize media con URLs Dropbox `.mov` y upload público
- `GET /v2/scheduler/posts` filtra con `start`/`end` (confirmado en swagger y en un probe de 2026-10-09: `from`/`to` devolvió 11 posts del día; `start`/`end` devolvió el rango)
