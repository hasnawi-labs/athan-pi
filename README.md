# athan-pi

Fetches prayer times from the [Aladhan API](https://aladhan.com/prayer-times-api) and plays the corresponding athan audio at Fajr, Dhuhr, Asr, Maghrib, and Isha.

## Requirements

- **Python 3.9+** (for `zoneinfo`)
- **ffmpeg** (for `ffplay`). Install e.g.:
  - Debian/Ubuntu: `sudo apt install ffmpeg`
  - macOS: `brew install ffmpeg`

## Setup

```bash
cd /path/to/athan-pi
python -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## Run

From the repo root (so `athan-audio/` is found):

```bash
python run_athan.py
```

The script will:

1. Fetch today’s timings from the API on startup.
2. Every 5 seconds, check the current time; when it reaches a prayer time, play the matching file from `athan-audio/` once via `ffplay -nodisp -autoexit <file>`.
3. Refresh timings once per calendar day (on the first tick after midnight) so the new day’s times are ready before Fajr.

Audio files expected in `athan-audio/`: `fajr.mp3`, `dhuhr.mp3`, `asr.mp3`, `maghrib.mp3`, `isha.mp3`.

## Configuration

Edit `config.py` or set environment variables:

| Variable            | Default         | Description                          |
|---------------------|-----------------|--------------------------------------|
| `ATHAN_CITY`        | Berlin          | City for API                         |
| `ATHAN_COUNTRY`     | DE              | Country code                         |
| `ATHAN_STATE`       | Berlin          | State/region                         |
| `ATHAN_TIMEZONE`    | Europe/Berlin   | Timezone for “now” and API times     |
| `ATHAN_AUDIO_DIR`   | `./athan-audio` | Directory containing the .mp3 files  |
| `ATHAN_METHOD`      | 3               | Calculation method (e.g. Muslim World League) |
| `ATHAN_TUNE`        | 0,-2,0,0,2,2,0,1,0 | Tune offsets                      |
| `ATHAN_CALENDAR_METHOD` | UAQ        | Calendar method                      |
| `ATHAN_TEST_PLAY`       | *(unset)*  | If set to a prayer name (Fajr, Dhuhr, Asr, Maghrib, Isha), play that athan once at startup for testing, then run normally. |

Use a timezone that matches your device’s location (e.g. `Europe/Berlin`) so prayer times align with local time. The API is called with the same timezone.

## Testing

To play a specific athan once at startup (e.g. to check audio), set `ATHAN_TEST_PLAY` to the prayer name:

```bash
ATHAN_TEST_PLAY=Dhuhr python run_athan.py
```

Valid values: `Fajr`, `Dhuhr`, `Asr`, `Maghrib`, `Isha`. The script plays that file once, then continues the normal tick loop.

## Systemd (Linux)

To run Athan Pi as a user service (uses the `.venv` in the repo):

```bash
./install.sh
```

Then:

| Action   | Command |
|----------|---------|
| **Start**  | `systemctl --user start athan-pi` |
| **Stop**   | `systemctl --user stop athan-pi` |
| **Status** | `systemctl --user status athan-pi` |
| **Logs**   | `journalctl --user -u athan-pi -f` |

To start the service automatically at login: `systemctl --user enable athan-pi`.

## Caching

If the API is unavailable, the script uses the last successful response from `.athan_timings_cache.json` (created in the repo root). This file is gitignored.
