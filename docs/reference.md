# Reference

What a script or a container setup needs beyond the [README](../README.md). The playback and review API is in
[reprise-api.md](reprise-api.md), helper machines in [remote-nodes.md](remote-nodes.md).

## Environment variables

The settings most installs need are in [Every setting explained](../README.md#every-setting-explained). These are the
others. Change everything else in the web interface.

| Variable | Default | What it does |
|---|---|---|
| `CONFIG_DIR` | `/config` | Folder for settings, the account, results, logs and backups. |
| `WEB_PORT` | `8080` | Port the app listens on inside the container. |
| `TZ` | `UTC` | Time zone for schedules and quiet hours, for example `America/New_York`. |
| `AUTH_METHOD` | `internal` | `external` turns the built-in sign-in off. Use it only behind a proxy or VPN that signs people in. |
| `HTTPS` | `false` | `true` marks the session cookie secure. Set it when you serve over HTTPS. |
| `CORS_ORIGINS` | `*` | Web addresses allowed to call the app from a browser, comma-separated. Unset, any address is allowed. |
| `FLASK_SECRET_KEY` | generated | Key that signs sessions. Unset, one is made and kept in `CONFIG_DIR`. |
| `LOG_LEVEL` | `INFO` | Log level of a [helper machine](remote-nodes.md). The app's own level is in Settings, Expert, Log. |
| `LOG_FORMAT` | `pretty` | `json` writes one JSON object per line. |
| `PLEX_DATA_ROOT`, `MEDIA_ROOT` | `/` | Limit which folders the interface and API accept for Plex's folder and for media. |
| `RATELIMIT_STORAGE_URL` | `memory://` | Where request limit counters are kept. |
| `CONFIG_BACKUP_KEEP`, `CONFIG_BACKUP_MAX_AGE_DAYS` | `10`, `0` | Settings-file copies kept per file, and their maximum age in days (`0` is no limit). Used until you set them in the app. |
| `REPRISE_ANALYSIS_WORKERS` | `3` | How many other episodes one analysis searches at once (1 to 8). |
| `REPRISE_GPU_REDUCE` | `1` | `0` shrinks decoded frames on the CPU instead of the GPU. |
| `REPRISE_SPREAD_DECODERS` | unset | `1` spreads decoding over several GPUs. |
| `REPRISE_PUBLIC_URL` | `https://reprise.nateshome.net` | Address used for links in phone alerts. Set it to your own. |

`WEB_AUTH_TOKEN` signs nobody in. If it is still set, its value is copied once into the webhook secret.

## Inside the container

| Path | What it holds |
|---|---|
| `/config` | Everything Reprise keeps. Back this up. |
| `/config/settings.json` | The settings the interface writes. |
| `/config/ntfy-token` | The phone alert token, a file you create. |
| `/config/plex-db-backups/` | Copies of Plex's database made before sending. |
| `/config/logs/` | The app log. |
| `/media`, `/plex` | Your videos, and Plex's folder when you share it (see the README). |

`GET /api/health` needs no sign-in and answers `{"status": "healthy"}`; the container's health check uses it.

### Settings only in the file

These have no control in the interface. Stop the container, edit `settings.json`, and start it again.

| Key | Default | What it does |
|---|---|---|
| `webhook_enabled` | `true` | `false` ignores new-file notices from Sonarr, Radarr, Plex and scripts. |
| `webhook_delay` | `60` | Seconds to wait after a notice before working on the file. |
| `webhook_retry_count` | `5` | Retries when a server does not list the new file yet. |
| `auto_requeue_on_restart` | `true` | Put unfinished jobs back in the queue after a restart. |
| `reprise_auto_resume` | `true` | Carry unfinished analyses on after a restart. |
| `reprise_resume_delay_seconds` | `120` | How long to wait before that, so storage and Plex settle. |

The `webhook_*` keys and `auto_requeue_on_restart` can also be changed with `POST /api/settings`.

## Signing in from a script

Send the webhook secret (Settings, Servers and sources, Sources, **Show the addresses**: **Password**) as
`X-Auth-Token: <secret>` or `Authorization: Bearer <secret>`. A signed-in browser session works too, but then every
`POST`, `PUT`, `PATCH` and `DELETE` needs the page's CSRF token in `X-CSRFToken`.

## Webhooks

Addresses are `http://<server>:8080/api/webhooks/...`. The secret goes in one of the two headers above, as the password
of basic authentication (the user name is ignored), or as `?token=<secret>`. Add `?delay=<seconds>` (1 to 3600) to
change the wait for one notice.

| Address (`POST`) | Sender |
|---|---|
| `/sonarr`, `/radarr`, `/sportarr` | The webhook in Sonarr, Radarr or Sportarr. |
| `/plex` | Plex's own webhook (Plex Pass). Plex cannot send headers, so use `?token=`. |
| `/custom` | Tautulli, Tdarr or a script: `{"file_path": "/media/..."}` or `{"file_paths": [...]}`, optional `title`. `{"eventType": "Test"}` checks the connection. |
| `/incoming` | Any of the above and Emby or Jellyfin: the body says which. |
| `/server/<server_id>` | As `/incoming`, for one connected server only. |

## Other routes

| Route | What it does |
|---|---|
| `GET /api/jobs`, `GET /api/jobs/<id>` | Queue and history. |
| `POST /api/jobs/manual` | `{"file_paths": [...], "force_regenerate": false}`: preview pictures for these files. |
| `POST /api/loudness/jobs`, `POST /api/markers/jobs` | Start a loudness, or intro and credits, job. |
| `GET /api/processing/state`, `POST /api/processing/pause`, `POST /api/processing/resume` | Look at, pause and resume all work. |
| `POST /api/schedules/<id>/run` | Run a scheduled scan now. |
