# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Athan-Pi is a prayer times alert system for headless Linux devices (primarily Raspberry Pi). Prayer times live in `prayer-times/json/<year>.json`, extracted from Seituna Moschee's yearly Mawaqit calendar PDF (archived beside it as `prayer-times/pdf/<year>.pdf`); the app plays the corresponding athan MP3 at each prayer time using `ffplay`. The athan itself needs no network and no third-party packages: standard library only.

## Setup & Running

```bash
# Run (no venv, no install step)
python3 run_athan.py

# Self-checks (prayer-times/json and scheduling; remote playback, no audio or network)
python3 test_athan.py && python3 test_remote.py

# Test audio playback (plays athan immediately, then runs normally)
ATHAN_TEST_PLAY=Dhuhr python3 run_athan.py

# Override prayer times for testing (script runs and waits for overridden times)
ATHAN_OVERRIDE_DHUHR=14:30 ATHAN_OVERRIDE_FAJR=10:00 python3 run_athan.py
```

**System dependency:** `ffplay` (part of ffmpeg) must be installed for audio playback.

## Systemd Deployment

```bash
# User-level service
./install.sh
systemctl --user start athan-pi
journalctl --user -u athan-pi -f

# System-wide service (Raspberry Pi, runs as user `pi`)
sudo ./install.sh --system
sudo systemctl start athan-pi
sudo journalctl -u athan-pi -f
```

## Architecture

**Core loop** (`run_athan.py`): Loads and merges every `prayer-times/json/*.json` at startup, then ticks every 5 seconds checking if the current time matches one of today's prayer times. On match, plays the file assigned to that prayer (`ATHAN_FILES` in `config.py`) from `athan-audio/` via `ffplay`. There's a 15-second play window to handle tick timing imprecision. At midnight it switches to the next day's entry.

**Prayer times** (`prayer-times/json/<year>.json`, one file per year): `{"location", "method", "source", "times": {"YYYY-MM-DD": {"Fajr": "HH:MM", ...}}}`. Times are local wall-clock (DST already baked in), so they are compared directly against `datetime.now(tz)`. Currently covers all of 2026 for Berlin (Seituna Moschee). The app warns at startup when fewer than 30 days remain. Past the table's end, `timings_for` reuses the same date from the table's latest year (28 Feb for 29 Feb), keeping each time's UTC instant so the hour moves where DST dates differ between years.

**Extraction** (macOS only): `tools/extract_mawaqit_pdf.py` reads a Mawaqit yearly calendar PDF (the current source) through PDFKit's embedded text, no OCR; it drops rows dated outside their page's month and aborts unless every day is present with its six times in order. `tools/extract_prayer_times.py`: OCRs IslamicFinder monthly screenshots via the system Vision framework (inline Swift, no pip deps) and writes `prayer-times/json/<year>.json` (both tools default there). Every row is validated against the real calendar — weekday, day-of-month, row count — so a misread digit aborts instead of silently shifting a month; the year is auto-detected from the weekday columns. Day-to-day jumps beyond a few minutes print warnings (real ones occur at DST switches and at Berlin's summer twilight clamp, ~1 May and ~13 Aug).

**Key files:**
- `run_athan.py` — main entry point; scheduling, playback, and counter logic
- `config.py` — settings from environment variables with defaults
- `tools/extract_mawaqit_pdf.py`: `prayer-times/pdf/<year>.pdf` → `prayer-times/json/<year>.json`
- `tools/extract_prayer_times.py` — screenshots → `prayer-times/json/<year>.json`
- `remote.py`: remote playback from media-center, the speaker coordinator and sync worker
- `test_athan.py`, `test_remote.py`: runnable self-checks

**Persistent state** (gitignored):
- `.athan_counters.json` — persistent play counters per prayer (tracked since 2026-02-28)

## Configuration

All configuration is via environment variables (see `config.py`):

| Variable | Default | Description |
|---|---|---|
| `ATHAN_TIMEZONE` | `Europe/Berlin` | Timezone the prayer times are in |
| `ATHAN_TIMES_DIR` | `./prayer-times/json` | One `<year>.json` per year, all loaded and merged |
| `ATHAN_AUDIO_DIR` | `./athan-audio` | Directory containing MP3 files |
| `ATHAN_AUDIO_<PRAYER>` | `ATHAN_FILES` in `config.py` | File in `ATHAN_AUDIO_DIR` for that prayer (e.g. `ATHAN_AUDIO_FAJR=umawi-fajr.mp3`) |
| `ATHAN_TEST_PLAY` | — | Prayer name to play immediately at startup |
| `ATHAN_OVERRIDE_<PRAYER>` | — | Override a prayer time (e.g. `ATHAN_OVERRIDE_FAJR=10:00`) |
| `ATHAN_SKIP` | — | Comma-separated prayers to skip (e.g. `ATHAN_SKIP=Dhuhr,Asr`) |
| `HEARTBEAT_URL` | — | URL to GET every `HEARTBEAT_INTERVAL` seconds (e.g. an Uptime Kuma push URL); off while unset |
| `HEARTBEAT_INTERVAL` | `57` | Seconds between heartbeats |

Prayer names: `Fajr`, `Dhuhr`, `Asr`, `Maghrib`, `Isha`

To change which athan a prayer plays, edit `ATHAN_FILES` in `config.py` or set `ATHAN_AUDIO_<PRAYER>`, then restart. A missing file is logged as an error at startup.

### Remote playback (optional)

media-center can start a library item on this Pi (`remote.py`, protocol in
`docs/remote-playback.md`, shared with media-center; change both repos together). A daemon
thread polls media-center over HTTPS with a WorkOS M2M token; nothing listens on the Pi.
Off unless all three of the first settings are set; the athan never depends on it.

| Variable | Default | Description |
|---|---|---|
| `MEDIA_CENTER_URL` | unset | e.g. `https://media.hasna.io` (https only, except localhost) |
| `WORKOS_AUTHKIT_DOMAIN` | unset | Token endpoint host, e.g. `venerable-pulse-14-staging.authkit.app` |
| `WORKOS_CLIENT_ID` | unset | The Pi's M2M application client ID |
| `WORKOS_CLIENT_SECRET_FILE` | `$CREDENTIALS_DIRECTORY/workos-client-secret` | The secret, as a file. Never an env var |
| `REMOTE_STATE_DIR` | `$STATE_DIRECTORY`, else `~/.local/state/athan-pi` | Private (0700): acks, session marker, downloads in progress, kept tracks (`cache/`) |
| `REMOTE_MAX_MB` | `1024` | Largest track it will download |

None of these start with `ATHAN_` on purpose: `run_athan.py` logs every `ATHAN_*` variable.

Rules `remote.Coordinator` enforces: every player goes through it. The athan stops remote
audio first, without waiting, keeping its position; when the athan ends the track resumes
there (`ffplay -ss`), and a download in progress just keeps going. A restart never
resumes anything. A remote Play only takes an idle speaker (a session paused for the athan
counts as busy) and never stops anything. A remote Stop only ends the session it names, and
on a paused session it cancels the resume. A remote Pause stops the player the same way
the athan does and keeps the speaker; Resume carries on from there, and a session paused
from media-center stays paused through an athan. While a track downloads, its progress
goes out in each report. A finished download is kept in `cache/` under its media id and
played from there next time; `Worker.sweep()` drops copies not played for 30 days (hourly)
and, before a download that would not fit, the least recently played ones, never the
track the speaker holds. To turn the worker off,
unset `MEDIA_CENTER_URL` and restart; nothing else changes.

`python3 test_remote.py` checks it against a fake media-center and a fake player (a
sleeping python process), with no audio and no network.
