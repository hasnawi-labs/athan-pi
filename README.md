# athan-pi

Plays the athan at Fajr, Dhuhr, Asr, Maghrib, and Isha. Prayer times come from
`prayer-times/`, a year per file from the Seituna Moschee (Berlin) calendar.
No API, no network, no dependencies.

## Requirements

- **Python 3.9+** (for `zoneinfo`) — standard library only
- **ffmpeg** (for `ffplay`). Install e.g.:
  - Debian/Ubuntu: `sudo apt install ffmpeg`
  - macOS: `brew install ffmpeg`

## Prayer times

Each year is archived as two files: the mosque's calendar as published,
`prayer-times/pdf/<year>.pdf`, and what the app reads, `prayer-times/json/<year>.json`,
with one entry per day:

```json
"2026-09-01": {"Fajr": "04:08", "Dhuhr": "13:07", "Asr": "16:51", "Maghrib": "19:57", "Isha": "21:58"}
```

Times are local wall-clock, so DST is already baked in. The app loads every year
in `prayer-times/json/` and warns during startup once fewer than 30 days remain.
If the last year runs out anyway, each day reuses the same date from the latest
year (the sun is within about a minute of where it was), moved by an hour where
the two years' clock changes differ.

For a new year, save the mosque's calendar PDF as `prayer-times/pdf/<year>.pdf`
and run, **on macOS**:

```bash
python3 tools/extract_mawaqit_pdf.py prayer-times/pdf/2027.pdf
```

That writes `prayer-times/json/2027.json`; commit both files.

It reads the PDF's embedded text with PDFKit (no OCR) and refuses to write
unless every day is present with its times in order.

Alternatively, save the monthly tables from
[IslamicFinder](https://www.islamicfinder.org/prayer-times/) (one screenshot per
month) and run, **on macOS**:

```bash
python3 tools/extract_prayer_times.py ~/Downloads/Athan/*.PNG
```

The tool OCRs the screenshots with the macOS Vision framework and checks every
row against the real calendar (weekday, day-of-month, row count), so a misread
digit fails loudly instead of silently shifting a month. Day-to-day jumps larger
than a few minutes are reported as warnings to eyeball against the image.

## Run

From the repo root (so `athan-audio/` is found):

```bash
python run_athan.py
```

The script will:

1. Load every year in `prayer-times/json/` and log today’s timings on startup.
2. Every 5 seconds, check the current time; when it reaches a prayer time, play the matching file from `athan-audio/` once via `ffplay -nodisp -autoexit <file>`.
3. Switch to the new day’s times on the first tick after midnight, so they’re ready before Fajr.

Each prayer plays the file from `athan-audio/` assigned to it in `ATHAN_FILES` (`config.py`). To change one, edit it there or set `ATHAN_AUDIO_<PRAYER>`, then restart.

## Configuration

Edit `config.py` or set environment variables:

| Variable            | Default         | Description                          |
|---------------------|-----------------|--------------------------------------|
| `ATHAN_TIMEZONE`    | Europe/Berlin   | Timezone the prayer times are in     |
| `ATHAN_TIMES_DIR`   | `./prayer-times/json` | One `<year>.json` per year, all loaded |
| `ATHAN_AUDIO_DIR`   | `./athan-audio` | Directory containing the .mp3 files  |
| `ATHAN_AUDIO_<PRAYER>` | `ATHAN_FILES` in `config.py` | File for one prayer, e.g. `ATHAN_AUDIO_FAJR=umawi-fajr.mp3` |
| `ATHAN_SKIP`        | *(unset)*       | Comma-separated prayers to skip, e.g. `ATHAN_SKIP=Dhuhr,Asr` |
| `ATHAN_TEST_PLAY`       | *(unset)*  | If set to a prayer name (Fajr, Dhuhr, Asr, Maghrib, Isha), play that athan once at startup for testing, then run normally. |
| `ATHAN_OVERRIDE_<PRAYER>` | *(unset)*  | Override a prayer time for testing. e.g. `ATHAN_OVERRIDE_DHUHR=14:30` (HH:MM). Prayer names: Fajr, Dhuhr, Asr, Maghrib, Isha. |
| `HEARTBEAT_URL`     | *(unset)*       | URL to GET every `HEARTBEAT_INTERVAL` seconds, e.g. an Uptime Kuma push URL. Off while unset. |
| `HEARTBEAT_INTERVAL` | `57`           | Seconds between heartbeats           |

Use the timezone the prayer times were generated for (e.g. `Europe/Berlin`), so “now” is compared against the same wall clock.

## Testing

To play a specific athan once at startup (e.g. to check audio), set `ATHAN_TEST_PLAY` to the prayer name:

```bash
ATHAN_TEST_PLAY=Dhuhr python run_athan.py
```

Valid values: `Fajr`, `Dhuhr`, `Asr`, `Maghrib`, `Isha`. The script plays that file once, then continues the normal tick loop.

To trigger playback at a specific time without waiting for real prayer times, override one or more prayer times (HH:MM in local time):

```bash
ATHAN_OVERRIDE_DHUHR=14:30 python run_athan.py
```

When the clock reaches 14:30, the Dhuhr athan will play. You can set multiple overrides (e.g. `ATHAN_OVERRIDE_FAJR=10:00 ATHAN_OVERRIDE_DHUHR=10:05`).

## Systemd (Linux)

Runs on the system `python3` — no virtualenv. Two install modes:

### Headless / Raspberry Pi (recommended)

User sessions often don’t run on headless Pis, so install a **system** service (runs at boot as user `pi`):

```bash
sudo ./install.sh --system
```

| Action   | Command |
|----------|---------|
| **Start**  | `sudo systemctl start athan-pi` |
| **Stop**   | `sudo systemctl stop athan-pi` |
| **Status** | `sudo systemctl status athan-pi` |
| **Logs**   | `sudo journalctl -u athan-pi -f` |

Enable at boot: `sudo systemctl enable athan-pi`.

### User service (desktop / logged-in session)

```bash
./install.sh
```

| Action   | Command |
|----------|---------|
| **Start**  | `systemctl --user start athan-pi` |
| **Stop**   | `systemctl --user stop athan-pi` |
| **Status** | `systemctl --user status athan-pi` |
| **Logs**   | `journalctl --user -u athan-pi -f` |

Enable at login: `systemctl --user enable athan-pi`.  
If you see “No journal files were found” or user service doesn’t start, use the system install above instead.

## Remote playback from media-center (optional)

media-center can play a library item on this Pi. The athan always comes first: it pauses
remote audio, which resumes where it stopped once the athan ends, and a remote Play never
interrupts anything. A
thread polls media-center over HTTPS; nothing listens on the Pi, and the athan never
waits on the network.

Off until `MEDIA_CENTER_URL`, `WORKOS_AUTHKIT_DOMAIN` and `WORKOS_CLIENT_ID` are all set.
The WorkOS client secret is read from a file, never from the environment. With the
system service, uncomment the lines in `athan-pi.system.service` and put the secret in
`/etc/athan-pi/workos-client-secret` (owned by root, mode 0600); systemd hands it over
with `LoadCredential=`. Settings are in `CLAUDE.md`, the protocol in
`docs/remote-playback.md`. To turn it off, unset `MEDIA_CENTER_URL` and restart.

## Self-check

```bash
python3 test_athan.py && python3 test_remote.py
```

Validates the shipped table (complete, ordered, gap-free) and the scheduling
logic, including the rollover to tomorrow’s Fajr after Isha.
