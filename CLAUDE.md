# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Athan-Pi is a prayer times alert system for headless Linux devices (primarily Raspberry Pi). It fetches daily prayer times from the [Aladhan API](https://aladhan.com/prayer-times-api), then plays the corresponding athan MP3 at each prayer time using `ffplay`.

## Setup & Running

```bash
# Install dependencies
python -m venv .venv
.venv/bin/pip install -r requirements.txt

# Run
python run_athan.py

# Test audio playback (plays athan immediately and exits)
ATHAN_TEST_PLAY=Dhuhr python run_athan.py

# Override prayer times for testing (script runs and waits for overridden times)
ATHAN_OVERRIDE_DHUHR=14:30 ATHAN_OVERRIDE_FAJR=10:00 python run_athan.py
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

**Core loop** (`run_athan.py`): Fetches prayer times from Aladhan API on startup (and daily at midnight), then ticks every 5 seconds checking if the current time matches a prayer time. On match, plays the corresponding `athan-audio/<prayer>.mp3` via `ffplay`. There's a 15-second play window to handle tick timing imprecision.

**Key files:**
- `run_athan.py` — main entry point; all scheduling, API, playback, and counter logic
- `config.py` — loads all settings from environment variables with defaults (location, timezone, API method, audio directory)

**Persistent state** (gitignored):
- `.athan_timings_cache.json` — cached API response for offline operation
- `.athan_counters.json` — persistent play counters per prayer (tracked since 2026-02-28)

## Configuration

All configuration is via environment variables (see `config.py`):

| Variable | Default | Description |
|---|---|---|
| `ATHAN_CITY` | `Berlin` | City for prayer time calculation |
| `ATHAN_COUNTRY` | `DE` | Country code |
| `ATHAN_STATE` | `Berlin` | State/province |
| `ATHAN_TIMEZONE` | `Europe/Berlin` | Timezone for scheduling |
| `ATHAN_AUDIO_DIR` | `./athan-audio` | Directory containing MP3 files |
| `ATHAN_TEST_PLAY` | — | Prayer name to play immediately and exit |
| `ATHAN_OVERRIDE_<PRAYER>` | — | Override a prayer time (e.g. `ATHAN_OVERRIDE_FAJR=10:00`) |
| `ATHAN_SKIP` | — | Comma-separated prayers to skip (e.g. `ATHAN_SKIP=Dhuhr,Asr`) |

Prayer names: `Fajr`, `Dhuhr`, `Asr`, `Maghrib`, `Isha`

Audio files must be named `<lowercase_prayer>.mp3` (e.g. `fajr.mp3`). Fajr also supports `fajr-2.mp3` as an alternate.
