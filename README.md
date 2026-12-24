# Reprise

Reprise is a review-first, self-hosted media analysis application built on Media Preview Generator and Recurring Content Detector research. It finds repeated material and lets you protect unique scenes before approving skips. Detection is a suggestion, not an understanding of the story: tiny visual edits and quiet or brief changes can be missed. Plex writes are off by default.

## Review your library

Start in the library-first interface: connect a Plex server, refresh a library, choose an episode and its exact media version, and explicitly request analysis. Refresh indexes the library; it does not implicitly start analysis. Analysis, video comparison previews and refresh run as queued jobs with pause, resume and cancel controls. CPU-only operation is supported and no language model is required; a GPU passed to the container decodes the analysed video when it checks out ([Optional GPU decoding](#optional-gpu-decoding)).

Detection proposes ranges; it does not approve them. Inspect the evidence and original video, adjust keep and skip ranges, and approve or lock decisions yourself. A keep range vetoes overlapping skips; eligible skips remain separate rather than being joined across protected material. Native signal matching tolerates encoding differences and does not guarantee that every unique scene is found. Uncertain or changed evidence is not approval.

**Checking a skip:** Open **Review season** and pick a suggestion. Two pictures show where the skip starts and where playback resumes (or where the episode ends). Tap either picture to hear and see both sides of that moment. **Move start** and **Move end** let you nudge by half a second or two seconds, or jump to the next scene cut. **Adjust timings** opens the full episode timeline for a bigger move. **Approve skip** or **Keep Plex unchanged** advances to the next suggestion; either choice has Undo. Nothing is sent to Plex by reviewing. A start and end you set yourself work even before the episode has been analyzed.

New analyses prepare the two pictures, nearby tiles and short videos in the background. This waits through quiet hours or a Plex playback pause. Older suggestions prepare when you open them, and the one after is made ready while you look. After two skips of one kind are approved unchanged in a season, the rest that have the same source and length can be approved together, with **Undo**. Only small windows are converted, not the whole episode; video uses up to 512 MiB on disk, with a separate picture cache trimmed to 128 MiB or 4,000 images.

**Correcting a skip that’s already in Plex:** Open the episode in **Library** and use **Set a skip exactly**, even if the episode isn’t in Review. Preview the new start and end before saving. The episode does not have to be analyzed first. Automatic sends and their **Undo** are under **Recent activity**.

The [playback API](docs/reprise-api.md) serves saved results using the exact Plex playback identity, including the selected audio stream. Missing, stale, ambiguous or unapproved results yield no eligible skips. Named client credentials are scoped, and only their hashes are stored. The direct integration API is available for a future Marquee client, but this repository does not provide that client or deploy anything to a TV. Exact range ends and the explicit terminal flag must be respected.

The **Plex report** (the Library's "Plex report" button, or `GET /api/reprise/report`) lines Plex's current skip markers up against what Reprise found for a show or season and flags where they differ, for example Plex skipping 52 seconds of story before the credits. It only reads: nothing is written to Plex.

**Automatic mode** lets Reprise handle intro and credits by itself: it analyses new files, works through the rest of your library quietly, sends only the sure matches to Plex, and alerts your phone when something needs attention. It is on by default, but nothing reaches Plex until you also turn on sending. See [Automatic mode](#automatic-mode).

## Detection evidence and limits

Synthetic checks exercise detection and preservation using reproducible generated media. Results are proposals, and ranking scores are not calibrated probabilities.

The detector compares native decoded video and every selected audio channel at fixed offsets, with explicit uncovered gaps and inward range bounds. The picture and the sound of two files get their own offset: the picture proposes one, the sound is looked for within a second of it (files of the same show rarely share exact sound/picture sync: on one season's Blu-ray rips the sound sat up to about 400 ms from where the pictures put it), and each is then checked strictly at its own. Every main audio channel must match sample-exactly; a difference only in the subwoofer (LFE) channel never vetoes, because that channel carries no speech and is optional in playback, and the evidence lists the channels that were compared. Unknown evidence, keep vetoes and owner approval remain in force. Unmarked color fields are accepted as-is only under matching native declarations: Reprise does not invent a BT.709 profile, convert color, or claim rendered or semantic equivalence. Tiny visual edits can be missed because the comparison tolerates normal encoding noise; quiet or brief story changes can also be missed. Review every proposed skip and add protected ranges for scenes you want to retain. Subtitles and player overlays are not covered; unsupported formats or stream mappings remain inert. Synthetic checks are not a general narrative-safety guarantee.

The one exception to protecting unconfirmed content is Plex's own intro or credits marker for the exact file. When comparing episodes cannot confirm at least half of it, Reprise lists it as a clearly labelled Plex suggestion instead of a protective keep (a smaller confirmed fragment inside it is dropped and noted, not proposed on its own). It skips nothing until you approve that exact range yourself, in a separate and deliberate step for each range, and keep ranges still veto it. Reprise compares each episode with the three nearest others of its season that it can compare exactly: an episode in another picture or audio format is passed over for the next nearest, and the result says how many were left out. A marker (or an online time) those three leave less than half confirmed is also compared with up to six more episodes further away, three at a time, because an intro that only some episodes share is often not among the nearest. Because two encodes of one episode rarely match frame for frame, a real intro is often confirmed in fragments; inside a Plex marker, Reprise therefore fills a gap of at most 3 seconds between two pieces it confirmed (and counts it towards the half), unless one of your keep ranges overlaps it. Gaps over 3 seconds, and anything outside the marker, stay protected, so a very short joke inside the intro can be skipped with the rest. A filled gap is shown with its own reason, listed in the result ("Filled 4 short gaps (longest 2.1 s) inside Plex's intro."), and is an ordinary proposal you approve.

Reprise can also ask public intro and credits databases (IntroDB, SkipDB, and TheIntroDB if you gave it a key) where an episode's intro and credits are. It sends only the show's id, season, episode and the file's length. Those times are used in two ways: as hints for where to search in the other episodes (they only add places to look; the strict sound and picture confirmation decides exactly as before), and, when comparing cannot confirm them, as suggestions labelled with the database's name ("IntroDB suggestion", or "Plex + IntroDB suggestion" when Plex says the same). Like a Plex suggestion, one skips nothing until you approve that exact range yourself. The switch "Look up intro times online (IntroDB, SkipDB)" on the Library page turns this off; with it off, or when no database knows the episode, results and speed are the same as before.

An optional local AI check (off by default; the switch "Let a local AI model check unconfirmed intros and credits" on the Library page, with the address and model name below it, default `http://192.168.1.69:9292/v1` and `qwen3-vl-4b`) can look where comparing episodes left an intro or credits unconfirmed. The edges come from the pictures, not from the model: it compares the episode's pictures with the nearest episodes of the same season and takes the stretch where the same pictures play, to the frame. The vision model only classifies what is left (whether what follows the credits is a next-episode preview or story; with no neighbour to compare it labels frames). Every "Local model suggestion" says how sure it is: **High** (at least two other episodes agree on both ends to within a second, both ends are hard cuts, the model answered cleanly and no chapter mark disagrees), **Medium** (a soft fade, one neighbour or neighbours that disagree, or a model that was unsure) or **Low** (labels only), with the reasons in plain words. It only uses a model that is already loaded (it never makes the server load one), skips quietly when the server is busy or down, never changes what Reprise found, and its suggestions are never sent until you approve them. With a show and season chosen, **Approve all high-confidence suggestions for this season** saves every High suggestion of that season as an ordinary owner skip after one confirmation (Medium and Low stay suggestions; nothing is sent to Plex). Reprise also suggests the file's own chapter marks ("Chapter marks suggestion": Opening, Ending or Credits chapters) the same way, with no setting needed. `python tools/reprise_vision_eval.py` measures the check against the exact skips you set (read only; see [DESIGN](DESIGN.md) for the measured accuracy and what still needs a human look).

Automatic work also **pauses while someone is watching Plex** (Settings > Sharing > **Pause while someone is watching Plex**, on by default). It reads Plex's list of streams every minute; while a video is playing (**any playback**, or **only transcodes**), Reprise starts nothing new, holds the work in progress where it is and waits before sending anything to Plex, then carries on by itself **2 minutes** after the last stream stops (you can choose right away to 30 minutes). The page says so plainly ("Paused while Plex is playing. Resumes about 2 minutes after it stops."). It uses the same pause as quiet hours and **Pause all**, so a pause you made yourself is never undone by it, and if Plex can't be reached for 3 minutes it counts as not playing rather than pausing forever. Automatic work has one more option and one more channel, both under Settings > Sharing. **Send high-confidence endings to Plex automatically** (off by default) lets Reprise send the local AI check's High-confidence end credits to Plex by itself: episodes only, never over anything you set yourself, every change undoable, and each one is listed on **To approve** with Undo. **Phone alerts** send one message per season with an **Approve & send N** button and a batched "Reprise sent ... automatically" message with **Undo** (at most 3 an hour, quiet hours 22:00-08:00); set `REPRISE_PUBLIC_URL` if Reprise is not at reprise.nateshome.net.

## Install and set up

You need three things: a machine that runs Docker (Unraid has it built in), a Plex Media Server your network can reach, and the folder that holds your TV shows. Reprise starts in **review only** mode: it reads your files and asks Plex about your library, and sending results to Plex is switched off.

The route is short:

1. Install Reprise, with the [Unraid template](#install-with-the-unraid-template) or with [Docker Compose](#install-with-docker-compose).
2. Check [every setting](#every-setting-explained) and [share your media folders](#share-your-media-folders-with-reprise).
3. Open Reprise and follow the [Setup guide](#first-start-and-the-setup-guide).

Four words you will meet:

- A **container** is Docker's sealed box for one program. Reprise runs in one, and it only sees the folders you share into it.
- A **host path** is the path of a folder on your server itself, outside any container.
- To **mount** a folder means to share it into the container, at a path you choose. That sharing is also called a mount.
- **Read-only** means Reprise can read the files in a folder but cannot change, move or delete them. That is the right setting for your media.

An unsigned image is published on GitHub Container Registry. The examples pin the accepted image built from commit `85444b437f19abccd53270b2a3dc14618ce10e2b`; they do not update automatically. There is no versioned release or `latest` tag.

In plain words: Docker downloads Reprise as a ready-made package called an image. This one is not digitally signed. The examples name one exact build by its digest, which is a long fingerprint, so what you install is what was tested. Nothing updates behind your back: to update, you choose a newer digest yourself. [Image delivery and acceptance](#image-delivery-and-acceptance) says which build is current.

Do not expose the interface publicly without appropriate authentication and transport security. In plain words: keep Reprise on your home network. To reach it from outside, put a reverse proxy in front of it. A reverse proxy is a small program that adds a login and HTTPS, which is an encrypted connection. Configure an internal reverse proxy separately; Reprise does not set one up for you.

FFmpeg is the open-source video tool Reprise uses to read your files. Images built from this source use FFmpeg 8.1.2 (GPL, no non-free components) with the matching ffprobe on PATH, NVDEC and VA-API hardware decoding compiled in, and a separate patched CPU-only loudness binary; an image published before GPU decoding was added reports no hardware accelerators in `ffmpeg -hwaccels`. Dolby Vision Profile 5 colour accuracy is not established.

### Install with the Unraid template

Unraid uses templates. A template is a ready-made form that fills in the Docker settings for you. Reprise's template is the file `unraid-templates/reprise.xml` in this repository. It pins the same accepted image digest as Compose.

1. Open a terminal on your Unraid server (the `>_` button at the top right of the Unraid page).
2. Copy the template to the folder where Unraid keeps templates you add yourself:

   ```sh
   mkdir -p /boot/config/plugins/dockerMan/templates-user
   wget -O /boot/config/plugins/dockerMan/templates-user/my-Reprise.xml \
     https://raw.githubusercontent.com/nphil/reprise/main/unraid-templates/reprise.xml
   ```

   No `wget`? Open [the raw file](https://raw.githubusercontent.com/nphil/reprise/main/unraid-templates/reprise.xml) in your browser, copy all of its text, and save it as `my-Reprise.xml` in that same folder.
3. Open the **Docker** tab and click **Add Container**.
4. In the **Template** box at the top, choose **Reprise**. Unraid names each entry after its file, without the leading `my-`, and lists the ones you added yourself under **User templates**.
5. Fill in the fields. Only two need you:
   - **App data**: where Reprise keeps its settings and results. The default, `/mnt/user/appdata/reprise`, is fine.
   - **Media**: the folder that holds your videos. Share the parent folder that holds all your libraries, so one mount covers them. It is shared read-only.

   Leave the rest as it is. **Show more settings** reveals the optional ones; [Every setting explained](#every-setting-explained) says what each does.
6. Click **Apply**. Unraid downloads the pinned Reprise image from GitHub Container Registry, creates the container from your settings and starts it. The first download can take a few minutes. Click **Done** when it finishes.
7. On the Docker tab, click the Reprise icon and choose **WebUI**, or open `http://<your Unraid IP>:8080`. Next: [First start and the Setup guide](#first-start-and-the-setup-guide).

### Install with Docker Compose

Docker Compose starts a container from a short text file. Reprise's example file is `docker-compose.example.yml` in this repository.

1. Make a folder for Reprise and download the example file into it:

   ```sh
   mkdir -p ~/reprise && cd ~/reprise
   curl -L -o docker-compose.yml https://raw.githubusercontent.com/nphil/reprise/main/docker-compose.example.yml
   ```
2. Open `docker-compose.yml` in a text editor and replace the two host paths:
   - `/path/to/reprise/config` becomes the folder where Reprise keeps its settings and results.
   - `/path/to/media` becomes the folder that holds your videos.
3. Start it:

   ```sh
   docker compose up -d
   ```

   The first start downloads the pinned image, so give it a few minutes. If you kept the file's original name, run `docker compose -f docker-compose.example.yml up -d` instead.
4. Open `http://<your server's IP>:8080` in a browser. Next: [First start and the Setup guide](#first-start-and-the-setup-guide).

To change the port, edit the left number in `"8080:8080"`. To change anything later, edit the file and run `docker compose up -d` again: Compose recreates the container with the new settings. A plain `docker restart` does not pick up new folders.

For production, set `IMAGE` to the independently accepted image digest described in [Image delivery and acceptance](#image-delivery-and-acceptance). The table below shows how.

### Every setting explained

Every setting is listed once, with an example for Unraid and one for plain Docker. **Required** settings come first. **Optional** ones can stay empty.

| Setting | What it is | Needed | On Unraid, for example | With Docker, for example |
|---|---|---|---|---|
| **Web UI port** `8080` | The door you open in your browser: `http://<server-ip>:8080`. Reprise listens on TCP 8080 inside its container. | Required | Port `8080`. Change the host port if something else already uses 8080. | `"8080:8080"`. The left number is the port on your server. |
| **App data** `/config`, read-write | Where Reprise keeps its settings, your account, your review decisions and its results. Back this folder up. | Required | `/mnt/user/appdata/reprise` | `/srv/reprise/config:/config:rw` |
| **Media** `/media`, read-only | The folder that holds your videos. Reprise reads files here and can never change them. | Required | `/mnt/user/data` (you choose; the template leaves it empty) | `/srv/data:/media:ro` |
| **Media 2** `/media2`, read-only | A second media folder, for when your videos live in two places. | Optional | `/mnt/user/archive` | `/srv/archive:/media2:ro` (commented out in the example file) |
| **PUID and PGID** | The user and group numbers Reprise runs as. They decide which files it may read and write. | Required, the defaults are fine on Unraid | `99` and `100` | Your own numbers: `id -u` and `id -g` show them (the example file uses Unraid's `99` and `100`) |
| **Working folder** `TMP_FOLDER` | Scratch space for processing. It needs at least 1 GiB free. | Required, the default is fine | `/config/tmp`, which is `/mnt/user/appdata/reprise/tmp` on disk | `TMP_FOLDER: "/config/tmp"` |
| **NVIDIA GPU** `NVIDIA_VISIBLE_DEVICES` and `NVIDIA_DRIVER_CAPABILITIES` | Lets an NVIDIA graphics card decode video. Off by default. | Optional | See [Optional GPU decoding](#optional-gpu-decoding) | See [Optional GPU decoding](#optional-gpu-decoding) |
| **Intel GPU** devices `/dev/dri/...` | Lets an Intel graphics chip decode video. Off by default. | Optional | See [Optional GPU decoding](#optional-gpu-decoding) | See [Optional GPU decoding](#optional-gpu-decoding) |
| **Plex folder** `/plex`, read-write | Plex's whole "Plex Media Server" folder. Only for sending results to Plex. Leave it out for review only. | Optional | `/mnt/user/appdata/plex/Library/Application Support/Plex Media Server` | `"/srv/plex/Library/Application Support/Plex Media Server:/plex:rw"` (commented out in the example file) |
| **`PLEX_CONFIG_FOLDER`** | Tells Reprise where, inside its container, to find that Plex folder: `/plex`. Set it only together with the Plex folder row. Case matters: `/plex` is not `/Plex`. | Optional | `/plex` | `PLEX_CONFIG_FOLDER: "/plex"` (commented out in the example file) |
| **`IMAGE`** | Which image Compose runs. By default it is the pinned image written in the file. | Optional, Compose only | Not used: the template's Repository field holds the image | `IMAGE=ghcr.io/nphil/reprise@sha256:<digest> docker compose up -d`, or put that `IMAGE=` line in a `.env` file next to the compose file |

**The defaults are review only and safe.** Out of the box Reprise reads your media, talks to Plex over the network, and writes only to its own App data folder. Your media is mounted read-only. No Plex folder is mounted, and `PLEX_CONFIG_FOLDER` is empty. The Plex rows above are lines you add on purpose, and only if you decide later to send results to Plex.

A read-only media mount protects your files. It does not control what Reprise may ask a connected Plex to do: other features inherited from Media Preview Generator can write to Plex through its web address (its API), or into Plex's folders, if they are switched on. A writable Plex folder is **not** a default. Mount one only for sending, after backups and checks: see [Turn on sending to Plex](#turn-on-sending-to-plex).

**Keep a review-only install quiet.** Once Plex is connected (step 1 of the [Setup guide](#first-start-and-the-setup-guide)), two Reprise settings make sure nothing writes into Plex's folders. Open Settings, Connections, then **Edit** on your Plex server:

1. On the **Connection** tab, leave **Plex config folder** empty. The setup wizard offers `/plex` there. If you did not share a Plex folder at `/plex`, clear the field.
2. On the **Processing** tab, switch **Write preview thumbnails into Plex** off. Preview thumbnails are the small pictures Plex shows while you move along a video's timeline. Reprise inherited a feature that writes them into Plex's folder, and it starts switched on for a new Plex server.

With both done, the **Setup Health** tab says the Plex folder is not needed, and no preview job writes there. A leftover `/plex` that is not shared stays a critical Setup Health row until you do this. Reprise's older checks expect a Plex config folder to be an existing folder that contains `Media/localhost` whenever a Plex server still has preview thumbnails, chapter thumbnails, Intro & Credits or loudness switched on. With all of those off, a missing folder is not a problem.

**Scratch space.** Reprise needs storage-backed scratch space, a working folder, with at least 1 GiB free. `TMP_FOLDER=/config/tmp` puts it inside App data, which avoids the small `/tmp` memory folder (64 MB) that the examples give the container on purpose. Configuration validation creates the configured folder if needed. Python's own temporary files use the separate `TMPDIR` setting. To redirect those too, create the writable `tmp` folder inside the config volume with the application user's ownership before starting the container, then set `TMPDIR=/config/tmp`. Do not rely on changing this variable after Python has already selected its temporary directory.

**Memory.** An analysis that finds the container nearly out of memory stops itself instead of being killed with the whole app: when the container's programs hold (in memory or swapped out) 88% of its memory limit, the analysis in progress fails with "Reprise stopped this analysis because the container was nearly out of memory", the job ends with that reason, and the episodes it had not reached are analysed again by the next automatic run. The picture comparison that measures a regrade or reframe (the heaviest step: it holds full-size frames) runs for at most as many references at once as 30% of the memory limit holds, one under the shipped 2 GB, two under 6 GB, and at most four. A Reprise container that stops with "Killed" or an exit code 137 in its log was out of memory anyway; raise **Memory limit** (`--memory`, or `mem_limit` in Compose) rather than the worker count.

### Share your media folders with Reprise

Reprise reads your video files directly, so it has to be able to open them. It can only work on episodes it can open, so this step matters. Here it is slowly.

One word is still new: a **path mapping** is a note that says "the folder Plex calls A is the same folder you gave me as B". You will see when you need one.

Plex tells Reprise where each file is, using Plex's own folder path: for example `/data/tv`. Reprise can only open files through its own mount: for example `/media/tv`. Both paths name the same folder on your disk, but Reprise can only use the second one. A path mapping tells Reprise that `/data/tv` is `/media/tv`.

**A worked example on Unraid**

| | Path |
|---|---|
| Where the folder really is on your server | `/mnt/user/data/tv` |
| What Plex calls it (Plex shares `/mnt/user/data` as `/data`) | `/data/tv` |
| What Reprise calls it (you share `/mnt/user/data` as `/media`, read-only) | `/media/tv` |

Plex says a file is at `/data/tv/Show/S01E01.mkv`. Reprise can only open `/media/tv/Show/S01E01.mkv`. The mapping links them: **Path on the media server** `/data/tv`, **Same folder inside Reprise** `/media/tv`. Add one row for each library folder Plex reports.

You can skip the mapping by sharing the folder at the same path Plex uses. Here that means sharing `/mnt/user/data` as `/data`: on Unraid, change the container path of the **Media** field from `/media` to `/data`. Reprise then finds every file at the path Plex reports, and the mapping table stays empty. Either way, the second path in a mapping has to exist inside Reprise, so it must start with a path you shared.

**Where to set it**

- In the setup wizard, on the step **Where are your files?**: open **Advanced**, then **Media path mapping**, and add a row.
- Later: Settings, Connections, **Edit** on your Plex server, the **Path mappings** tab, **Add row**, then Save. The Setup guide's button for step 2, **Fix media folders**, opens this tab for you.

**How to check one real file**

- On a new install, use **Check a real file** in the wizard step **Where are your files?** Paste the full path of one video file as Plex shows it, then press **Check file**. In Plex's web app, open an episode and choose **Get Info**: the file's path is at the top of that window. Reprise answers **File found and readable.**, or says what is wrong: **File not found. Check the mapping and Docker media mount.** or **File found but not readable. Check the container's permissions.** It also says whether a mapping was applied. To open the wizard again later, add `/setup?rerun=1` to Reprise's address.
- From a console inside Reprise (see [Sign in and your account](#sign-in-and-your-account) for how to open one), list the folder: `ls /media/tv`. If you see your shows, the mount works.
- At any time, step 2 of the Setup guide lists every folder Reprise cannot see and says which mount to add.

**Read-only is correct.** Keep every media mount read-only (`:ro` in Docker, read-only access mode on Unraid). Reprise only reads video files, so it never needs to write to them. If a file is "found but not readable", that is a permissions problem (PUID and PGID), not a reason to make the mount writable.

### First start and the Setup guide

1. Open `http://<your server's IP>:8080` in a browser.
2. The first visit shows **Welcome to Reprise**. Choose a username and a password (at least 8 characters). That is the only account, and you are signed in right away. Do this straight after the first start: until the account exists, anyone who can open the page can create it. If you forget the password, see [I forgot my password](docs/faq.md#i-forgot-my-password).
3. The **Setup guide** opens by itself. It is a checklist of seven steps. Each step says in plain words whether it is done, and has one button that opens the place where you do it. The guide checks your real settings every time you open it, so you can leave and come back.

| # | Step | Needed | What it does |
|---|---|---|---|
| 1 | **Connect Plex** | Required | Sign in with your Plex account and pick your server. This opens the setup wizard and takes about a minute. |
| 2 | **Choose libraries and check your media folders** | Required | Tick the libraries Reprise should read, and make sure Reprise can see the folders they use. See [Share your media folders with Reprise](#share-your-media-folders-with-reprise). |
| 3 | **Refresh the library** | Required | Reprise reads your episode list from Plex. It analyzes nothing and changes nothing in Plex or your files. |
| 4 | **Use a graphics card (GPU)** | Optional | Reprise works on your processor alone. A graphics card only makes video decoding a little faster. See [Optional GPU decoding](#optional-gpu-decoding). |
| 5 | **Look up intro times online** | Optional | On by default. Reprise asks the public databases IntroDB and SkipDB where intros and credits are. It sends only the show's id, season, episode and the file's length, and their answers are only suggestions. |
| 6 | **Connect Sonarr and Radarr** | Optional | Lets Sonarr and Radarr tell Reprise about new files, so [automatic mode](#automatic-mode) analyses them straight away. Skip it if you do not use them (Reprise still finds new files within 30 minutes). Details below. |
| 7 | **Send results to Plex** | Optional | Off by default. Writes the ranges you approved into Plex. See [Turn on sending to Plex](#turn-on-sending-to-plex). |

When steps 1 to 3 are done, opening Reprise goes straight to the **Library**, where a short tour starts the first time. The guide stays one click away: choose **Setup guide** in the sidebar, or open Settings, Advanced, Account. **Skip for now** on the guide stops it opening by itself. An install that was already set up before the guide existed (it has an account and a connected Plex) does not show the guide by itself, but it is still in the sidebar.

**Step 6 in more detail: Sonarr and Radarr.** A *webhook* is a short message one app sends to another app's web address when something happens. Reprise uses webhooks, not stored Sonarr or Radarr API keys: Sonarr or Radarr sends a message to Reprise, and Reprise checks that it carries your webhook secret.

1. In Reprise, open Settings, Connections, and copy the **Webhook secret**. Step 6 of the Setup guide shows the two addresses: `http://<server-ip>:8080/api/webhooks/sonarr` and `http://<server-ip>:8080/api/webhooks/radarr`. Use `https://` if you have a reverse proxy that offers it, because the secret travels with every message.
2. In Sonarr or Radarr, open Settings, Connect, add a **Webhook**, and paste the address (method POST). Leave **Username** empty and put the secret in **Password**. Press **Test**.
3. If Sonarr or Radarr see your folders at different paths than Plex does, put their path in the **Path used by Sonarr / Radarr** column of the path mapping (Settings, Connections, Edit, Path mappings).

Review only still holds: analysing a file only reads it, and nothing reaches Plex unless **Allow sending to Plex** is on. A successful **Test** confirms that Reprise can be reached; it does not switch any automation on. To have Sonarr and Radarr tell Reprise about new files, tick the import and upgrade events as in [Turn on automatic mode](#turn-on-automatic-mode). Those same events also start the older per-library webhook jobs (Plex preview thumbnails and the like) according to your library settings, so see the [thumbnail workflow guide](docs/sonarr-radarr-preview-thumbnails.md) before enabling them. If you have no webhook, press **Refresh library** after new episodes arrive, or wait: automatic mode finds new files within 30 minutes.

Known follow-on work is tracked separately: [consistent Reprise navigation across retained pages](https://github.com/nphil/reprise/issues/2) is not claimed as implemented. GPU-assisted analysis ([issue 1](https://github.com/nphil/reprise/issues/1)) is limited to decoding the video that is analysed; see [Optional GPU decoding](#optional-gpu-decoding).

## Sign in and your account

The first visit shows a "Welcome to Reprise" page where you choose a username and a password (at least 8 characters). That is the only account, and the page never appears again once it exists. Until then anyone who can open the page can make it, so do it right after the first start. A short tour of the Library, Analyze and Review follows; Skip closes it for good, and **Take the tour** in the sidebar or under Settings → Advanced → Account opens it again. The same Account section changes the password.

Forgot the password? There is no email reset. Open a console in the container (Unraid: Docker tab, the Reprise icon, **Console**; elsewhere `docker exec -it <container> sh`) and run one of these:

```bash
python3 -m media_preview_generator.web.account_cli reset-password   # a new password for the same account
python3 -m media_preview_generator.web.account_cli reset-account    # start over: the welcome page asks again
```

Both apply at once and sign every browser out. Deleting `auth.json` from the config folder does the same as `reset-account`. Neither touches the webhook secret, your servers or your results.

Sonarr, Radarr, Plex and your own scripts use a separate **webhook secret** (Settings → Connections: show, copy, regenerate). Upgrading from the old token login changes nothing for them: the first start copies the old token (`WEB_AUTH_TOKEN` if it was set, otherwise the one in `auth.json`) into the webhook secret unchanged, and the welcome page then asks for your account. `WEB_AUTH_TOKEN` no longer signs anyone in and can be removed. With `AUTH_METHOD=external` (a proxy or VPN does the signing in) there is no account.

## Optional GPU decoding

A GPU passed into the container decodes the video that analysis compares and the comparison previews. An NVIDIA GPU also shrinks each decoded frame to the comparison grid and measures the frames of a window in batches. Audio, the ffprobe audit and every decision stay as they were: a decision is always the one the CPU would make from the same numbers, so results do not change. With no GPU, or after any GPU failure, the same window runs on the CPU.

- **What uses the GPU.** H.264 in 8-bit 4:2:0 (Baseline, Main, High) and HEVC in 8-bit or 10-bit 4:2:0 (Main, Main 10), from 144 to 4096 pixels on a side. Everything else (MPEG-2, MPEG-4, VC-1, VP9, AV1, 4:2:2, 4:4:4, H.264 Hi10P) decodes on the CPU.
- **It must match the CPU.** At startup each detected GPU decodes two packaged reference clips and has to match the CPU frame for frame: timestamps, pixel format, colour declarations and every plane checksum. A GPU that differs is not used for that codec and the log says why. A check cut short because other apps had filled the card's memory is run again ten minutes later, keeping what it had already passed.
- **It always falls back.** A decode that fails on the GPU is repeated on the CPU, which shows whether the GPU or the file was at fault; a file the CPU cannot decode either fails exactly as it did before. Frames already read are checked against the repeat rather than repeated, so a window is never half one decoder and half another unseen. Five failures in a row pause that GPU for ten minutes. A card that is out of memory because other apps fill it is not a failure: that window falls back as usual and the next one tries the GPU again.
- **You can see and switch it.** The Library page shows one line under its title, for example `Analysis uses GPU: NVIDIA Tesla P40 (NVDEC decode), then Intel UHD Graphics 630 (VAAPI decode).` or `Analysis uses CPU (no GPU found).`, with a button that turns GPU decoding off and on. The same text is `acceleration.label` in `GET /api/reprise/settings`, and `PATCH /api/reprise/settings` with `{"gpu_decode": false}` does what the button does. A GPU turned off (or given no workers) in the inherited GPU settings is not used here either.
- **What decoding saves.** The decoder alone moves on every GPU. The ffprobe audit decodes the same window again on the CPU and costs about as much as the decoder, so a whole analysis speeds up less than its decode does. Measured on the host above (container limited to one CPU, host busy with other work; 11 episodes from 1080p to 4K, each decoded identically on CPU, NVDEC and VA-API): the P40 cut the decoder's CPU time by 26% (46% for 4K H.264, 10% for 10-bit HEVC) and the windows' wall time by 15%, and one whole analysis finished about 4% sooner. The Intel iGPU did not beat the CPU: 7% more CPU time overall and 12% less at 4K, because every frame is copied back through memory. The P40 is tried first, so the iGPU decodes only what the P40 cannot; to keep the iGPU free for other work, turn that GPU off in the GPU settings.
- **What the NVIDIA card does besides decoding.** It shrinks each decoded frame to the comparison grid on the card (FFmpeg's `scale_cuda`; every cell is the exact average of 2, 4 or 8 pixels a side, 4 for 1080p) so only about an eighth of the data comes back, and it measures up to 128 pairs of frames at a time with a small program of its own, so the CPU no longer builds a picture and measures it for every pair. Both steps are held to the CPU. At startup the card shrinks the two reference clips and measures a built-in pair, and every number must equal the CPU's to the last bit; every shrunk frame is checked against FFmpeg's own checksums; a pair whose result lies within 0.001% of a limit is measured again on the CPU; and any error repeats the work on the CPU. A shrink that fails is redone by the same card without shrinking; three such failures in a row pause the shrinking for ten minutes, and shrunk frames that differ from the CPU's stop it until a restart. Running out of video memory because other apps fill the card counts as neither, so the shrinking returns as soon as there is room. H.264 and HEVC frames of 960x540, 1080p and 4K qualify; other sizes, cropped or re-aligned pairs and non-square pixels are handled as before. No CUDA toolkit is installed and nothing of NVIDIA's is shipped: the program is a small file of our own (`cuda_kernels/compare.ptx`) that the driver you already give the container turns into code for your card, which is why `NVIDIA_DRIVER_CAPABILITIES` needs `compute` as well as `video` (the setting below has both). `REPRISE_GPU_REDUCE=0` and `REPRISE_CUDA_COMPARE=0` turn the two steps off.
- **What that saves.** One 20-second intro window of two 1080p H.264 episodes of The Apothecary Diaries, compared on a Tesla P40 that other apps share, runs alternated: 130 and 138 CPU seconds before and 70 and 72 now, 62 seconds of wall time before and about 40 now, and the same range confirmed in every run. FFmpeg's own CPU time per frame fell from about 13 ms to 2 ms (29 ms to 2 ms for 10-bit HEVC at 1080p). The ffprobe audit stays on the CPU, because it is the independent check on the GPU's decode, and is now 59% of the CPU time that is left.
- **How much video memory it may use.** At most what the **GPU memory limit** on the Library page allows (default 2 GB, from 256 MB to 16 GB; `gpu_vram_cap_mb` in `GET` and `PATCH /api/reprise/settings`), and never more than what is free on the card minus 1 GB, so a card shared with other apps keeps its room. It holds memory only while an analysis runs and gives all of it back when the analysis ends. It never frees or moves anything another program holds. When memory runs short it measures fewer frames at a time, then lets the CPU do that work; the analysis never fails because of it.

Settings that work (verified on an Unraid host with a Tesla P40 and an Intel UHD Graphics 630). Preserve the existing resource and security flags and add:

| Setting | Value |
|---|---|
| Extra Parameters | `--runtime=nvidia --group-add=<GID>` (the `GID` is the numeric group of the Intel render node: `ls -ln /dev/dri`; it was 18 here) |
| Variable `NVIDIA_VISIBLE_DEVICES` | the P40's UUID from `nvidia-smi -L` (the template default `void` means no NVIDIA GPU) |
| Variable `NVIDIA_DRIVER_CAPABILITIES` | `compute,video,utility`; `video` supplies the NVDEC library. Never enter a bare `NVIDIA_DRIVER_CAPABILITIES=...` assignment in Extra Parameters: it is not a Docker option |
| Device | `/dev/dri/card1` and `/dev/dri/renderD129`, the Intel nodes on that host. Do not assume `renderD128` is Intel: NVIDIA owns it there |

Do not use privileged mode or change host device permissions. In Docker Compose the same settings are `runtime: nvidia`, the two environment variables, `devices:` for the nodes and `group_add:` (see the commented lines in `docker-compose.example.yml`). Either GPU works alone.

Check it from the host once the container is up:

```sh
docker exec reprise ffmpeg -hide_banner -hwaccels                 # lists cuda and vaapi
docker exec reprise nvidia-smi -L                                 # the NVIDIA GPU
docker logs reprise 2>&1 | grep 'Reprise decodes on the GPU'      # one line per GPU that passed its check
nvidia-smi dmon -s u                                              # on the host: `dec` rises while an analysis runs
```

Intel decoding needs the container's media driver to match its libva; images built from this source carry a matching pair. VA-API on other Intel generations depends on that driver's support for them, and AMD GPUs take the same VA-API path with the image's Mesa driver (not tested here). Whatever the hardware, a GPU is used only after it passes the startup check above. The preview and Intro & Credits workers inherited from the original project keep their own per-GPU worker settings, and they see these GPUs too: a newly detected GPU is enabled there by default with one worker.

## Turn on sending to Plex

**Sending is optional and off by default.** Without it, Reprise only reads: it finds repeated intros and credits, you review them, and nothing in Plex changes. Turn sending on only when you want your approved ranges to appear as skip markers in Plex.

What sending does: Plex keeps its intro and credits markers in its own database, which is a single file. Sending writes your approved ranges straight into that file. A mistake in a database file can damage a whole Plex library, so the rules below are strict. Do them in order.

### Before you start

- **A Plex Media Server whose database Reprise recognises.** Reprise doesn't look at Plex's version number. Before every change it checks that Plex's database is laid out the way it expects, and if Plex changed that in an update it refuses and sends nothing ("Plex's database is laid out differently from what Reprise expects"). A skip you approved stays approved and is sent by itself once that works again.
- **Plex and Reprise on the same machine.** Reprise opens Plex's database file itself, so the file has to be on a local disk of that machine. A copy of the folder, or a folder reached over the network (NFS or SMB), does not work.
- **Plex running.** Reprise checks that Plex has its database open when you turn sending on, and again for every change.
- **A Plex Pass, to see the result.** Plex serves no intro or credits markers (the Skip buttons) unless the server has a Plex Pass, and the person watching needs a Plex Pass or to be in your Plex Home.
- **One marker made by Plex itself.** Plex creates the one database row that every marker hangs off the first time it finds an intro or credits marker. If your Plex never has, turn on Plex's own intro detection for one library and play an episode first. Afterwards, leave that library's own marker setting on, or Plex hides every skip marker in it.

### The safe steps

1. **Back up Plex's database.** Run this on your server, and change `plex` to the name of your Plex container:

   ```sh
   docker exec plex "/usr/lib/plexmediaserver/Plex SQLite" \
     "/config/Library/Application Support/Plex Media Server/Plug-in Support/Databases/com.plexapp.plugins.library.db" \
     ".backup '/config/library-db-before-reprise.db'"
   ```

   It prints nothing when it works. The copy lands in the folder you share with Plex as `/config`; on Unraid that is usually `/mnt/user/appdata/plex/library-db-before-reprise.db`. Check that the file is there with `ls -lh`.

   `Plex SQLite` is the database tool that comes with Plex, and `.backup` makes a consistent copy even while Plex is running. **A plain file copy while Plex runs is not a safe backup**: the copy can mix old and new data and be corrupt (SQLite's own page, [How to corrupt an SQLite database file](https://www.sqlite.org/howtocorrupt.html), says so). If your Plex image keeps its data somewhere else, use the path of `com.plexapp.plugins.library.db` as Plex sees it inside its own container. The file always sits in `Plug-in Support/Databases` inside the `Plex Media Server` folder.
2. **Find Plex's whole "Plex Media Server" folder.** It is the folder that holds `Preferences.xml`, `Plug-in Support` and `Media`. With the usual Plex Docker images it sits inside Plex's `/config` folder, at `Library/Application Support/Plex Media Server`. On Unraid that is usually:

   ```sh
   ls "/mnt/user/appdata/plex/Library/Application Support/Plex Media Server"
   ```

   You should see `Media`, `Plug-in Support` and `Preferences.xml`. Share the whole folder, not a part of it: Reprise reads `Preferences.xml` to know whose database it is, and looks for the database in `Plug-in Support/Databases`.

   **Use the same host path Plex itself uses.** On Unraid, open the Docker tab, click the Plex icon, choose **Edit**, and read the host folder next to `/config`. If Plex says `/mnt/user/appdata/plex`, write `/mnt/user/appdata/plex/...` for Reprise too, not `/mnt/cache/appdata/plex/...`, even though both reach the same disk. SQLite's file locks only work when both programs open the very same file, and on Unraid the user share (`/mnt/user`) and the disk (`/mnt/cache`) can show one file as two different files to those locks. Reprise checks that Plex has the database open through the folder you gave it, and refuses when it does not. Share the real folder: not a copy, and not a network share.
3. **Share it with Reprise, read-write, at `/plex`.** Read-write, because Reprise writes the markers into the database. Reprise runs as the user and group in PUID and PGID, and that user must be allowed to write Plex's files. On Unraid those are usually 99 and 100 for Plex too, the same as Reprise's defaults. Elsewhere, `ls -ln` on the folder shows the owner's numbers, and PUID and PGID must match them.
   - **Unraid:** Docker tab, Reprise icon, **Edit**, **Show more settings**. Set **Plex folder (optional, for sending)** to the host path from step 2 (its container path `/plex` and read-write mode are already set). Set **Plex folder variable (optional, for sending)** to `/plex`. Click **Apply**.
   - **Docker Compose:** in `docker-compose.yml`, remove the `# ` in front of the two lines marked `(optional)` for Plex (the `/plex` volume and `PLEX_CONFIG_FOLDER`), put your host path in the volume line, then run `docker compose up -d`.

   Recreate only Reprise. Never restart Plex: it keeps running and needs no change. Unraid's **Apply** and `docker compose up -d` both recreate the container with the new folder, while a plain restart does not add a new folder. Linux paths are case-sensitive, so `/plex` and `/Plex` are different folders.
4. **Tell Reprise where the folder is.** Open Settings, Connections, then **Edit** on your Plex server. On the **Connection** tab, set **Plex config folder** to `/plex` and Save. Reprise copies `PLEX_CONFIG_FOLDER` into its settings on the very first start only. On an install that has already run, this field is the one that counts.
5. **Turn sending on.** Open Settings, **Sharing**, and switch on **Allow sending to Plex**. Reprise asks you to confirm; choose **Allow**. It then checks your setup with up to 25 episodes from your library, and one that passes every check is enough. If something is missing, the switch stays off and the reason appears under it (see [Troubleshooting](#troubleshooting)).
6. **Send one change, and confirm each time.** Open an episode in the Library, review it and save your review (saving never changes Plex). In **Send to Plex**, choose the Plex copy, then press **Prepare a Plex change** and read the current and proposed markers. Nothing is written yet. Press **Apply to Plex** and confirm. Reprise writes only if Plex still matches what you reviewed; otherwise it refuses rather than guesses. It touches only intro and credits markers.

### How to undo

- **Stop sending.** Switch **Allow sending to Plex** off. While it is off, Reprise cannot apply any change to Plex.
- **Undo one change.** Open the episode and its **Send to Plex** section. It lists every change Reprise prepared or applied for that episode. Press **Undo** on an applied one and confirm. Undo needs the switch on, so switch sending off only after you have undone what you want to undo. Undo refuses when Plex's skip markers for that episode changed since, for example when Plex found its own markers meanwhile, so it never overwrites someone else's change; a refused Undo leaves the change as it was, so it can be tried again. A change marked **Not sure it went through** has **Check Plex again**, which settles it only when Plex's markers are exactly what they were before or what Reprise sent.
- **Go back to your backup.** If something goes badly wrong, stop Plex and put your backup in place of its database. Plex's page [Restore a database backed up via Scheduled Tasks](https://support.plex.tv/articles/202485658-restore-a-database-backed-up-via-scheduled-tasks/) lists the steps: move the old database and its `-shm` and `-wal` files aside, copy the backup in under the original name, make sure Plex can read and write it, then start Plex.

## Automatic mode

Automatic mode (also called autopilot) is Reprise looking after intro and credits on its own. It runs as one scheduled job inside the app, once a minute. There is nothing extra to install, and it needs no outside script or AI. It does four things:

1. **Analyses new and changed files.** Reprise reads Plex's list of your library and analyses only files that are new or changed. It skips anything already analysed and up to date, and never queues a file twice. A new import goes to the front of the queue. If more than 50 turn up at once (a backlog, for example after a big move), they wait at low priority instead. A file that keeps failing is tried again after 30 minutes, 2 hours and 8 hours, then left alone.
2. **Works through the rest of the library quietly.** 5 files at a time, at low priority, only while none of Reprise's own jobs is waiting. It starts with the shows you watch most (by Plex's play counts for the Plex account Reprise uses, then most recently watched, then A to Z), in season and episode order, then films, then specials (season 0).
3. **Sends sure matches to Plex.** Only when **Allow sending to Plex** is on. See "What counts as a sure match" below.
4. **Alerts your phone** when something needs attention. See "Phone alerts" below.

### What counts as a sure match

Reprise sends a range to Plex by itself only when all of this is true:

- It is a TV episode (never a film, never a special) and its analysis is complete and up to date.
- Reprise **confirmed** it by finding the same picture and the same sound in other episodes. A suggestion from Plex or an online database never counts, and neither does a gap Reprise only filled in between two confirmed pieces.
- It is one unbroken run, and nothing you approved, locked, kept or decided yourself touches it.
- It passes every check a manual send passes, including a dry run of how Plex would store it.
- Nothing was ever sent, undone or left unfinished for that episode before. Reprise sends an episode at most once by itself.
- If Plex lists the episode under more than one file (a 1080p next to a 4K, as with some My Hero Academia seasons), every copy is sure of exactly the same skip. Plex keeps one set of skips per episode, so Reprise then sends all the copies together in one change; if any copy disagrees or is not ready, none is sent and the episode waits for you.

Only the kind it is sure about is replaced: sure credits leave Plex's intro exactly as it is, and the other way round. Everything else waits for your approval, as before.

### Keeping Review short

Review is meant to hold only the true edge cases, so you can skip it for weeks (162 cards became about 20 on the list it was measured on). A card is there for one of four reasons, and says which in one plain sentence:

- **it covers story**: a skip Plex serves, or Reprise would send, runs over a scene of the story (Plex's credits skip over a scene, or over a scene you protected);
- **two sources disagree with Plex**: at least two independent sources that are not the AI model (the file's chapters, an online database, the comparison with other episodes) agree on a *different* stretch than the skip Plex has;
- **a correction of your own skip**: two or more such sources agree on a stretch more than 5 seconds from where you approved, the song goes on for more than 5 seconds right outside your skip, or your skip covers story. Credits you run to the end of the file, through the preview of the next episode, are not questioned for that;
- **something you kept or locked is in the way** of a skip Reprise is sure of.

Everything else is kept with the episode's analysis, still visible on the episode's own page, but never put to you:

- one card per episode and kind: an episode with two audio tracks or two versions is one card, and your answer applies to all its files;
- a guess only the AI model (or one source) made on a stretch Plex already has: Plex's skip stays;
- credits under 10 seconds and intros under 8 seconds;
- a refinement of Plex's own skip (two or more sources that are not the AI model agree within 2 seconds, it overlaps Plex's skip by 60 percent, it is as long as the season's usual one to within 3 seconds, and no story is involved) is held while Reprise watches how often that would have matched you (see the checks below), and once that check has earned it, Reprise applies it itself;
- a piece the comparison with other episodes confirmed that is shorter than 70 percent of what the season's own approved skips show (for example partial ending pieces); where the season's length is known an extension needs an analysis that checks the other edge, so a lone piece is only held;
- a suggestion nobody is sure of where **Plex has no skip at all**, and a sure one Reprise sends by itself;
- skips that Plex already serves to within 2 seconds, and a suggestion that only restates a skip Reprise or you already sent.

Rules added after the first cards were checked against the frames:

- **Credits you approved that stop within 5 seconds of the end of the file** are sent as the final credits (to the end), unless a chapter named for the story starts in that last stretch: then they end where that chapter starts and are not final. A chapter that is only numbered ("Scene 2", "Part 3") after the ending is not proof of story for a skip *you* approved (it is often a studio logo); an automatic send still refuses it.
- **A credits chapter followed by a named post-credits chapter** (Epilogue, Part C) is offered as that chapter's own start and end, whatever Plex's markers are, even with two Plex credits markers.
- **The same pictures at the same offset in other episodes of the season are never story**: the check that flags Plex's credits skip over a story scene looks at the other episodes before flagging, so an ending animation is not a story scene.
- **An unnamed chapter as long as the season's known opening or ending** (within 1 second) counts as chapter evidence for both edges.
- **A skip that already has the season's length, with a release's timing at another offset** (for example a copy that opens with a content warning) is not questioned unless this file's own comparison with other episodes backs the other place.
- **An approval given to one copy of an episode before answers applied to every copy** is given to the other copies when you send it, so Plex gets one agreed set.

A skip never runs into a chapter named for the story (Part A, Scene 3, Avant, Prologue, Epilogue) because of a rounding difference: an edge within 2 to 4 seconds of where such a chapter starts or ends moves onto that boundary (Summer Time Rendering S1E1: the intro ends at 6:16.9, where Part A starts, not at 6:20.5). Where the chapters read story part, then the credits (named or not), then a post-credits Epilogue or Part C, the credits are that middle stretch and not final, and Plex's own marker is only questioned over the story scene.

An episode that has two copies counts once in the figure at the top of the page, which reads like **"12 items need you (down from 30 last week)"**. The most-watched shows come first (by Plex's play counts, then most recently watched), so a short look covers what matters most. Every six hours Reprise writes the figure down (it shows in **How often Reprise was right**, and `GET /api/reprise/accuracy` returns it as `queue`). If the pile grows by a quarter and at least 20 items in a week, you get one alert, "Review is filling up", which closes when it stops growing.

Every automatic change can be undone like any other (open the episode, **Send to Plex**, **Undo**) and shows as **Sent to Plex automatically** in the [Plex report](docs/reprise-api.md#plex-report). Before the first automatic change of each day, Reprise makes a safe copy of Plex's database in `/config/plex-db-backups/` (inside the container; the newest 7 are kept). If that copy fails, nothing is sent and you are alerted. If Plex refuses a change, Reprise puts your episode back as it was, pauses automatic sending (30 minutes; 6 hours after 3 refusals in a row) and alerts you. If it cannot tell whether Plex took a change, it pauses for 6 hours, never repeats it and alerts you.

Whatever finds a span, Reprise never sends one by itself that is clearly not a skip: **credits** must be at least 10 seconds long (15 when they are only a card at the very end of the file) and start after the middle of the file, and an **intro** must end before the middle. The last check before Plex (the publisher) enforces this too, so it holds for every automatic send. Your own sends are not limited by it. A file whose opening is labelled "Credits" in its chapter marks (The Legend of Kitchen Soldier does this) is not taken for an ending: an ending chapter in the first half of a file is ignored.

Heads-up: the first automatic pass after an update can send episodes that were analysed earlier and now qualify. If you would rather look first, switch **Send sure matches to Plex automatically** off before you update.

Films get credits only, and only as suggestions (Plex's own credits marker, and the online databases SkipDB and TheIntroDB). They wait for your approval and are never sent automatically. Reprise does not detect credits in films yet. Scenes during or after credits stay protected, as for episodes.

### Removing Plex's own skip

Sometimes the skip Plex serves is the problem (a credits skip that runs over the story, an intro skip nobody wants). On a Review card where Plex has a skip of that kind, **Remove Plex's skip** (key **R**) says in one line what it will do, for example "Removes Plex's credits skip 21:53 to 22:17. This episode will have no credits skip.", and asks you to confirm (press **R** again, or **Esc** to cancel). It goes the way an approval does: Plex's database is backed up first, the change is journalled, and Reprise reads Plex back to check the skip is gone. It appears in **Recent changes** with **Undo**, which gives Plex its skip back exactly. Every copy of the episode is handled together.

It is your answer "no skip of this kind here", not a skip for Reprise to learn from: the season pattern is not taught anything, a new analysis does not ask about it again, and nothing is ever sent there by itself. If Plex later puts a skip of that kind back on its own, Reprise raises one card to tell you and changes nothing; remove it again or keep it. The API is in [docs/reprise-api.md](docs/reprise-api.md).

### Turn on automatic mode

1. **Check the switches.** Open Settings, **Sharing**, and find **Automatic work**. All three switches are on by default: **Send sure matches to Plex automatically**, **Work through the rest of the library quietly** and **Send me an alert when something needs attention**. A line under them shows how many files are waiting in the queue, when Reprise last looked at Plex and the last alert. Switching the first one off pauses automatic sending only; analysis carries on.
2. **Let Sonarr and Radarr tell Reprise at once.** First make sure you added the Reprise webhook in [step 6 of the Setup guide](#first-start-and-the-setup-guide). Then, in the webhook you made for Reprise:
   - **Sonarr:** Settings, Connect, open it, tick **On File Import** and **On File Upgrade**, and leave every other event off. Save.
   - **Radarr:** Settings, Connect, open it, tick **On Import** and **On Upgrade**, and leave every other event off. Save.

   Without this, Reprise still finds new files, within 30 minutes. If a message arrives before Plex has scanned the file, Reprise asks Plex again every 2 minutes, up to 6 times. These events also start the older per-library webhook jobs, according to your library settings.
3. **To let it send to Plex,** follow [Turn on sending to Plex](#turn-on-sending-to-plex), including the backup and the **Allow sending to Plex** switch. Both switches must be on. While **Allow sending to Plex** is off, automatic mode only reads and analyses, and the line under the switches says "Sending to Plex is switched off, so nothing is sent."
4. **Set up phone alerts** (optional), below.

### Phone alerts

Reprise sends alerts with [ntfy](https://ntfy.sh/) to the server `https://ntfy.nateshome.net`, topic `homelabber`. Both are built in. You give Reprise only the access token: save it as the file `ntfy-token` in the folder you share with Reprise as `/config` (so `/config/ntfy-token` inside the container), and make the file private (`chmod 600`). Reprise reads it only at the moment of sending and never writes it to a log. Press **Send test alert** (under the switches) to check: it sends one message even when alerts are switched off, and says in words if it could not.

You get one alert per problem, never one per file, and a plain "fixed" message when it clears. The alerts are:

- Episodes were set aside after repeated failures (one message per job).
- Reprise paused an analysis because it kept stopping.
- Plex, or Plex's library list, could not be reached for more than 1 hour.
- Plex refused an automatic change.
- The daily backup of Plex's database failed.
- Low disk space where `/config` lives (alert under 2 GB free, fixed at 3 GB).
- An automatic change whose result Reprise cannot tell.

### Checks that only watch until they have earned it

Reprise also checks its own work against the picture and the sound of the file: where the pictures cut or fade to black, where text appears or goes, where a song starts or ends. Where these disagree it asks the local vision model (see [Detection evidence and limits](#detection-evidence-and-limits)) a short question about three to ten frames. It never loads the model itself, asks about at most 16 frames an episode, works on one episode at a time at low priority, and not while Plex is playing. There are seventeen checks: the **exact version of Plex's skip** (applies a refinement of a skip Plex already has by itself once the record is clean), the **edge check** (confirms or moves a skip's start and end), **story after the credits** (an ending with story over it is not final), the **credit-text check** (drops a credits start where no frame shows credit text), the **nightly self-audit** (suggests a correction to something you approved, never changes it), **replace my own earlier send** (watching only for now) **ask me instead** (what it cannot decide goes to Review) and **your show's usual timing** (when you have confirmed at least five episodes of a show whose intro or credits sit at the same place, a lone AI-model or comparison reading of another episode that lies there, within 1.5 s at both edges, counts as confirmed; it never makes a skip by itself and watches first like the others: on To approve it reads "Watching only: 12 checked, 12 agreed, 0 wrong (12/30 needed)."), and **whole opening or ending, not a piece** (when a found opening or ending is only part of its chapter, such as 67 s of a 90 s opening, it completes it to the whole chapter, but only if other sources or the picture and the sound stand on both edges and your confirmed episodes of the season show that chapter is the opening or ending there), and **whole ending, from the season** (when Plex has no credits marker and only a piece of the ending was found, such as a 10 s end card while the ending song starts two minutes before the end, it takes the whole stretch where your confirmed episodes of the season put it, but only if the episode's own readings agree), and **whole ending, from its first and last picture** (when two of your confirmed episodes of a season show the same ending song, it learns the song from what those two go on showing together, so your own skips may run on through the next-episode preview; it takes the song in another episode only when its first and last pictures are both there, the same distance apart, and runs to the end of the file only where yours do and about as much is left after the song (a story scene after the song is never skipped); no Plex marker, chapter or analysis needed, though for an episode that was never analyzed it only writes down what it saw), and **missing ending, from its first and last picture** (the same look for an episode with no credits skip at all, where Plex has none and Reprise proposes none: it offers the song as the skip, unless something else puts the ending elsewhere, and nothing is ever sent where you set a skip, removed one, keep a scene or turned this answer down. An episode that was never analyzed is analyzed first, at low priority). Whatever this check says, Reprise never sends by itself an opening or ending that starts where a 60 to 110 second chapter starts and stops 8 s or more before its end: that is left for you. The thirteenth is **story scenes under Plex's credits skip** (a finale that rolls its names over an epilogue, which Plex marks as credits): once on, it only asks you, under To approve, at most three of these questions at a time, and never sends or changes anything. The fourteenth is **the next-episode preview too** (when your confirmed episodes of a show run the credits through the preview to the end of the file, it works out the same for another episode, but only when the added part opens with the preview's title card and holds no story). The last two are **exact opening, from the season** and **missing opening, from the season** (when two of your confirmed openings of a season match another episode by sound, the exact start and end are worked out from the pictures, for an episode that has an opening to correct or none at all; both only write down what they find until their records are clean and you turn them on; then the exact opening takes the place of Plex's, or fills the gap, and a new episode's opening is looked for before anything of it is sent, so it goes out in the same send as the credits). And **somebody talking under a skip** (reads the subtitle lines under a skip and writes down where somebody of the episode talks there; while it only watches, a skip with somebody still talking as it starts is left on **To approve** instead of being sent; once on, a new or changed skip, Reprise's or Plex's, starts later or ends earlier so that nothing said is skipped, without asking you; a skip is never made longer, the skips that stand when you turn it on stay as they are, and where less than 10 seconds would be left nothing is sent and you are asked once about a skip Plex serves).

Each check starts by **watching only**: it writes down what it would have done next to what Reprise did, and changes nothing in Plex or in your approvals (the talk check above is the one that holds a send while it watches, where somebody is still talking as the skip starts; once it is on it moves a new skip off the talk instead of asking). **How often Reprise was right** on the **To approve** page shows where each one stands: *Watching N/30*, *Ready*, *On*, *Kept off* or *Turned itself off*. After at least 30 episodes over at least 7 days in which the check agreed with what you decided and was never wrong, Reprise sends **one** phone alert with a **Keep it off** button and turns the check on by itself a day later. You never have to remember to switch anything on; the same panel has **Turn it on** and **Keep it off** if you want to decide sooner. A check that is on and then produces a send you correct or undo goes back to watching by itself and tells you once.

## Troubleshooting

Find the words you see in the first column. Where a row says **Edit**, it means Settings, Connections, then **Edit** on your Plex server.

| What you see | Why | What to do |
|---|---|---|
| **Sending to Plex needs Plex's database, and Reprise can't see it: ...** (under the Sharing switch; step 7 of the Setup guide names the same reason) | Reprise looks for Plex's database file inside its own container and cannot use it. The words after the colon say which case: the Plex config folder is not set; nothing is shared at that folder; the folder is there but Plex's database is not in it (only part of Plex's folder is shared, for example just `Media/localhost`); Plex's `Preferences.xml` is missing or belongs to a different Plex; Reprise is not allowed to write the database; or the database is on a network share. | Share Plex's whole "Plex Media Server" folder, read-write, at the path in **Edit**, **Connection** tab, **Plex config folder**. Follow [Turn on sending to Plex](#turn-on-sending-to-plex). |
| **Sending to Plex can't be turned on: ...** | The folder is fine, but one of Reprise's safety checks failed for every episode it tried (up to 25). It shows the most common reason. | Look the reason up in the second table below. |
| **Plex database not found at ...** (Setup Health, in the Intro & Credits part, when that feature is on) | The Plex config folder is set, but `Plug-in Support/Databases/com.plexapp.plugins.library.db` is not inside it. | Share the whole "Plex Media Server" folder. `ls` on it should show `Media`, `Plug-in Support` and `Preferences.xml`. |
| **Plex's database is on a network share ...** (same places) | The database is on a network drive such as NFS or SMB, or on a disk type Reprise cannot tell is local. SQLite cannot share its file locks over a network, so Reprise refuses. | Run Reprise on the same machine as Plex and share the real, local Plex folder. |
| **This app (user ...) can't write ...** (same places) | Reprise is not allowed to write Plex's database or folder. Either the folder is shared read-only (`:ro`), or the files belong to a different user than the one Reprise runs as. | Share the folder read-write. Set PUID and PGID to the owner of Plex's files (`ls -ln` shows the numbers). |
| **output.plex_config_folder '...' does not exist on this container** (a red message when you press Save in **Edit**), or **'...' does not exist on this container. Verify the mount is correct.** (Setup Health) | A Plex config folder is typed in (the setup wizard offers `/plex`), but nothing is shared into Reprise at that path. | Review only: clear **Plex config folder** on the **Connection** tab, switch **Write preview thumbnails into Plex** off on the **Processing** tab, and save. Sending: share the Plex folder at that path first, then save. |
| **Media folder unavailable**, **File unavailable** or **File missing** in the Library, or **Reprise can't see ...** in step 2 of the Setup guide | Reprise cannot open a folder or file Plex told it about. The folder is not shared at the path Reprise looks at, a path mapping is missing or wrong, your storage was not ready when Reprise started, or the file was renamed or replaced (for example by a Sonarr or Radarr upgrade). | Follow [Share your media folders with Reprise](#share-your-media-folders-with-reprise), then press **Refresh library**. A folder that is there but empty may be a network share that was not ready: restart Reprise once the share is up. If Reprise cannot read it, check the share's permissions for the user Reprise runs as (PUID and PGID). |
| **No Plex library is connected yet.** (Library) | Plex is not connected, or no library is chosen. | Do steps 1 and 2 of the Setup guide, or open Settings, Connections. |
| **Connection failed** (setup wizard, or a server card in Connections) | Reprise cannot reach Plex or sign in: the address is wrong, Plex is not running, or the sign-in is no longer valid. | Use your server's IP and Plex's port, for example `http://192.168.1.100:32400`, not `localhost`. Inside Reprise's container, `localhost` means Reprise itself. Check that Plex is running, and sign in again if asked. |
| **401** or **Authentication required** when Sonarr or Radarr tests the webhook | The webhook secret is missing or wrong. | In the Sonarr or Radarr webhook, leave **Username** empty and put the webhook secret (Settings, Connections, Webhook secret) in **Password**. If you regenerated the secret, update every sender. If they cannot reach Reprise at all, use the server's IP, not `localhost`, and port 8080. |
| **Send test alert** says "No ntfy token was found", "refused the message" or "could not be reached" | The token file is missing or wrong, or the alert server cannot be reached from Reprise. | Save the token as `ntfy-token` in the folder shared as `/config` (see [Phone alerts](#phone-alerts)) and press the button again. A refusal with a code usually means a wrong token. |
| **Publication conflict; refresh and try again** (**Prepare a Plex change** or **Apply to Plex**) | Something changed since you reviewed the episode (the file, Plex's details for it, or your saved review), or a safety check refused. Reprise refuses rather than guesses. | Refresh the library, open the episode again, save your review, and prepare the change again. If every episode is refused, go through "Before you start" in [Turn on sending to Plex](#turn-on-sending-to-plex), including Plex's own marker. |

After **Sending to Plex can't be turned on:** the reason that follows is one of these:

| Reason shown | What it means | What to do |
|---|---|---|
| The local Plex database did not pass its safety checks | Reprise found the file, but a check failed. The checks are: the database is on a local disk, Reprise can write it, and Plex has it open through the very same folder. Plex may be stopped, Reprise may reach the file by a different path than Plex does, the folder may be shared read-only, or the database may be on a network share. | Start Plex. Use exactly the host path Plex uses. Share read-write. See the rows above. |
| Plex's database is laid out differently from what Reprise expects | Plex changed its database in an update, so Reprise can't be sure of writing it safely and sent nothing. Your approvals are saved and are sent by themselves once Reprise knows the new layout. | Update Reprise. |
| The local database belongs to a different Plex server | `Preferences.xml` in the shared folder names a different Plex than the one Reprise is connected to. | Share the folder of the Plex you connected. |
| The connected Plex server identity changed | The Plex Reprise is connected to now is not the Plex the episode was read from. | Check the address in **Edit**, then refresh the library. |
| The publication target is not current and uniquely bound, or no episodes are in the library yet | The episode changed since Reprise read it, or there is no episode to check. | Refresh the library and try again. |

## Image delivery and acceptance

The image workflow makes one cold candidate build, pushes it by digest, and checks the bundled source and license artifacts, FFmpeg configuration, and startup health before publishing a full source-commit tag. A tag identifies the source revision; use the immutable image digest to ensure the image deployed is exactly the one independently tested and accepted. These automated checks do not establish legal compliance or replace independent acceptance.

The current image, built from source `85444b437f19abccd53270b2a3dc14618ce10e2b`, is `ghcr.io/nphil/reprise@sha256:7f5c92f1c8cc231641ff5b81670d5b61acd2f015d7af2602161969243ce33b66`. It passed the [image checks](https://github.com/nphil/reprise/actions/workflows/image.yml). On the reference Unraid host, the container started healthy on Plex 1.43.6 with its settings, mounts, GPU access and port unchanged. Both deployment examples pin this exact image.

The earlier detector candidate from source `170b633b8e6adeefadf5201106fbfce51a19e8e5` passed the independent native-engine holdout. This image changes the verification profile (audio timestamp tolerance, 3 nearest references, Plex suggestions), and that holdout has not been repeated for it.

An earlier two-cold-build comparison of revision `ac40` found matching runtime configuration and uncompressed layer inventories; source, license and startup checks passed. That comparison concerned a different revision and does not establish that current rebuilds are identical.

## Publication safety

Plex publication is off by default. Preparation may be reviewed without enabling writes; applying or undoing a change requires explicit enablement and current, approved, compatible results for every playable version. Unsupported, missing or mismatched versions and unsafe end-of-file ranges are refused rather than guessed. Before a Plex write, Reprise records intent separately; after interruption it compares the recorded before and after states and marks any other state uncertain rather than replaying blindly. Undo refuses when the affected Plex state has changed since publication. Back up Plex and validate on disposable data before considering production use.

Saving or locking review decisions does not publish them. Prepare, inspect and apply are separate steps; incompatible disjoint or protected ranges are refused rather than merged into an unsafe Plex marker. Recovery does not blindly repeat an interrupted write. The retained upstream guides describe Media Preview Generator and can differ from this fork; use this README and the [Reprise API guide](docs/reprise-api.md) for current behavior.

## Attribution and provenance

Reprise derives from [Media Preview Generator](https://github.com/stevezau/media_preview_generator), MIT copyright 2025 Steve Adams and contributors; see [LICENSE](LICENSE). The repository preserves its history from commit `49fd9f6592d7b74139d31075a75f83bdf1a3bb28`. [Recurring Content Detector](https://github.com/nielstenboom/recurring-content-detector), MIT copyright 2019 Niels ten Boom, is retained with its [license](third_party/recurring-content-detector/LICENSE) and non-squashed history. The original revision was `b248e17fa9f8d384ae8a146abc7a5d47190aaaa6`; the filtered imported revision is `9905c17c9e17a08a1b99bd90708d867f978015eb`. Two film-derived test videos with unverified redistribution rights were removed from every imported revision, so their original integration tests need independently licensed fixtures.

The bundled Manrope font identifies itself as version 4.504, copyright 2019 The Manrope Project Authors. Its [SIL Open Font License 1.1 and copyright notice](media_preview_generator/web/static/fonts/MANROPE-LICENSE.txt) are distributed alongside the font; the [Manrope project](https://github.com/sharanda/manrope) is its upstream.

The FFmpeg built from the current source includes software based in part on the work of the Independent JPEG Group. Its source, build configuration and applicable license notices are included in newly built images.

To update the detector, make a disposable clone and filter it *before* pulling it into this repository. Replace `<revision>` with the chosen upstream commit. Do not fetch its unfiltered history into Reprise.

```sh
git clone --no-tags https://github.com/nielstenboom/recurring-content-detector.git /tmp/reprise-rcd-update
git -C /tmp/reprise-rcd-update checkout -B filtered <revision>
git -C /tmp/reprise-rcd-update filter-branch --force --index-filter 'git rm --cached --ignore-unmatch tests/data/video0.mp4 tests/data/video1.mp4' --prune-empty -- filtered
git subtree pull --prefix=third_party/recurring-content-detector /tmp/reprise-rcd-update filtered

Review new upstream assets and licensing before an update; filtering those two known paths alone does not prove other material is redistributable. Record the original and filtered revision with each update.

The GPU capability probe clip is generated synthetic video, not footage. Reproduce it with FFmpeg:

```sh
ffmpeg -f lavfi -i testsrc2=size=320x240:rate=24:duration=2 -an -c:v libx264 -pix_fmt yuv420p -movflags +faststart -y media_preview_generator/gpu/assets/test_video.mp4
```
