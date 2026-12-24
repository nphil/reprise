# Preview pictures and loudness

Two extras Reprise inherits from Media Preview Generator. Both are optional, and both can run on a schedule
(Settings, **Scheduled scans**) or on a [helper machine](remote-nodes.md).

## Preview pictures

The small pictures a player shows while you move along the timeline. In Settings, **Preview pictures**, switch them on
for a server, then **Make them now**. For Plex they are written into Plex's own folder, so it has to be shared
read-write (see [Turn on sending to Plex](../README.md#turn-on-sending-to-plex) for that folder). **More** has the
seconds between pictures, chapter pictures, picture quality and the look of HDR video.

### HDR and Dolby Vision

HDR10, HLG and Dolby Vision with an HDR10 or HLG base layer are converted to normal colours. Dolby Vision Profile 5 has
no base layer: it needs a hardware Vulkan driver, and without one its pictures get a green and purple tint. Correct
colours for Profile 5 are not established in the bundled FFmpeg. Intel and AMD get Vulkan by passing `/dev/dri` into
the container. NVIDIA needs `NVIDIA_DRIVER_CAPABILITIES=all`.

### NVIDIA graphics files missing from the container

Reprise says this when CUDA works in the container but none of NVIDIA's graphics driver files arrived. Look for them on
the host:

```bash
find / -xdev -name 'libGLX_nvidia.so*' 2>/dev/null
```

If it finds nothing, the host driver was installed without its graphics part: install the full driver. If it finds
them, the host's NVIDIA container setup does not pass them in. Mount them yourself, replacing `/usr/lib` with the folder
`find` printed and `<version>` with your driver version:

```yaml
    volumes:
      - /usr/lib/libGLX_nvidia.so.0:/usr/lib/x86_64-linux-gnu/libGLX_nvidia.so.0:ro
      - /usr/lib/libEGL_nvidia.so.0:/usr/lib/x86_64-linux-gnu/libEGL_nvidia.so.0:ro
      - /usr/lib/libnvidia-glcore.so.<version>:/usr/lib/x86_64-linux-gnu/libnvidia-glcore.so.<version>:ro
      - /usr/lib/libnvidia-glvkspirv.so.<version>:/usr/lib/x86_64-linux-gnu/libnvidia-glvkspirv.so.<version>:ro
      - /usr/lib/libnvidia-tls.so.<version>:/usr/lib/x86_64-linux-gnu/libnvidia-tls.so.<version>:ro
      - /usr/lib/libnvidia-eglcore.so.<version>:/usr/lib/x86_64-linux-gnu/libnvidia-eglcore.so.<version>:ro
      - /usr/lib/libnvidia-glsi.so.<version>:/usr/lib/x86_64-linux-gnu/libnvidia-glsi.so.<version>:ro
```

A file that does not exist on the host is created there as an empty folder, so check each one first. Change the version
after a driver update.

## Loudness

Plex's **Normalize Loudness** needs every audio track measured first. Reprise can measure them for Plex movie and TV
libraries (not music, trailers or extras) on the CPU and store the result in Plex's database. In Settings,
**Loudness**, switch on **Measure loudness for Plex**, pick the libraries, then **Measure now**. It needs Plex's folder
shared read-write, or a [helper machine](remote-nodes.md) beside Plex (version 1.2.0 or newer), and Plex running.
Playing with Normalize Loudness still needs Plex Pass.

### Undoing it

Every write is recorded in `/config/loudness-writes.jsonl` (through a helper machine beside Plex, in that machine's own
config folder). To put back the tracks Reprise wrote, stop Plex and run, in the container that has the record:

```bash
docker exec -it reprise python3 -m media_preview_generator.loudness.undo \
  --db "/plex/Plug-in Support/Databases/com.plexapp.plugins.library.db" --log /config/loudness-writes.jsonl
```

Add `--dry-run` to only count. `--db` must be the same database at the same path as when it was written. A track Plex
has changed since keeps Plex's change. On a Windows helper machine, run `PlexDbNode-debug.exe --undo-loudness` from
`%LOCALAPPDATA%\Programs\MediaPreviewGenerator\PlexDbNode`.

## Emby and Jellyfin

In Settings, **Servers and sources**, **More servers**, add the server with its address and a sign-in. They get preview
pictures only; skips go to Plex. Each server has its libraries, its folder pairs, and **Check**, which lists server
settings that would hide the pictures and can change them.
