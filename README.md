<p align="center">
  <img src="frontend/static/img/logo.png" width="220" alt="Meteocam">
</p>

<h1 align="center">Meteocam</h1>
<p align="center"><em>Self-hosted weather webcam timelapses</em></p>

Meteocam is built primarily for **weather webcams**: point a camera at the
sky, have it capture on a schedule, and it turns the snapshots into timelapse
videos of weather rolling in — unattended, for hours or for years. It runs as
a single Docker container with a built-in web interface. No cloud services, no
accounts, no telemetry: everything stays on your hardware.

Nothing here is weather-specific, though: any camera or image source works the
same way, so the very same setup handles a garden, a 3D printer or a
construction site just as well.

Typical uses:

- A **weather cam** pointed at the sky, capturing every few minutes to show
  clouds, storms and passing fronts
- **Weather radar** images pulled from an HTTP endpoint and compiled into storm
  progression videos
- One photo a day from a security camera to watch a year of seasons change
- A USB webcam on a Raspberry Pi capturing a garden from seed to harvest
- A 3D-print timelapse captured automatically while the printer runs
- Importing photos you already shot and turning them into a timelapse

---

## Screenshots

<sub>A quick look at the interface (demo instance).</sub>

<table>
<tr>
<td width="33%" valign="top"><img src="docs/screenshots/dashboard.jpg" alt="Dashboard"><br><sub><b>Dashboard</b> — live cameras, storage and recent activity</sub></td>
<td width="33%" valign="top"><img src="docs/screenshots/wall.jpg" alt="Camera Wall"><br><sub><b>Camera Wall</b> — every camera on one screen</sub></td>
<td width="33%" valign="top"><img src="docs/screenshots/jobs.jpg" alt="Jobs"><br><sub><b>Jobs</b> — schedules, sources and tags</sub></td>
</tr>
<tr>
<td width="33%" valign="top"><img src="docs/screenshots/job-detail.jpg" alt="Job detail"><br><sub><b>Job detail</b> — source, schedule, overlay and upload</sub></td>
<td width="33%" valign="top"><img src="docs/screenshots/captures.jpg" alt="Captures"><br><sub><b>Captures</b> — gallery, calendar and filtering</sub></td>
<td width="33%" valign="top"><img src="docs/screenshots/timelapses.jpg" alt="Timelapses"><br><sub><b>Timelapses</b> — built videos</sub></td>
</tr>
<tr>
<td width="33%" valign="top"><img src="docs/screenshots/settings.jpg" alt="Settings"><br><sub><b>Settings</b> — themes, units, notifications and security</sub></td>
<td width="33%"></td>
<td width="33%"></td>
</tr>
</table>

---

## Table of Contents

- [Screenshots](#screenshots)
- [Features](#features)
- [Requirements](#requirements)
- [Installation](#installation)
  - [Quick Start](#quick-start)
  - [Docker Compose Configuration](#docker-compose-configuration)
  - [Volumes](#volumes)
  - [Environment Variables](#environment-variables)
  - [Resource Limits](#resource-limits)
  - [First Sign-In](#first-sign-in)
  - [Updating](#updating)
- [Capture Sources](#capture-sources)
- [Scheduling Guides](#scheduling-guides)
- [Automated Builds and Snapshot Retention](#automated-builds-and-snapshot-retention)
- [Text Overlay and Template Variables](#text-overlay-and-template-variables)
- [Uploading to YouTube](#uploading-to-youtube)
- [Live Cameras and Snapshot URLs](#live-cameras-and-snapshot-urls)
  - [Camera Wall](#camera-wall)
  - [YouTube bot check](#youtube-bot-check)
- [Importing and Exporting](#importing-and-exporting)
- [Webhooks and ntfy](#webhooks-and-ntfy)
- [Security and Privacy](#security-and-privacy)
- [Data, Storage and Backup](#data-storage-and-backup)
- [API](#api)
- [Development](#development)
- [Troubleshooting](#troubleshooting)
- [Technology Stack](#technology-stack)
- [AI-Assisted Development](#ai-assisted-development)
- [Credits](#credits)
- [License](#license)

---

## Features

### Capture

- Schedule captures from **0.1 seconds** up to hours, with optional daily time
  windows and start/end dates (intervals shorter than a capture actually takes
  simply run captures back-to-back)
- **Daylight-only capture**: give the job a location and let the schedule
  follow sunrise/sunset instead of fixed hours — no black night frames, and the
  window shifts with the seasons automatically
- **Weather data in overlays**: current conditions from Open-Meteo (free, no
  API key) - temperature, feels-like, humidity, dew point, wind, gusts,
  pressure, cloud cover, estimated cloud base, precipitation, UV and
  visibility, stored with every snapshot so videos show the weather *at capture
  time*. Units follow **Settings > Weather Units** (metric or imperial)
- **Sunrise/sunset quality forecasts**: optional [Sunsethue](https://sunsethue.com/dev-api)
  sunset/sunrise quality, cloud cover and label overlay variables (bring your
  own API key), stored with each snapshot like the weather
- Supports **RTSP/RTSPS** streams, **HTTP/HTTPS** image endpoints, local
  **USB / Raspberry Pi cameras**, and **YouTube live streams** (public or
  unlisted, resolved with the bundled `yt-dlp`)
- **Static-image detection** — HTTP snapshot URLs that update on a schedule are
  auto-detected (or chosen manually), and a snapshot is stored only when the
  remote image actually changes, so identical frames are never saved twice
- Per-job capture quality, resolution (native or preset sizes) and file naming
  patterns with template variables
- Consecutive-failure tracking with warning/recovery notifications

### Video Building

- Build timelapse videos from any capture range with adjustable framerate and
  quality — always rendered in the captures' **native resolution**, so the
  video keeps the camera's aspect ratio and is never stretched
- Text overlay with dynamic per-frame variables (job name, timestamp, frame
  counter, …), 9-position placement and a live preview
- Optional **logo watermark** (the bundled Meteocam logo) with position, size
  and opacity — rendered wherever the overlay is
- Per-job overlay **render target**: burn the overlay during the video build
  (default), burn it directly into the snapshots, or keep both variants of
  every capture and every video
- **Target video length**: ask for "a 60-second video" and the framerate is
  computed per build instead of set by hand
- **Estimated build time** in the manual Build Timelapse dialog: predicts how
  long the render will take from the frame count, native resolution, encoder,
  quality and overlay settings, and calibrates itself against recent completed
  builds on the same server
- **Hardware-accelerated encoding** — NVENC, Intel Quick Sync, VAAPI or V4L2,
  each probed with a real test encode at runtime, with automatic fallback to
  software x264
- **Trim and speed up finished timelapses**: create a new clip from any
  completed video with a chosen start/end range and playback speed
  (0.25x-8x), quality/encoder and tags; optionally delete the original after
  the edit succeeds
- **Merge finished timelapses**: select two or more videos, reorder them and
  join them into one. Clips with different resolutions or frame rates are
  fitted (letterboxed, never stretched) to the first clip's frame and
  normalised to its FPS; sources are kept unless you ask to delete them
- Edited and merged videos render in the background with progress, stall
  detection and cancel support, and carry an **Edited** or **Merged** badge
- Automated builds on an interval or pinned to a specific time of day
  (e.g. every night at 23:15)
- Optional **YouTube auto-upload** — publish each finished auto-build to your
  own channel (see [Uploading to YouTube](#uploading-to-youtube))
- Automatic snapshot retention — delete captures older than a set number of
  days to bound disk usage, with favourites and pending build frames protected
- **WebP thumbnails** for both captures and timelapses — every finished,
  edited, merged or imported timelapse gets a thumbnail automatically chosen
  from its most interesting moment (scored by colourfulness, contrast,
  brightness and visual change across the timeline, with a middle-frame
  fallback when analysis is unavailable); legacy JPEG thumbnails are upgraded
  to WebP on startup
- GIF export with loop/single-play options
- Background processing with real-time progress tracking and stall detection;
  missing snapshot files are skipped (and reported), and an output that comes
  out shorter than the requested frames is marked failed instead of being
  silently truncated

### Organization

- Tags, favourites, filtering, bulk actions (delete / favourite) and
  side-by-side capture comparison
- A **calendar view** of captures with per-day counts — spot recording gaps at
  a glance and click a day to filter the gallery
- Pin up to 3 jobs to the dashboard to see their latest snapshot at a glance
- **Camera Wall** at `/wall`: every camera's newest snapshot on one screen,
  chosen per user account, auto-refreshing as new frames arrive and sized to
  fill the viewport without cropping or stretching — built for a TV or kiosk
- Every job has a stable live snapshot URL (`/<job-slug>`) that serves its
  newest capture as a plain JPEG — embeddable in any page
- Import/export jobs as archives (ZIP, TAR, GZ, RAR, 7Z) with full metadata
  preservation
- Storage dashboard with per-job usage breakdowns and an event log
- **Storage guard**: pause capturing when free disk space drops below a
  threshold, plus per-job **storage quotas** (MB) that trim the oldest
  snapshots automatically when a job outgrows its limit
- **Backup & restore** of the database and uploaded watermarks straight from
  the Settings page
- Notifications via **webhook** (Home Assistant-compatible payloads) and
  **ntfy** (ntfy.sh or self-hosted), including a **stale-camera alert** when an
  active job stops producing snapshots

### Interface

- Password-protected web UI with dark/light mode and six theme presets
- Fullscreen **Camera Wall** for monitors and TVs
- Installable as a Progressive Web App (PWA) on mobile and desktop
- REST API with built-in Swagger UI at `/docs`

### Security

- Web login backed by server-side sessions (opaque HttpOnly cookie; the
  database stores only a hash of each token)
- **User accounts with roles** — `admin` can do everything, `viewer` is
  read-only — managed under **Settings → Security**; the last administrator
  can't be deleted or demoted
- API key for external integrations and scripts
- Login rate limiting and cross-origin (CSRF) protection on state changes

---

## Requirements

- A host with **Docker Engine and the `docker compose` plugin** (Compose v2)
- Port **8080** reachable from your browser
- `linux/amd64` or `linux/arm64`
- On Windows/macOS, run Docker Desktop with the **WSL2 backend** and keep the
  repository and data inside the WSL2 filesystem — the same setup works on
  plain Linux

No external services, database server, or build toolchain are required — the
image contains everything at runtime.

---

## Installation

### Quick Start

```bash
# 1. Get the code
git clone https://github.com/emfa-cz/meteocam.git
cd meteocam

# 2. Create the data directories used by the compose file
mkdir -p captures timelapses data

# 3. Build the image and start the container
docker compose up -d --build
```

Open `http://your-host:8080` in a browser and sign in (see
[First Sign-In](#first-sign-in)).

To watch the startup output — including the generated initial password — use:

```bash
docker compose logs -f meteocam
```

**Alternative: plain docker run** (without Compose)

```bash
docker build -t meteocam .

docker run -d --name meteocam \
  --restart unless-stopped \
  -p 8080:8080 \
  -e TZ=Europe/Prague \
  -e PUID=1000 -e PGID=1000 \
  -v "$PWD/captures:/captures" \
  -v "$PWD/timelapses:/timelapses" \
  -v "$PWD/data:/app/data" \
  meteocam
```

### Docker Compose Configuration

The repository ships a ready-to-use `docker-compose.yml`:

```yaml
services:
  meteocam:
    build: .
    container_name: meteocam
    environment:
      - PUID=1000
      - PGID=1000
      - TZ=Etc/UTC
    ports:
      - "8080:8080"
    volumes:
      - ./data:/app/data
      - ./captures:/captures
      - ./timelapses:/timelapses
      # - ./imports:/imports  # Optional: enable server-path imports
    deploy:
      resources:
        limits:
          cpus: '2'    # Limit to 2 CPU cores, adjust as needed
          memory: 2G   # Limit to 2GB RAM, adjust as needed
    cap_drop:
      - ALL
    cap_add:
      - CHOWN
      - SETUID
      - SETGID
    security_opt:
      - no-new-privileges:true
    restart: unless-stopped
    healthcheck:
      test: ["CMD", "curl", "-f", "http://localhost:8080/health"]
      interval: 30s
      timeout: 10s
      retries: 3
      start_period: 40s
```

- To expose Meteocam on a different host port, change the left side of the
  mapping (`"9000:8080"`); the container itself always listens on `8080`.
- `PUID`/`PGID` control who owns the files Meteocam writes. Set them to your
  host user's IDs (`id -u` / `id -g`) so captures and videos are easy to work
  with outside the container. Default `0` runs as root.
- On SELinux systems (Fedora/RHEL) append `:z` to the volume mounts (as the
  repository's own compose file does) so the container may label the files.

### Volumes

| Container Path | Purpose |
|----------------|---------|
| `/captures` | Captured images, organized in a per-job/year/month/day/hour hierarchy |
| `/timelapses` | Built timelapse videos and thumbnails |
| `/app/data` | SQLite database and application settings — back this up |
| `/imports` | Optional server-side directory for bulk imports |

### Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `PUID` | `0` | User ID the app runs as. Set to match your host user for sane file ownership. |
| `PGID` | `0` | Group ID, same idea as `PUID`. |
| `TZ` | *(host timezone)* | Timezone for scheduling and timestamps. Use a valid tz identifier, e.g. `Europe/Prague`. When unset the host's local timezone is used; the Docker image defaults to `Etc/UTC`. Strongly recommended. |
| `LOG_LEVEL` | `INFO` | Logging verbosity: `DEBUG`, `INFO`, `WARNING` or `ERROR`. |
| `FFMPEG_TIMEOUT` | `10` | Timeout in seconds for a single ffmpeg frame capture. |
| `YOUTUBE_RESOLVE_TIMEOUT` | `60` | Timeout in seconds for `yt-dlp` to resolve a YouTube live page into a playable stream URL (YouTube sources only). |
| `YOUTUBE_COOKIES_FILE` | `/app/data/youtube-cookies.txt` | Netscape-format `cookies.txt` used by `yt-dlp` to pass YouTube's "Sign in to confirm you're not a bot" check (YouTube sources only). The Settings page writes the same file. |
| `YOUTUBE_COOKIES_FROM_BROWSER` | *(empty)* | Read cookies straight from a local browser profile instead, e.g. `firefox` or `chrome:Default` (useful outside Docker; takes precedence over `YOUTUBE_COOKIES_FILE`). |
| `YOUTUBE_EXTRACTOR_ARGS` | *(empty)* | Extra `yt-dlp` extractor arguments, e.g. `youtube:player_client=default,mweb`. Leave empty unless a specific YouTube client is needed from your IP. |
| `VIDEO_BUILD_STALL_TIMEOUT` | `120` | Kill a video build if ffmpeg produces no output for this many seconds (detects a hung build, not total build duration). |
| `CAPTURE_MAX_WORKERS` | `8` | How many captures may run at once. Keep it at least as high as your camera count so a slow source can't starve the others. |
| `DATABASE_BUSY_TIMEOUT` | `30` | Seconds a database write may wait for SQLite's write lock before failing. Raise it if captures fail with "database is locked" while builds run. |
| `VERSION_CHECK` | `true` | Set to `false` to disable the outbound GitHub release check made when the Settings page loads. |
| `ADMIN_PASSWORD` | *(generated)* | Web-interface password. When set, it is applied on every start — also the recovery path if you forget the password. When unset, a random password is generated once and printed to the container log. |
| `SESSION_MAX_AGE_DAYS` | `30` | How many days a browser stays signed in before the password is required again. |

### Resource Limits

The default compose file caps the container at 2 GB of RAM via
`deploy.resources.limits` and leaves the CPU limit unset (a container with no
`cpus` limit uses as many cores as the host gives it; the Linux scheduler
shares them with the OS, so an encode cannot take the machine down). Video
encoding is the most memory-hungry operation — raise the memory limit if you
build large or frequent videos. Leave at least 1–1.5 GB of the host's RAM for
the OS and Docker itself:

```yaml
    deploy:
      resources:
        limits:
          memory: 6G   # ~host RAM minus 1-1.5 GB
```

For a machine-specific setup (different volumes, timezone, a bigger memory
limit), put the overrides in a `docker-compose.override.yml` next to the main
file. Compose merges it automatically and it is git-ignored, so `git pull`
never conflicts with it:

```yaml
services:
  meteocam:
    environment:
      - TZ=Europe/Prague
    volumes:
      - /mnt/nas/captures:/captures:z
      - /mnt/nas/timelapses:/timelapses:z
    deploy:
      resources:
        limits:
          memory: 12G
```

Check the merged result with `docker compose config` before starting;
`docker inspect meteocam --format '{{.HostConfig.Memory}} {{.HostConfig.NanoCpus}}'`
confirms the applied limits (`NanoCpus=0` means no CPU limit).

**Note:** `deploy.resources.limits` is honoured outside of Swarm mode by the
Compose v2 CLI (`docker compose`). The legacy standalone `docker-compose` v1
ignores the block unless run with `--compatibility`. Run
`docker compose version` to confirm which one you have.

### First Sign-In

On first start Meteocam creates its database, generates an API key, and makes
sure an admin account exists:

- **`ADMIN_PASSWORD` set** → that is the `admin` account's password.
- **Not set** → an existing pre-accounts password is migrated to the `admin`
  account when present; otherwise a random password is generated once and
  printed to the container log:

  ```
  Meteocam: no admin password was configured.
  Generated initial password: xxxxxxxxxxxxxxxxxxxx
  ```

  Retrieve it with:

  ```bash
  docker compose logs meteocam | grep -i "generated initial password"
  ```

Sign in as **admin** with it, then change the password under
**Settings → Security**. Changing the password signs out every other browser
session. Additional `admin` or read-only `viewer` accounts are managed in the
same place; the last administrator can never be deleted or demoted.

The **API key** used by external tools lives on the same Settings page.

### Updating

```bash
cd meteocam
git pull
docker compose up -d --build
```

Static assets are served with revalidation, so a normal page reload picks up
the new frontend; if the UI ever looks stale after an update, do a hard
refresh (**Ctrl/Cmd + Shift + R**).

---

## Capture Sources

### Network Streams (RTSP / HTTP)

The most common setup — any camera or image endpoint reachable over your
network:

```
rtsp://192.168.1.100:554/stream1
rtsps://10.0.10.1:7441/your-stream-token
http://192.168.1.50:8080/snapshot.jpg
https://radar.weather.gov/ridge/standard/CONUS_0.gif
```

RTSP is used by most security cameras and NVRs; HTTP/HTTPS works for image
endpoints, webcam snapshots, weather maps, or any URL that returns an image.
When creating a job, use the **Test URL** button to verify the source is
reachable and preview what will be captured.

#### Static Images (snapshots that update on a schedule)

Some HTTP endpoints are not a live stream but a single image that a remote
server replaces periodically (a webcam snapshot URL, a weather map, …). For
those, Meteocam can store a snapshot **only when the remote image actually
changes**, instead of saving an identical frame on every interval.

Set **HTTP Source** to:

- **Auto-detect** (default) — the server is probed once and the result is
  remembered. A `multipart/x-mixed-replace` or `video/*` response is treated
  as a live stream; an `image/*` response (or a body that begins with a known
  image signature) as a static image.
- **Live stream** — always capture one frame per interval (the original
  behaviour), for MJPEG/HTTP video sources.
- **Static image** — force change detection for a source the auto-probe
  misidentified.

With a static image, the job's **Capture Interval** becomes the
**change-check interval**: Meteocam fetches the URL on that cadence and stores
a snapshot whenever the bytes differ from the last one. Conditional HTTP
requests (`ETag` / `Last-Modified`) are used first; when a server has no
validators the downloaded body is compared by SHA-256 hash, so an unchanged
image is never saved twice. A manual capture always stores a snapshot, even if
the image is unchanged.

Because detection happens on a poll, there is no push notification: a snapshot
appears at most about **1.5× the check interval** after the remote update
(the scheduler wakes up on a cadence of half the interval). To follow an image
that changes every 10 minutes within ~10 s, set the Capture Interval to ~5 s.
This assumes the remote server actually changes the bytes (or its validators)
on each update; a check interval much longer than the remote update cadence can
miss intermediate frames or drift.

### YouTube Live Streams

Paste a YouTube watch/live URL (`https://www.youtube.com/watch?v=…`,
`https://www.youtube.com/live/…` or `https://youtu.be/…`) and choose it as the
source. Meteocam resolves the page to the current playable manifest with the
bundled `yt-dlp`, then captures one frame with ffmpeg — every interval gets a
freshly resolved URL, because YouTube's media URLs expire and can move between
CDNs. **Test URL** in the job editor verifies the stream and previews a frame.

Requirements and limits:

- The stream must be **public or unlisted** and currently live (or a normal
  public video). Private, members-only and age-restricted streams need a
  signed-in YouTube session — see [YouTube bot check](#youtube-bot-check)
  below.
- The container needs outbound **HTTPS access to YouTube**; no API key or
  account is required for public streams.
- Resolution takes a few seconds, so avoid very short capture intervals (a few
  seconds) unless the job can comfortably run captures back to back.
- `YOUTUBE_RESOLVE_TIMEOUT` (default `60` seconds) bounds each `yt-dlp`
  attempt (only a “no formats” failure is retried); a normal capture timeout
  still applies to the ffmpeg frame grab.
- `yt-dlp` ships pinned in the image. YouTube changes its site regularly; if a
  stream stops resolving, rebuild with a newer `yt-dlp` release
  (`docker compose up -d --build` after bumping `requirements.in`).
- Signed-in cookies can hide live formats — see
  [live formats and cookies](#live-formats-and-cookies).

#### YouTube bot check

YouTube increasingly answers requests from servers (and VPNs/datacenter IPs)
with **“Sign in to confirm you're not a bot”**. Captures then fail with a
YouTube error even though the URL is correct and the stream is public. That
check can only be answered with cookies from a signed-in browser:

1. In a desktop browser, sign in to **youtube.com** (use an account you don't
   mind the container using; a throwaway Google account works).
2. Export the site's cookies in **Netscape `cookies.txt` format** — for
   example with the *Get cookies.txt LOCALLY* extension — while on youtube.com.
3. In Meteocam open **Settings → YouTube Live Streams**, paste the whole file
   (including the `# Netscape HTTP Cookie File` header) and click **Save
   Cookies**. The status line shows how many YouTube/Google cookies were
   stored and whether a login session was found.

The file is stored at `/app/data/youtube-cookies.txt` (inside the persistent
`data` volume) with mode `0600`. Instead of using the Settings page you can
mount your own file and point `YOUTUBE_COOKIES_FILE` at it.

Cookies are **not permanent**: Google expires the session after some weeks (or
when you sign out everywhere). When captures start failing again, sign in to
YouTube once more and upload a fresh export. Each capture resolution hands
`yt-dlp` a private temporary copy of the file, so overlapping captures cannot
corrupt it; cookies that `yt-dlp` refreshed during the run are written back
automatically (unless you saved a new export in the meantime), which keeps the
session rotating instead of freezing. The cookies are never sent anywhere
except to YouTube.

#### Live formats and cookies

On live streams the cookie-capable YouTube clients sometimes stop returning the
HLS manifests ffmpeg needs, and `yt-dlp` fails with **“No video formats
found”** even though the stream is live. Meteocam therefore resolves in three
steps: the configured attempt (with cookies), then the `web_embedded` player
client, which accepts cookies and still exposes manifests, and finally the same
page without cookies. Only this “no formats” error triggers the retries; an
offline, private or deleted stream is reported immediately. If all three fail,
the job error suggests uploading a fresh `cookies.txt` or removing the stored
cookies.

### Local Cameras

USB webcams and Raspberry Pi camera modules work too — the device must be
passed through to the container.

**Step 1: Identify the device on your host**

```bash
ls /dev/video*
v4l2-ctl --list-devices   # requires v4l-utils
```

Cameras often register multiple `/dev/video*` entries; use the one associated
with "Video Capture" (usually the lowest number for that camera).

**Step 2: Ensure the host user has video group access**

```bash
sudo usermod -aG video $USER
# log out and back in for the change to take effect
```

Meteocam's entrypoint adds the container user to the `video` group
automatically, but the **host user** needs device access for Docker to pass
it through.

**Step 3: Pass the device into Docker**

```yaml
services:
  meteocam:
    # ... existing config ...
    devices:
      - /dev/video0:/dev/video0
    # Raspberry Pi CSI cameras additionally need, depending on model/OS:
    # - /dev/vchiq:/dev/vchiq
```

For Raspberry Pi CSI cameras Meteocam uses `rpicam-apps`. On a typical Pi 4/5
running Raspberry Pi OS, mount the shared libraries as well:

```yaml
    volumes:
      # ... standard volumes ...
      - /usr/lib/aarch64-linux-gnu/libcamera:/usr/lib/aarch64-linux-gnu/libcamera:ro
      - /usr/lib/aarch64-linux-gnu/rpicam-apps:/usr/lib/aarch64-linux-gnu/rpicam-apps:ro
```

Verify on the host before touching Docker:

```bash
rpicam-hello --list-cameras
rpicam-still -o test.jpg
ldd $(which rpicam-still)   # find required shared libraries
```

**Step 4: Create the job**

In the web interface choose **Local Device** as the source type — available
devices are listed automatically. Test the capture, then save.

---

## Scheduling Guides

### Short-Term Capture (Hours to Days)

Ideal for 3D prints, construction progress within a day, or weather events.

- **Interval:** 0.1–30 seconds
- **Time window:** disabled (capture continuously)
- **Example:** every 10 seconds for 8 hours ≈ 96 seconds of video at 30 FPS

### Long-Term Capture (Weeks to Months)

Ideal for garden growth, construction projects, or seasonal changes.

- **Interval:** 5–60 minutes
- **Time window:** optional, but useful to keep lighting consistent
- **Example:** every 15 minutes from sunrise to sunset for 3 months, with
  weekly auto-builds to track progress without manual work

### Daily Snapshot Over Time (Months to Years)

Ideal for yearly comparisons and long-duration monitoring.

- **Interval:** 60 seconds (used together with a window)
- **Time window:** set start and end to the same time (e.g. `12:00` to
  `12:00`) to capture once per day at that time
- **Example:** one photo at noon every day for a year — 365 frames at 10 FPS
  is a 36-second video of the whole year

### Tips

- For outdoor captures, prefer **Daylight Only** on the job (needs a
  location): the capture window follows sunrise/sunset through the year
  automatically, so no dark night frames get recorded.
- Lower intervals generate much more data — a 5-second interval at 1080p can
  produce several GB per day. See
  [snapshot retention](#automated-builds-and-snapshot-retention).
- Set `TZ` to your local timezone so scheduling and timestamps are intuitive.

---

## Automated Builds and Snapshot Retention

Both features are per-job and designed to keep long-running jobs hands-off.
Automatic videos are named after the local calendar day of their captures, not
the render time: `Job_auto_20261210` for one day, or an inclusive range such as
`Job_auto_20261209-20261210` when the selected captures span multiple days.

### Build at a Specific Time

By default auto-build runs on an interval (every *N* hours since the last
build), which drifts with build duration and downtime. Setting **Build at a
Specific Time** (e.g. `23:15`) switches the job to a wall-clock schedule:

- The build time is interpreted in your configured `TZ`
- Exactly one build per local calendar day, even across restarts
- Each build covers exactly the preceding scheduled day (for `00:00`, that is
  the previous midnight through the current one), regardless of how many
  seconds late the scheduler starts; a capture exactly on a boundary belongs
  to the earlier video
- **Next Auto-Build** in the job sidebar shows the upcoming build moment
- Clearing the time reverts the job to interval-based builds

Auto-builds render **one at a time**. When several jobs are due together they
queue, and each build keeps the capture window it was due for — waiting behind
another render (e.g. a midnight build starting at 03:00) never shifts it to
newer snapshots.

A daily build shortly after your capture window closes is a good default.

### Snapshot Retention

**Auto-Delete Snapshots After** sets a per-job retention window in days
(`3`, `7`, `30`, …; `0` keeps everything):

- A sweep runs once a day and deletes expired snapshots, their thumbnails and
  their database records, then updates the job's storage totals
- Favourites are **never** auto-deleted — a favourite is an explicit
  "keep this one"
- Snapshots still needed by a pending auto-build are protected. A nightly
  auto-build does **not** block the sweep (the frames it renders are newer
  than the cutoff); a manual build of an older range does, so a render can't
  lose its input frames. A sweep that had to skip a job is retried shortly
  instead of waiting until the next day
- **Run Cleanup Now** in the job detail runs the sweep immediately; the API
  exposes `GET /api/jobs/{id}/retention` and
  `POST /api/jobs/{id}/retention/purge`

Retention removes only snapshots, never built videos. Pick a window
comfortably longer than your longest manual build range, otherwise a "full
history" build will find missing frames.

A per-job **storage quota** (MB, `0` = unlimited) is the size-based twin of
the retention window: when a job exceeds it, the oldest non-favourite
snapshots are trimmed until it fits (frames a pending auto-build still needs
stay protected) and a `quota_cleanup` notification is sent.

### Storage Guard

**Settings → Storage Guard** pauses capturing and automatic builds when free
space on the captures volume drops below a configured minimum (in GB, `0` =
off). Retention and quota cleanups keep running while paused so space gets
freed, a `storage_low` notification is sent once per low-space episode, and
capturing resumes automatically when there is room again.

---

## Text Overlay and Template Variables

Template variables can be used in two places: **capture naming patterns**
(file names of saved images) and **text overlays** (burned-in text on
timelapse frames or snapshots). Variables are wrapped in curly braces and
resolved at capture/build time.

| Variable | Description | Example | Context |
|---|---|---|---|
| `{job_name}` | Name of the capture job | `MyJob` | Both |
| `{count}` | Zero-padded capture count | `000001` | Naming |
| `{timestamp}` | Compact datetime (YYYYmmdd_HHMMSS) | `20260319_231400` | Both |
| `{date}` | Date (YYYY-MM-DD) | `2026-03-19` | Both |
| `{time}` | Time (HH:MM:SS) | `23:14:00` | Overlay |
| `{datetime}` | Full date and time | `2026-03-19 23:14:00` | Overlay |
| `{year}` | Four-digit year | `2026` | Both |
| `{month}` | Month, zero-padded | `03` | Both |
| `{full_month}` | Full month name | `March` | Both |
| `{day}` | Day of month, zero-padded | `19` | Both |
| `{hour}` | Hour, 24-hour (00-23) | `23` | Both |
| `{minute}` | Minute (00-59) | `14` | Both |
| `{second}` | Second (00-59) | `00` | Both |
| `{frame}` | Current frame number | `1` | Overlay |
| `{total_frames}` | Total number of frames | `500` | Overlay |
| `{sunrise}` | Sunrise time (HH:MM) — needs a job location | `04:52` | Overlay |
| `{sunset}` | Sunset time (HH:MM) — needs a job location | `21:15` | Overlay |
| `{temp}` | Temperature — needs a job location | `12.3°C` | Overlay |
| `{feels_like}` | Apparent ("feels like") temperature | `10.2°C` | Overlay |
| `{humidity}` | Relative humidity | `78%` | Overlay |
| `{dew_point}` | Dew point temperature | `8.1°C` | Overlay |
| `{wind}` | Wind speed | `15 km/h` | Overlay |
| `{gusts}` | Wind gusts | `28 km/h` | Overlay |
| `{wind_dir}` | Wind direction (compass point) | `SW` | Overlay |
| `{pressure}` | Surface pressure | `1013 hPa` | Overlay |
| `{pressure_msl}` | Sea-level pressure | `1015 hPa` | Overlay |
| `{conditions}` | Weather conditions text | `Partly cloudy` | Overlay |
| `{clouds}` | Cloud cover | `45%` | Overlay |
| `{cloud_base}` | Estimated cloud base above ground | `525 m` | Overlay |
| `{precip}` | Precipitation | `0.2 mm` | Overlay |
| `{uv}` | UV index | `3.4` | Overlay |
| `{visibility}` | Visibility | `10.0 km` | Overlay |
| `{sunset_quality}` | Sunsethue sunset quality — needs a location and API key | `78%` | Overlay |
| `{sunset_quality_text}` | Sunsethue sunset quality label | `Good` | Overlay |
| `{sunset_cloud_cover}` | Sunsethue sunset cloud cover | `20%` | Overlay |
| `{sunrise_quality}` | Sunsethue sunrise quality — needs a location and API key | `45%` | Overlay |
| `{sunrise_quality_text}` | Sunsethue sunrise quality label | `Fair` | Overlay |
| `{sunrise_cloud_cover}` | Sunsethue sunrise cloud cover | `32%` | Overlay |

Naming patterns are validated against filesystem-unsafe characters
(`< > : " / \ | ? *`). Use `{hour}{minute}{second}` for a filesystem-safe time
format — `{time}` and `{datetime}` are overlay-only because they contain
colons and spaces.

### Naming Pattern Examples

Configure the default in **Settings → Default Naming Pattern**, or per-job
when creating a job:

- **Default:** `{job_name}_{count}_{timestamp}` → `MyJob_000001_20260319_231400.jpg`
- **Date parts:** `{job_name}_{year}-{month}-{day}_{count}` → `MyJob_2026-03-19_000001.jpg`
- **Month name:** `{job_name}_{full_month}_{count}` → `MyJob_March_000001.jpg`
- **Custom time:** `{job_name}_{count}_{hour}{minute}{second}` → `MyJob_000001_231400.jpg`

### Text Overlay Render Targets

A job's overlay has a **render target**:

- **Timelapse build** *(default)* — the overlay is burned into the video
  while it renders; snapshots stay clean.
- **Snapshots** — the overlay is burned into every captured image (thumbnails
  included); video builds use those images as-is.
- **Both** — every capture is kept twice (clean plus an overlaid
  `..._overlay.jpg` twin) and every build produces two videos, with and
  without the overlay.

The overlay editor is a WYSIWYG stage: add any number of text elements
(multi-line text is supported — Enter adds a new line), give each its own
font, size, colors and background, and drag it where you want it — positions
are stored in percent, so they fit any image size, and sizes are percent of
the image height with optional decimals. The optional **watermark** works the
same way: use the bundled Meteocam logo or upload your own image, then drag it
into place. The job editor previews everything on the job's latest capture
(or, for a brand-new job, on a frame fetched from the stream URL), using the
job's real name for `{job_name}`.

By default a text box hugs its content, so a variable that changes length
between frames (for example `{wind_dir}` going from `NW` to `NNW`) resizes
the box and can shift it. Enable **Fixed width** on an element to lock its
box to a percentage of the image width and choose left, center or right
alignment for the text inside it. The box then keeps the same size and
position on every frame; if a value is too long for the box, the font shrinks
on that frame so the text never spills out.

The weather and sunrise/sunset variables need a **job location** (latitude and
longitude — the job editor can search for a city by name). Conditions come
from Open-Meteo and are stored with each snapshot, so overlays show the
weather at that moment. Enable **Daylight Only** on the job to replace a fixed
time window with the actual sunrise/sunset for that location.

The weather unit system is set in **Settings > Weather Units**: metric (`°C`,
`km/h`, `mm`, `hPa`, `km`, `m`) or imperial (`°F`, `mph`, `in`, `inHg`, `mi`,
`ft`). Open-Meteo converts temperature, wind and precipitation; pressure and
visibility are converted locally. `{cloud_base}` is estimated locally from the
temperature/dew-point spread (125 m per °C) and is most representative of
convective clouds, not an observed ceiling for every cloud type. Units are
recorded with each snapshot, so changing the setting later never relabels older
frames.

### Sunsethue sunrise/sunset forecasts

The `{sunrise_quality}`, `{sunrise_quality_text}`, `{sunrise_cloud_cover}` and
`{sunset_*}` variables show [Sunsethue](https://sunsethue.com/dev-api)
sunrise/sunset quality forecasts (a 0–100% score, its label and the cloud
cover) for the job's location. They need a **job location** plus a **Sunsethue
API key**, which you paste into **Settings → Sunsethue Forecasts** (create one
in the Sunsethue developer portal; the free tier is plenty for personal use).
Like the weather variables, the forecast is fetched at capture time and stored
with each snapshot, so videos show what was predicted for that day's light.
Leaving the key empty disables the feature and none of these lookups run.

Examples:

- **Date stamp:** `{job_name} - {date} {time}` → `MyJob - 2026-03-19 23:14:00`
- **Frame counter:** `Frame {frame} of {total_frames}` → `Frame 1 of 500`
- **Compact:** `{month}/{day} {hour}:{minute}` → `03/19 23:14`
- **Month name:** `{full_month} {day}, {year}` → `March 19, 2026`
- **Tonight's sunset:** `Sunset {sunset_quality} — {sunset_quality_text}` → `Sunset 78% — Good`
- **Clouds at sunrise:** `Sunrise clouds {sunrise_cloud_cover}` → `Sunrise clouds 32%`

---

## Uploading to YouTube

Meteocam can publish finished timelapse videos straight to your own YouTube
channel. There are two ways to trigger an upload:

- **Automatically** — enable **Upload Auto-Builds to YouTube** on a job and
  every completed auto-build is uploaded (only the primary variant is uploaded
  when the job's overlay render target is *both*).
- **Manually** — open any completed video and click **Upload to YouTube**, or
  retry a failed upload from the same page.

Uploads run on their own serial queue in the background, so YouTube and network
delays never hold up subsequent builds. Progress and the resulting link (or the
error) are shown on the video's detail page, logged in the in-app event log, and
reported through the `youtube_upload_completed` / `youtube_upload_failed`
notifications.

### YouTube setup (one-time)

The YouTube Data API **cannot upload with a plain API key** — uploading requires
an OAuth 2.0 client and a long-lived **refresh token**. This one-time setup
takes a few minutes:

1. Open the [Google Cloud Console](https://console.cloud.google.com/) and
   create (or pick) a project.
2. **APIs & Services → Library**, search for **YouTube Data API v3**, and click
   **Enable**.
3. **APIs & Services → OAuth consent screen**: choose **External**, give the app
   a name, add your own Google account under **Test users**, and save.
   **Then publish the app**: back on the OAuth consent screen click
   **Publish app** so the *Publishing status* becomes **In production**.
   This is required for unattended uploads: while the app stays in *Testing*
   mode, Google expires every refresh token after **7 days**, so auto-uploads
   stop working after a week with `invalid_grant: Token has been expired or
   revoked`. You do not need to submit the app for verification — for personal
   use, just click through the "Google hasn't verified this app" warning
   (Advanced → Go to …) during step 5. (Apps with an *Internal* user type for a
   Google Workspace account never expire their tokens either.)
4. **APIs & Services → Credentials → Create credentials → OAuth client ID**:
   - Application type: **Web application**.
   - Under **Authorized redirect URIs**, add
     `https://developers.google.com/oauthplayground`.
   - Copy the **Client ID** and **Client secret**.
   - *(A Desktop app client also works for the token refresh, but it cannot be
     combined with the OAuth Playground below — Playground requires its redirect
     URI to be registered on the client.)*
5. Generate a refresh token for the scope
   `https://www.googleapis.com/auth/youtube`. The quickest way is Google's own
   [OAuth 2.0 Playground](https://developers.google.com/oauthplayground/):
   - Click the gear icon and tick **Use your own OAuth credentials**, then paste
     the client ID and secret. This is essential: without it, Playground issues
     the refresh token for its own client and Meteocam gets HTTP 401
     `invalid_client` when it tries to refresh it.
   - In the scope list, select **YouTube Data API v3 →
     `https://www.googleapis.com/auth/youtube`**, click **Authorize APIs** and
     sign in with the channel's Google account.
   - Click **Exchange authorization code for tokens** and copy the
     **Refresh token**.
6. In Meteocam, open **Settings → YouTube Upload**, paste the **Client ID**,
   **Client secret** and **Refresh token**, and click **Test Connection**. A
   successful test reports the connected channel's name. Then **Save**.

The refresh token is long-lived once the OAuth app is **In production**, but
Google invalidates it if you revoke access, leave the app in *Testing* mode
(tokens then expire after 7 days), or leave the app unused for long periods
(roughly 6 months). If uploads start failing with `invalid_grant: Token has been
expired or revoked`, make sure the app is published (step 3), then repeat step
5 and paste the new refresh token. An HTTP 401
`invalid_client` ("The provided client secret is invalid") means the client
secret was rotated or copied incorrectly: reset the secret in Google Cloud
Console, download the new credentials, and register the same client pair in
Meteocam. An HTTP 401 `unauthorized_client` ("Unauthorized") means the client
ID/secret are valid but the refresh token was issued for a different OAuth
client — most often because OAuth Playground was used without **Use your own
OAuth credentials**; generate a new refresh token with your own credentials.

### Per-job upload settings

Each job has its own **YouTube Upload** section:

- **Title** and **Description** are templates (leave empty for the defaults).
- **Visibility** — `unlisted` (default), `public` or `private`.
- **Category** — the YouTube category ID (`22` People & Blogs, `28` Science &
  Technology, …).
- **Tags** — comma-separated.
- **Playlist ID** — optional; uploads are also added to this playlist. (Find a
  playlist's ID in its URL: `...?list=PLxxxxxxxx`.)
- **Use the timelapse thumbnail as the YouTube thumbnail** and **Made for
  kids**.

### YouTube template variables

YouTube titles and descriptions use their own token set (they may contain
spaces, punctuation and newlines, unlike capture file names). The date tokens
describe the **snapshots**, not the render time, so a build that finishes at
`00:05` for the previous day's captures still says that day:

| Variable | Description | Example |
|---|---|---|
| `{job_name}` | Name of the job | `Sky Cam` |
| `{video_name}` | Meteocam video name | `Sky Cam_auto_20261124` |
| `{video_id}` | Meteocam video ID | `42` |
| `{capture_date}` | Capture date, or a range | `24.11.2026` |
| `{capture_date_iso}` | Capture date, ISO | `2026-11-24` |
| `{capture_date_compact}` | Capture date, compact | `20261124` |
| `{capture_start_date}` / `{capture_end_date}` | First / last capture date | `24.11.2026` |
| `{date}`, `{time}`, `{datetime}` | First capture date/time | `2026-11-24`, `00:05` |
| `{year}`, `{month}`, `{day}`, `{hour}`, `{minute}` | Parts of the first capture time | `2026`, `11`, `24` |
| `{frames}` / `{total_frames}` | Number of frames | `1600` |
| `{duration}` / `{duration_seconds}` | Video length | `0:53` / `53.3` |
| `{resolution}` | Video resolution | `1920x1080` |
| `{fps}` | Video framerate | `30` |

Multi-day builds render a date range (`{capture_date}` → `24.11.2026 - 25.11.2026`).

Default title: `{job_name} - {capture_date}`. Default description:
`Timelapse of {job_name} from {capture_date}.` followed by a frames/duration/
resolution line.

---

## Live Cameras and Snapshot URLs

Every job exposes its **newest snapshot as a plain JPEG** at a stable URL,
and up to **3 jobs** can be pinned to the dashboard.

### Pinning jobs to the dashboard

- Enable **Show on Dashboard** in the job's *Dashboard & Sharing* settings.
  (There is no pin control on the jobs list — an "On Dashboard" badge only
  shows which jobs are pinned.)
- Pinned jobs appear in a **Live Cameras** section on the homepage, shown at
  their natural aspect ratio and refreshed automatically as new snapshots
  arrive
- The API rejects a fourth pin with `409`

### The snapshot URL

Each job gets a URL-safe slug derived from its name at creation, and its
latest snapshot is served from the site root:

```
http://your-host:8080/front-yard
```

Embed it anywhere:

```html
<img src="http://your-host:8080/front-yard" alt="Front Yard">
```

The URL never changes — only the image behind it — so it keeps working
through captures and restarts. The slug is assigned once at creation and
**deliberately not regenerated on rename**, so embeds never break silently.
The current slug is shown as **Snapshot URL** in the job sidebar.

Access rules worth knowing:

- **By default the URL is protected** like the rest of the API. Embedding it
  from another host needs the key:
  `http://your-host:8080/front-yard?api_key=YOUR_KEY`
- Turning on **Public Snapshot URL** in the job's *Dashboard & Sharing*
  settings makes that job's URL readable by anyone who can reach your server —
  what you want for a bare `<img>` embed on a public page. It is off by
  default, so decide per job.
- When opened from the Meteocam web UI itself, the signed-in browser session
  is accepted and no key is needed
- Jobs without snapshots return `404`; slugs never collide with the app's own
  routes (a job named "Storage" becomes `/storage-2`)

### Camera Wall

Open **Wall** in the navigation bar (or go to `/wall`) to show many cameras at
once — all jobs are shown by default, and snapshots refresh automatically as
each job captures a new frame.

- **Choose cameras**: click **Cameras** in the toolbar to tick the cameras to
  display, or use **All** / **None**. The selection is saved to your user account
  on the server, so it is shared across your browsers and devices, and newly
  created jobs join the wall automatically while every camera is selected.
- **Single camera view**: click a camera tile to show just that camera full-view
  on the wall (still refreshing automatically, and it works in fullscreen too).
  Click the camera again, or press `Esc`, to return to all selected cameras.
  Clicking tiles does not toggle this while **Edit layout** is active.
- **No cropping or stretching**: each snapshot keeps its own aspect ratio and
  the layout picks the row arrangement that fills the screen best - preferring
  layouts that span the full width - centred with dark margins only if the
  frames can't fit without shrinking.
- **Custom layouts**: click **Edit layout** to place cameras freely. Drag a tile
  to move it, drag its bottom-right corner handle to resize it, and use the
  arrow keys to nudge the selected tile (`Shift` for bigger steps). Tiles snap
  to a grid and to the stage and neighbouring tile edges; turn snapping off in
  **Display**. The custom arrangement, display options and camera selection are
  stored per user account on the server, so they follow you to another browser
  or device; **Auto layout** resets the layout at any time. Newly selected jobs
  split the largest tile so nothing overlaps; resizing never distorts or crops
  the snapshot - it stays letterboxed inside its tile. Custom layouts scale
  uniformly when the stage changes shape (for example when entering
  fullscreen), so tiles keep their proportions instead of developing gaps.
  Preferences saved by older versions in browser `localStorage` are migrated to
  the account automatically.
- **Display options**: **Display** toggles camera labels and snapping, sets the
  auto-refresh interval (5-60 s), and adjusts the gap used by the automatic
  layout. These options are saved with the rest of the wall preferences on your
  user account, and any signed-in account (including read-only viewers) can
  customize its own wall.
- **TV / kiosk mode**: click **Fullscreen** (or use the browser's F11) for a
  chromeless wall. With the **Fullscreen** button the toolbar auto-hides and
  reappears when you move the mouse or touch the screen; press `Esc` to exit.
  A tile keeps showing the previous frame until its next snapshot has loaded,
  so refreshes do not flicker.

---

## Importing and Exporting

### Importing

Bring in images and videos that weren't captured by Meteocam — photos from a
camera, data from another system, or a previous export. Files enter through
two paths:

- **Browser upload** — drag and drop files or folders, or use the pickers.
  Supports individual images, videos and archive files (ZIP, TAR, GZ, RAR,
  7Z); archives are extracted automatically. Maximum upload size is 25 GB per
  file.
- **Server path import** — mount a host directory to `/imports` and browse it
  from the import dialog; nothing goes over the network.

```yaml
    volumes:
      - ./imports:/imports  # optional, only needed for server-path imports
```

Staged files are analyzed automatically: image timestamps are read from EXIF
data, videos are probed for resolution, duration and codec. You review the
results, name the job, and run the import.

All images in a single import become one job — import separate sources
separately so each gets its own metadata. Videos are imported as standalone
timelapses and can be linked to a job during or after the import. If the
staged files come from a Meteocam export, the job metadata (name, interval,
time window, tags) is detected and pre-filled; stream URLs are intentionally
excluded from exports for privacy.

A fresh install seeds these tags: **Daily, Weekly, Seasonal, Construction,
Project, Nature, Weather, Security, Event, Archival**.

### Exporting

Any job can be exported as a ZIP archive from its detail view, containing:

- All capture images with their directory structure preserved
- All completed videos and thumbnails
- A `job.json` with the job configuration, schedule and tags

Exports are streamed directly to the browser with no temporary files, and
credential-bearing stream URLs are redacted from the metadata. Exported
archives can be re-imported into any Meteocam instance — convenient for
backups, moving hosts, or sharing a dataset.

---

## Webhooks and ntfy

Notifications can be pushed to the phone or any endpoint — configure both
channels under **Settings**, and use their test buttons to verify:

- **Webhook** — a JSON POST to a URL of your choice (Home Assistant-friendly
  payload template by default).
- **ntfy** — plain push notifications via [ntfy.sh](https://ntfy.sh) or any
  self-hosted ntfy server (topic, plus an optional access token).

Both channels share one event selection:

| Event | Fires when |
|---|---|
| `warning` | A job reaches its consecutive-failure threshold — payload includes the failure count and last error |
| `recovered` | A previously failing job captures successfully again |
| `stale_capture` | An active job produced no snapshot for its configured **Stale Capture Alert** window (camera offline, stream hung, …) |
| `completed` | A job reaches its scheduled end date |
| `auto_build_complete` / `auto_build_failed` | Automatic timelapse builds finish or fail |
| `video_build_completed` / `video_build_failed` | Manual builds finish or fail |
| `retention_cleanup` | Expired snapshots were deleted by the retention sweep |
| `quota_cleanup` | Oldest snapshots were trimmed because a job exceeded its storage quota |
| `storage_low` | Free disk space fell below the configured minimum — capturing paused (high priority) |
| `youtube_upload_completed` | An auto-build finished uploading to YouTube — the payload detail is the video URL |
| `youtube_upload_failed` | An auto-upload failed (high priority) — the payload includes the error |

---

## Security and Privacy

Meteocam is designed for self-hosted use. Nothing leaves your network unless
you explicitly configure webhooks.

**Authentication**

- The web UI is protected by user accounts with roles: `admin` (full access)
  and `viewer` (read-only). Signing in creates a server-side session; the
  browser holds only an opaque `HttpOnly` cookie whose database copy is a
  SHA-256 hash — a copied database cannot be replayed as a live session.
- All API endpoints accept either a valid session or the API key
  (`X-API-Key` header or `api_key` query parameter). Viewer sessions are
  restricted to read-only requests; API keys always act as admin.
- Five failed login attempts from one address lock that address out for five
  minutes.
- Changing the password revokes every existing session; resetting another
  user's password signs that user out everywhere.
- Per-job snapshot URLs are key-protected by default and can be made public
  individually (see [above](#the-snapshot-url)).

**Network hardening**

- Security response headers on every request (content-type enforcement,
  frame-embedding prevention, referrer restrictions, permission policy)
- CORS restricted to same-origin; cross-origin state changes are rejected
- Path traversal protections on all file-serving endpoints
- Parameterized database queries throughout

**Container hardening**

- All Linux capabilities dropped, with only the file-ownership capabilities
  added back
- Privilege-escalation prevention (`no-new-privileges`)
- Optional CPU/memory limits (see above)
- `/health` endpoint for orchestration

**Data privacy**

- Credential-bearing stream URLs are redacted from errors, logs and exports
- No telemetry or analytics. The only automatic outbound request is the
  GitHub release check triggered when the Settings page loads — disable it
  with `VERSION_CHECK=false`.
- When YouTube upload is configured, Meteocam contacts Google/YouTube only to
  refresh its OAuth token and upload finished videos; nothing is sent unless
  you enable it (globally in Settings and per job).
- YouTube live-stream cookies are stored in `/app/data/youtube-cookies.txt`
  (mode `0600`), are only handed to `yt-dlp` for YouTube resolution, and are
  never included in API responses, backups or logs.

---

## Data, Storage and Backup

Captured images live under `/captures` in a hierarchical structure
(`job/year/month/day/hour`); file paths in the database are stored relative,
which keeps the capture directory portable. Videos and thumbnails live under
`/timelapses`, and the SQLite database (jobs, captures, videos, tags,
settings) lives in `/app/data`.

**Storage estimates** for 1080p JPEG captures (rough, quality-dependent):

- Every 60 seconds: ~1.5 GB/day
- Every 5 minutes: ~300 MB/day
- Once per day: ~2 MB/day

For unattended jobs, set a
[retention window](#automated-builds-and-snapshot-retention) so disk usage
stays bounded.

**Backup**

- Back up `/app/data` (the database) and `/captures`. `/timelapses` can be
  rebuilt from captures if needed; export archives are a convenient way to
  back up individual jobs.
- **Settings → Backup & Restore** downloads a backup ZIP (database +
  uploaded watermarks + manifest) with one click. Restoring keeps a
  timestamped copy of the previous database and signs everybody out — restart
  the app afterwards so every component uses the restored data.
- **Keep the database on local storage** (SSD preferred). SQLite relies on
  filesystem locking, which does not work reliably over network mounts
  (NFS/SMB). Capture and video volumes may live on network storage, though
  local disks give better performance during builds.

**Job deletion** removes all of the job's captures, videos, thumbnails and
records permanently — export first if you might want the data later.

---

## API

Interactive documentation (Swagger UI) is at `/docs` when the app is
running. All endpoints live under `/api/` and accept the API key via
`X-API-Key` header or `api_key` query parameter — or a signed-in session.

**Create a capture job**

```bash
curl -X POST http://localhost:8080/api/jobs/ \
  -H "X-API-Key: YOUR_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "Front Yard",
    "url": "rtsp://192.168.1.100:554/stream",
    "stream_type": "rtsp",
    "interval_seconds": 300,
    "start_datetime": "2026-01-01T08:00:00",
    "end_datetime": "2026-12-31T20:00:00",
    "time_window_enabled": true,
    "time_window_start": "08:00",
    "time_window_end": "18:00"
  }'
```

For a YouTube live stream, send `"stream_type": "youtube"` with the watch or
live URL as `url` — the API rejects a YouTube URL paired with any other stream
type.

**Build a video from captures**

```bash
curl -X POST http://localhost:8080/api/videos/ \
  -H "X-API-Key: YOUR_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "job_id": 1,
    "name": "January Timelapse",
    "framerate": 30,
    "quality": "high",
    "start_time": "2026-01-01T00:00:00",
    "end_time": "2026-01-31T23:59:59"
  }'
```

Video builds render in the captures' native resolution by default. Passing
`"resolution": "1280x720"` fits the video inside that box while preserving
the aspect ratio — it never stretches.

**Trim and speed up a finished video**

```bash
curl -X POST http://localhost:8080/api/videos/12/edit \
  -H "X-API-Key: YOUR_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "January Timelapse (clip)",
    "start_seconds": 2,
    "end_seconds": 8,
    "speed": 2,
    "quality": "high",
    "encoder": "auto",
    "delete_source": false,
    "tag_ids": []
  }'
```

`end_seconds` defaults to the end of the video and `speed` accepts 0.25-8.
`delete_source` removes the original timelapse only after the new clip renders
successfully.

**Merge several finished videos**

```bash
curl -X POST http://localhost:8080/api/videos/merge \
  -H "X-API-Key: YOUR_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "video_ids": [12, 15, 18],
    "name": "Spring 2026",
    "quality": "high",
    "encoder": "auto",
    "delete_sources": false
  }'
```

Videos are joined in the order given. Output resolution and FPS follow the
first video unless `resolution` (`"1280x720"`) and `framerate` are provided;
differing clips are scaled and padded to fit. Both editing endpoints return a
new processing record immediately and render asynchronously, so poll
`GET /api/videos/{id}` as with regular builds.

**Enable a nightly auto-build and 3-day snapshot retention**

```bash
curl -X PATCH http://localhost:8080/api/jobs/1 \
  -H "X-API-Key: YOUR_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "auto_build_enabled": true,
    "auto_build_time": "23:15",
    "auto_build_encoder": "auto",
    "auto_build_target_seconds": 60,
    "retention_days": 3
  }'
```

`auto_build_target_seconds` aims each video at a length instead of a fixed
FPS, and `auto_build_encoder` accepts `auto`, `libx264`, `h264_nvenc`,
`h264_qsv`, `h264_vaapi` or `h264_v4l2m2m`. Setting `latitude`/`longitude` on
a job (PATCH or the job editor) enables the weather overlay variables;
`"daylight_only": true` switches its capture window to sunrise/sunset.

**Store a Sunsethue API key (for the `{sunset_quality}` overlay variables)**

```bash
curl -X PUT http://localhost:8080/api/settings/sunsethue \
  -H "X-API-Key: YOUR_KEY" \
  -H "Content-Type: application/json" \
  -d '{"api_key": "YOUR_SUNSETHUE_KEY"}'
```

The same key can be validated with `POST /api/settings/sunsethue/test` and read
back with `GET /api/settings/sunsethue`.

**Store YouTube OAuth credentials and enable auto-upload for a job**

```bash
curl -X PUT http://localhost:8080/api/settings/youtube \
  -H "X-API-Key: YOUR_KEY" \
  -H "Content-Type: application/json" \
  -d '{"client_id": "…apps.googleusercontent.com",
       "client_secret": "…",
       "refresh_token": "…"}'

curl -X PATCH http://localhost:8080/api/jobs/1 \
  -H "X-API-Key: YOUR_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "youtube_upload_enabled": true,
    "youtube_title_template": "{job_name} - {capture_date}",
    "youtube_description_template": "Timelapse of {job_name} from {capture_date}.",
    "youtube_privacy_status": "unlisted",
    "youtube_category_id": "28",
    "youtube_tags": "timelapse, weather",
    "youtube_playlist_id": "PLxxxxxxxx"
  }'
```

Validate the credentials with `POST /api/settings/youtube/test` and read them
back with `GET /api/settings/youtube`. Queue a single completed video with
`POST /api/videos/{id}/youtube/upload` (also used to retry a failed upload).

**Pin a job to the dashboard (max 3) and read the pinned cameras**

```bash
curl -X PATCH http://localhost:8080/api/jobs/1 \
  -H "X-API-Key: YOUR_KEY" \
  -H "Content-Type: application/json" \
  -d '{"dashboard_enabled": true}'

curl http://localhost:8080/api/jobs/dashboard -H "X-API-Key: YOUR_KEY"
```

**List every job with its latest snapshot identity for the Camera Wall**

```bash
curl http://localhost:8080/api/jobs/wall -H "X-API-Key: YOUR_KEY"
```

Returns each job sorted by name (`id`, `name`, `slug`, `status`, `capture_id`,
`captured_at`); `capture_id` and `captured_at` are `null` until the job has a
snapshot. The browser uses those fields to fetch only the changed frame.

**Read or save the signed-in user's Camera Wall preferences**

The wall layout, display options and selected cameras live on the server per
user account (`GET` and `PUT /api/wall/preferences`). These endpoints use the
web session cookie rather than an API key - the preferences need an account to
belong to, and viewer accounts may update their own wall. The JSON body is:

```json
{
  "layout": {
    "mode": "custom",
    "aspect": 1.777,
    "rects": {"1": {"x": 0, "y": 0, "w": 0.5, "h": 1}}
  },
  "options": {"showLabels": true, "snapGrid": true, "refreshSeconds": 5, "gap": 4},
  "selection": [1, 2]
}
```

`layout.mode` is `auto` or `custom`; a custom layout needs its `aspect` (the
design canvas ratio used to scale tiles without stretching) and normalized
`rects`. `selection: null` means all cameras.

**Fetch a job's latest snapshot as a plain JPEG**

```bash
curl -o latest.jpg "http://localhost:8080/front-yard?api_key=YOUR_KEY"
```

---

## Development

### Project Layout

```
backend/
├── app.py                  # FastAPI setup, lifespan, middleware, route mounting
├── auth.py                 # Session-cookie + API-key authentication
├── config.py               # Environment variable configuration
├── database.py             # SQLite init, WAL mode, migrations
├── models.py               # Pydantic request/response models
├── routers/                # API route modules (jobs, captures, videos, …)
├── services/               # Scheduler, capture, video build, retention, overlays
└── helpers/                # File, DB, slug, template helpers
frontend/
├── index.html              # SPA shell
└── static/                 # CSS, JavaScript, images (no build step)
tests/
├── unit/                   # pytest suite (runs inside the app image)
└── e2e/                    # End-to-end scenarios in disposable Docker
```

### Running from Source

Useful for development on Linux or inside WSL:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

python -m uvicorn backend.app:app --host 0.0.0.0 --port 8080
```

Requirements: Python 3.11+ and `ffmpeg` on `PATH`. On Windows, additionally
`pip install tzdata` (the IANA timezone database does not ship with the OS).
Captures, videos and imports default to the absolute paths `/captures`,
`/timelapses` and `/imports`; create them (or change the constants in
`backend/config.py`) if you run outside the container. Note that running from
source starts the real scheduler — point it at a throwaway data directory if
you don't want captures executing locally.

A development compose file mounts the source tree into the container
(reload-friendly, `LOG_LEVEL=DEBUG`):

```bash
docker compose -f docker-compose.dev.yml up -d --build
```

### Tests

**Unit tests** build the production image and run pytest inside it, so the
suite always matches the shipped container:

```bash
bash tests/unit/run.sh
```

**End-to-end tests** spin up an isolated Compose project (app + test runner,
fixed port `127.0.0.1:28080`), exercise real HTTP scenarios, and tear
everything down afterwards:

```bash
bash tests/e2e/run.sh
```

Both only require `docker` with the Compose v2 plugin on the host.

### Versioning

The version in `VERSION` is embedded in API responses and used as the static
asset cache-buster (`?v=`). Release workflow: bump `VERSION`, commit it, and
push a `v*.*.*` tag; a push to `dev` triggers the development build.

---

## Troubleshooting

**Overlays (or schedules) are off by an hour / show the wrong timezone**

The text overlay is rendered on the server in the app's timezone, while the
timestamps shown in the gallery are converted by your browser. If they differ
by a fixed offset, the app's timezone doesn't match yours. Set `TZ` to your
zone (e.g. `TZ=Europe/Prague`) and recreate the container
(`docker compose up -d --force-recreate`). Check the container's value with
`docker compose exec meteocam printenv TZ`; the image defaults to `Etc/UTC`.
When `TZ` is unset (typical when running from source), the host's local
timezone is used automatically.

**I can't sign in / I don't know the password**

Look for the generated password in the container log
(`docker compose logs meteocam | grep -i "generated initial"`), or set
`ADMIN_PASSWORD` and restart — it is applied on every start, which also makes
it the recovery path if the password is lost.

**The UI looks outdated or a button fails after an update**

Hard-refresh the browser (**Ctrl/Cmd + Shift + R**). Static assets are served
with revalidation so this should not recur, but an aggressively cached old
page can always be flushed this way.

**Port 8080 is already in use**

Change the host side of the port mapping in `docker-compose.yml`
(e.g. `"9000:8080"`) and use `http://your-host:9000`.

**Captures fail with permission errors / files owned by root**

Set `PUID`/`PGID` to your host user's IDs (`id -u`, `id -g`) and recreate the
container: `docker compose up -d --force-recreate`. For devices, also check
the [local camera](#local-cameras) steps.

**`database is locked` errors**

The database should not live on a network mount (NFS/SMB) — SQLite locking is
unreliable there. Move `/app/data` to local storage.

**RTSP camera works in VLC but not here**

Use the **Test URL** button in the job form for a concrete error. Meteocam
fetches RTSP over TCP; make sure the stream URL (including any channel path)
is exactly what the camera expects, and that credentials in the URL are
URL-encoded.

**A YouTube live stream fails to resolve**

Run **Test URL** first — it reports the `yt-dlp` error. An error containing
*“Sign in to confirm you're not a bot”* means YouTube wants a signed-in session:
upload a fresh `cookies.txt` in **Settings → YouTube Live Streams** (see
[YouTube bot check](#youtube-bot-check)). An error containing *“no playable
formats”* means no client returned a live manifest: check that the stream is
still live, and try a fresh `cookies.txt` or clear the stored cookies (see
[live formats and cookies](#live-formats-and-cookies)). Otherwise check that
the stream is live, public or unlisted, and that the container can reach
YouTube over HTTPS. If YouTube recently changed something, update `yt-dlp` (it
is pinned in `requirements.in`) and rebuild the image. Resolution timing can be
raised with `YOUTUBE_RESOLVE_TIMEOUT`.

**Video builds are slow or get killed**

Encoding is CPU-heavy. Raise the compose CPU/memory limits, lower the build
quality, or increase `VIDEO_BUILD_STALL_TIMEOUT` if your hardware is very
slow. The stall timeout only triggers when ffmpeg produces *no output at all*
for that long.

**A nightly timelapse stops early, has a long gap, or a day is missing**

A gap means there are no snapshots for that period. Check the container/host
uptime (`docker compose ps`, host logs) and the Events log for `storage_low`,
capture failures and restarts. Snapshot rows whose image file is missing are
skipped and reported by the build (the rest of the day is still rendered)
instead of silently truncating the video at that point; run **Maintenance →
Scan** to find and clean up rows whose files are gone. An output that comes
out much shorter than its frame count is marked failed rather than completed.

**Snapshots disappeared sooner than the retention window**

Older releases could move the retention cutoff forward to the last
auto-build, deleting everything before it after a restart. Update to the
current release. Snapshots deleted by that bug can only be recovered from a
backup.

**Do Docker builds use much disk space over time?**

`docker compose up -d --build` leaves old image layers behind. Reclaim with
`docker image prune` (add `-a` to remove all unused images).

---

## Technology Stack

| Component | Technology |
|-----------|------------|
| Backend | Python 3.13, FastAPI, Uvicorn |
| Frontend | Vanilla JavaScript + Alpine.js, plain HTML/CSS (no build step) |
| Database | SQLite with WAL journaling |
| Video processing | ffmpeg (frame capture, x264 encoding, GIF conversion) |
| YouTube sources | yt-dlp (live-page resolution) |
| YouTube upload | YouTube Data API v3 over OAuth 2.0 (stdlib HTTP, no extra dependency) |
| Image processing | Pillow (thumbnails, text overlays) |
| Container | Docker (`python:3.13-slim`, linux/amd64 + linux/arm64) |
| Authentication | Web login (server-side sessions, admin/viewer roles) + API key |

---

## AI-Assisted Development

Meteocam is developed with large language models used as a coding assistant.
Drafts of code, tests and documentation are produced and iterated on with LLM
support, then reviewed, tested and adjusted by the maintainer — the automated
test suites exist partly to make that review practical. As with any software,
evaluate it yourself before relying on it: read the code, run the tests, and
report anything that looks off.

## Credits

Meteocam started as a fork of
[ChronoSnap](https://github.com/kernelkaribou/chronosnap) by
[@kernelkaribou](https://github.com/kernelkaribou) — many core ideas, the
overall architecture and the Home Assistant integration
([ha-chronosnap](https://github.com/kernelkaribou/ha-chronosnap)) come from
that project. This fork focuses on a refreshed interface, hardened
authentication, snapshot-overlay rendering options and native-resolution
video builds. The original copyright notice is preserved in the `LICENSE`
file as required.

## License

MIT License — see [LICENSE](LICENSE) for details.
