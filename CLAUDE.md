# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Athan-Pi is a prayer times alert system for headless Linux devices (primarily Raspberry Pi). Prayer times for the whole year live in `prayer-times.json`, extracted from IslamicFinder monthly screenshots; the app plays the corresponding athan MP3 at each prayer time using `ffplay`. No network, no third-party packages — standard library only.

## Setup & Running

```bash
# Run (no venv, no install step)
python3 run_athan.py

# Self-check (validates prayer-times.json and the scheduling logic)
python3 test_athan.py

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

**Core loop** (`run_athan.py`): Loads `prayer-times.json` at startup, then ticks every 5 seconds checking if the current time matches one of today's prayer times. On match, plays `athan-audio/<prayer>.mp3` via `ffplay`. There's a 15-second play window to handle tick timing imprecision. At midnight it switches to the next day's entry.

**Prayer times** (`prayer-times.json`): `{"location", "method", "source", "times": {"YYYY-MM-DD": {"Fajr": "HH:MM", ...}}}`. Times are local wall-clock (DST already baked in), so they are compared directly against `datetime.now(tz)`. Currently covers all of 2026 for Berlin. The app warns at startup when fewer than 30 days remain.

**Extraction** (`tools/extract_prayer_times.py`, macOS only): OCRs IslamicFinder monthly screenshots via the system Vision framework (inline Swift, no pip deps) and writes `prayer-times.json`. Every row is validated against the real calendar — weekday, day-of-month, row count — so a misread digit aborts instead of silently shifting a month; the year is auto-detected from the weekday columns. Day-to-day jumps beyond a few minutes print warnings (real ones occur at DST switches and at Berlin's summer twilight clamp, ~1 May and ~13 Aug).

**Key files:**
- `run_athan.py` — main entry point; scheduling, playback, and counter logic
- `config.py` — settings from environment variables with defaults
- `tools/extract_prayer_times.py` — screenshots → `prayer-times.json`
- `test_athan.py` — runnable self-check

**Persistent state** (gitignored):
- `.athan_counters.json` — persistent play counters per prayer (tracked since 2026-02-28)

## Configuration

All configuration is via environment variables (see `config.py`):

| Variable | Default | Description |
|---|---|---|
| `ATHAN_TIMEZONE` | `Europe/Berlin` | Timezone the prayer times are in |
| `ATHAN_TIMES_FILE` | `./prayer-times.json` | Extracted prayer times |
| `ATHAN_AUDIO_DIR` | `./athan-audio` | Directory containing MP3 files |
| `ATHAN_TEST_PLAY` | — | Prayer name to play immediately at startup |
| `ATHAN_OVERRIDE_<PRAYER>` | — | Override a prayer time (e.g. `ATHAN_OVERRIDE_FAJR=10:00`) |
| `ATHAN_SKIP` | — | Comma-separated prayers to skip (e.g. `ATHAN_SKIP=Dhuhr,Asr`) |

Prayer names: `Fajr`, `Dhuhr`, `Asr`, `Maghrib`, `Isha`

Audio files must be named `<lowercase_prayer>.mp3` (e.g. `fajr.mp3`). Fajr also supports `fajr-2.mp3` as an alternate.
