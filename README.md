---
title: BYoB · Bring Your Own Books
colorFrom: gray
colorTo: red
sdk: gradio
app_file: app.py
pinned: false
---

# BYoB · Bring Your Own Books

A clean, minimalist web novel reader inspired by services like **WebNovel**. Built with an elegant **monochrome theme (black, grey, white)**, classic **Times New Roman** typography, subtle soft curves, smooth auto-hiding menus, natural human-like voice narration with a sleep timer, context-aware navigation, and cloud progress synchronization across devices.

---

## What's New & Refined

1. **Rebuilt Neural Audio (TTS)**:
   - **Zero Setup Required**: Does not rely on robotic local browser synthesizers or manual system downloads.
   - **Built-in Studio Neural Voices**: Generates real neural speech streams on the fly:
     - **Jenny** (`en-US-JennyNeural`): US Female · Natural & Expressive
     - **Guy** (`en-US-GuyNeural`): US Male · Warm & Narrative
     - **Aria** (`en-US-AriaNeural`): US Female · Smooth & Clear
     - **Christopher** (`en-US-ChristopherNeural`): US Male · Deep Storyteller
     - **Sonia** (`en-GB-SoniaNeural`): UK Female · Refined & Melodic
     - **Ryan** (`en-GB-RyanNeural`): UK Male · Classic Narrator
     - **Natasha** (`en-AU-NatashaNeural`): AU Female · Calm & Relaxed
   - **Blob-Based Streaming**: Plays via in-memory audio blobs for 100% compatibility on iOS Safari, macOS, Chrome, Firefox, Edge, and Android without media-range streaming stalls.
   - **Instant Pre-Fetching**: Pre-fetches the next paragraph while current one is playing for zero latency between sentences.
   - **Reads Where You Are**: Automatically detects the exact paragraph currently visible in your reading viewport and starts speaking from there.

2. **Context-Aware Master Side Panel**:
   - **Main Menu (Library Mode)**: Shows only application-wide options: Display/Themes, Cloud Sync, Backup/Restore safeguards, and Novel Ingestion. Hides book-specific chapter/reading controls.
   - **Book Menu (Reader Mode)**: Bound strictly to the **active novel**, showing that book's title, chapter info, Table of Contents, Read Aloud, and Auto-Scroll controls. Switching books immediately resets and rebinds all options to the new book.
   - **Center Screen Tap**: Tapping the center reading area on phones or tablets slides out the menu instantly.

3. **Silent Position Detection**:
   - No tapping required to save. As you scroll, the app silently detects your position and syncs it to local storage and your cloud profile.

4. **Monochrome Minimalism**:
   - Clean black (`#0a0a0a`), slate (`#1c1c1c`), and crisp white palette with 1px borders and gentle rounded corners.
   - Zero emojis across the entire UI.
   - Top header is clean with no distracting sync badges.

---

## Free 24/7 Cloud Hosting Guide & Safeguards

BYoB is engineered to run seamlessly on free cloud platforms without requiring you to keep your Mac turned on.

### Safeguards for Free Ephemeral Hosting
Most free cloud hosts (like Render free web services or Railway starter tiers) use ephemeral containers—meaning if the container sleeps or restarts, local files can be reset. We built in multiple safeguards to protect your data:

1. **One-Click Library Backup & Restore (JSON)**:
   - In the **Menu > Sync & Backup** tab, click **Export Backup (JSON)** to download a complete backup file containing all your novels, volumes, chapters, and exact reading positions.
   - If your free container ever restarts or you deploy to a new instance, click **Restore Backup** and select your file. Everything is restored in seconds.
2. **Environment Variable Database Path**:
   - Set `READER_DB_PATH=/data/reader.db` if you attach a persistent volume (e.g., Fly.io or Render paid disk).
3. **Automated Healthcheck Endpoint**:
   - `GET /health` and `GET /api/health` return HTTP 200 with service status so cloud load balancers and container orchestrators know the app is healthy.
4. **Threaded Concurrency & WAL Mode**:
   - Multi-threaded HTTP server with SQLite `WAL` mode and `busy_timeout = 5000` to handle simultaneous audio streaming, chapter fetching, and progress saves without locking.

---

### Option A: Deploy to Render.com (100% Free)

1. Fork or push this repository to your GitHub account.
2. Go to [Render.com](https://render.com) and sign in.
3. Click **New + > Blueprint**, connect your GitHub repo, and select `render.yaml`.
   - *Alternatively*, click **New + > Web Service**, select your repo, choose **Docker** environment, and set Health Check Path to `/health`.
4. Click **Deploy**. Render will build the Docker container and give you a free permanent HTTPS URL (e.g. `https://byob-reader.onrender.com`).
5. Open this URL on your iPhone Safari, tap **Share > Add to Home Screen**, and read anytime!

---

### Option B: Deploy to Railway.app

1. Install the Railway CLI: `npm i -g @railway/cli` (or use the web dashboard).
2. Run `railway login` then `railway init`.
3. Run `railway up`. Railway uses the included `railway.json` and `Dockerfile` to launch your service with a free domain.

---

### Option C: Deploy to Fly.io

1. Install Flyctl: `brew install flyctl`.
2. Run `fly launch` in this directory. Fly will detect the included `fly.toml` and `Dockerfile`.
3. Run `fly deploy`.

---

## Local Quick Start

```bash
cd /Users/rdoll/.gemini/antigravity/scratch/novel-reader
./start.sh
```

- Open `http://localhost:8000` on your Mac.
- Open `http://<your-mac-ip>:8000` on your iPhone/iPad connected to the same Wi-Fi.

---

## Security notes

**How access works.** A sync key (`READER-XXXXXXXXXXXX`) identifies your account, and each device registers a token with it. Treat the sync key and pairing links like a password: anyone who has it can join your account. Use a long random key, not a word like `READER-PRIMARY`.

**What the server checks.** Backup export, restore, device list and unlink, delete, cover change, text cleanup, uploads, and saving reading progress or settings need the account's own device (the app sends its token in the `X-Device-Token` header) or the sync key. An account that does not exist yet can still be created by its first upload or restore, so recovery after a free-tier reset keeps working. A progress save with no account at all goes to the shared `guest` spot and is not checked. If a device is ever refused (401) the app keeps the save, links the device again with its sync key, and sends it. To switch the progress and settings check off without a code change, set the environment variable `BYOB_OPEN_PROGRESS_WRITES=1` (read on every request).

**Uploaded books are untrusted.** Chapter HTML goes through an allowlist sanitizer (`html_sanitizer.py`) when it is stored and again when it is served, and titles are escaped before they reach the page.

**Reading is checked too.** The library list, a book's details, the last reading spot and settings (`GET /api/novels`, `/api/novels/<id>`, `/api/last-read`, `/api/settings`) need the account's device token or sync key as well. A brand-new account, the shared `guest` spot and the device-mirror placeholder ids are not checked. If a read is refused, the app links the device again with its sync key and asks once more; if that still fails it shows the copy saved on the device and never re-uploads it blindly. To switch the read check off without a code change, set `BYOB_OPEN_READS=1`.

**Still open by design.** Chapter text (`/api/chapters/<id>`) is fetched by its random chapter id, which only the account's own library list reveals.

**Limits.** Account creation, uploads, restores and TTS requests are rate limited per client; JSON bodies are capped at 1MB (restore 50MB); the TTS audio cache is capped at about 400MB.
