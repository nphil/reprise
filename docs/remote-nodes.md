# Helper machines

A helper machine is another computer that does work for Reprise. Reprise keeps the queue, the schedules and your server
sign-ins. You do not need one when Reprise runs on the machine that has the graphics card and Plex. (The code and logs
call a helper machine a *node*.)

| Kind | What it does | Where it runs |
|---|---|---|
| **Worker** | Lends a GPU or CPU for preview pictures, loudness and the inherited intro and credits jobs. | Any machine that can read your media. |
| **Plex database** | Opens Plex's database for loudness, chapter pictures and the inherited intro and credits jobs. | The machine Plex runs on. |

Reprise's own **Send to Plex** does not go through a helper machine: it needs Plex's folder shared into Reprise
([Turn on sending to Plex](../README.md#turn-on-sending-to-plex)).

## Add a worker

A worker is the Reprise image started with `MODE=node`. Use **the same image as your app**: a worker built from another
commit says it needs an update and gets no work.

1. On the other machine, start it. Mount your media read-only:

   ```bash
   docker run -d --name reprise-node -p 9494:9494 \
     -e MODE=node -e NODE_NAME=gpu-box -e PUID=1000 -e PGID=1000 \
     --device /dev/dri:/dev/dri \
     -v /path/to/media:/media:ro -v /path/to/node/config:/config \
     ghcr.io/nphil/reprise@sha256:<the digest your app runs>
   ```

   `--device /dev/dri:/dev/dri` is for Intel and AMD; leave it out on a machine without it. For NVIDIA use
   `--gpus all -e NVIDIA_DRIVER_CAPABILITIES=all` instead.
2. Read its key with `docker logs reprise-node`. It is printed on first start and kept in `/config/node.json`, so keep
   `/config` mounted.
3. In Reprise, open Settings, **Helper machines**, **Add a machine**. Give the **Address**
   (`http://<that machine>:9494`) and the **Key**, then **Connect**.

Reprise fills in the folders both sides know and gives the machine one file at a time. Open the machine to change
**Files at once**, switch it off, or set **Folders** under **More** when it sees your media at another path.

## Add a Plex database helper

Run it beside Plex, with Plex's config folder mounted, then add it the same way. To have intro and credits jobs write
through it, open it and switch on **Writes the skips to Plex**.

- Plex in Docker, or on Linux, Unraid or a NAS: see [nodes/plex-db](../nodes/plex-db/README.md).
- Plex installed on Windows: see [nodes/windows](../nodes/windows/README.md).

These do not have to match Reprise's build, only be new enough (version 1.2.0 for loudness). Reprise says when one
needs an update. The published images and programs are the original project's.

## Update a helper

Update Reprise, then give each worker the same image: pull it, remove the container and run the same command again.
`/config` stays, so the helper keeps its key. Update a Plex database helper when Reprise asks for it
([nodes/plex-db](../nodes/plex-db/README.md), [nodes/windows](../nodes/windows/README.md)).

## Settings of a helper

| Variable | What it does |
|---|---|
| `MODE=node` | Starts the helper instead of the app. |
| `NODE_NAME` | The name Reprise shows. Default: the hostname. |
| `NODE_PORT` | The port it listens on inside the container (`9494`). Change `-p` to match. |
| `NODE_HOST` | The address it listens on. Default: all. |
| `NODE_KEY` | Your own key: 16 to 200 printable characters, no spaces. `openssl rand -hex 24` makes one. |
| `NODE_ROLES` | What it offers: worker, Plex database or both. Set by the image. |
| `NODE_TEMP_DIR` | Its scratch folder. |
| `PLEX_CONFIG_DIR` | Plex database helper only: Plex's "Plex Media Server" folder. |
| `FILE__<name>` | Reads a setting from a file, such as a Docker secret. Not for `MODE`, `PUID`, `PGID` or `TZ`. |

## Remove one

Open it, then **More**, **Remove this machine**. If Reprise writes to Plex through it, switch
**Writes the skips to Plex** off first. Then stop its container.
