"""
Configuration for Athan Pi: timezone, prayer times file, and audio paths.
Override via environment: ATHAN_TIMEZONE, ATHAN_TIMES_DIR, ATHAN_AUDIO_DIR,
ATHAN_AUDIO_<PRAYER>, ATHAN_SKIP.
"""
import os
from pathlib import Path

# Base directory: repo root (parent of this file's directory)
BASE_DIR = Path(__file__).resolve().parent

TIMEZONE_STRING = os.environ.get("ATHAN_TIMEZONE", "Europe/Berlin")

# One <year>.json per year, all loaded and merged (see tools/extract_mawaqit_pdf.py)
TIMES_DIR = Path(
    os.environ.get("ATHAN_TIMES_DIR", str(BASE_DIR / "prayer-times" / "json"))
).resolve()

# Path to athan audio files
ATHAN_AUDIO_DIR = Path(
    os.environ.get("ATHAN_AUDIO_DIR", str(BASE_DIR / "athan-audio"))
).resolve()

PRAYERS = ("Fajr", "Dhuhr", "Asr", "Maghrib", "Isha")

ATHAN_FILES = {
    "Fajr": "umawi-fajr.mp3",
    "Dhuhr": "abdulbaset.mp3",
    "Asr": "aqsa.mp3",
    "Maghrib": "umawi-group.mp3",
    "Isha": "ali-al-moadamani-qatana.mp3",
}
ATHAN_FILES = {
    p: os.environ.get(f"ATHAN_AUDIO_{p.upper()}", "").strip() or f
    for p, f in ATHAN_FILES.items()
}

# Prayers to skip (comma-separated, e.g. ATHAN_SKIP=Dhuhr,Asr)
_skip_raw = os.environ.get("ATHAN_SKIP", "")
SKIP_PRAYERS: frozenset[str] = frozenset(
    p.strip() for p in _skip_raw.split(",") if p.strip() in PRAYERS
)

# Remote playback from media-center (docs/remote-playback.md). Off unless all three are set.
# None of these start with ATHAN_, because run_athan.py logs every ATHAN_* variable.
MEDIA_CENTER_URL = os.environ.get("MEDIA_CENTER_URL", "").rstrip("/")
WORKOS_AUTHKIT_DOMAIN = os.environ.get("WORKOS_AUTHKIT_DOMAIN", "")
WORKOS_CLIENT_ID = os.environ.get("WORKOS_CLIENT_ID", "")
# The client secret is only ever read from a file: systemd's LoadCredential= puts it in
# $CREDENTIALS_DIRECTORY, readable by this service alone.
WORKOS_CLIENT_SECRET_FILE = os.environ.get("WORKOS_CLIENT_SECRET_FILE") or str(
    Path(os.environ.get("CREDENTIALS_DIRECTORY", "/nonexistent")) / "workos-client-secret"
)
# Private: acknowledgements, the session marker and downloads in progress. systemd's
# StateDirectory= sets STATE_DIRECTORY.
REMOTE_STATE_DIR = os.environ.get("REMOTE_STATE_DIR") or os.environ.get(
    "STATE_DIRECTORY", str(Path.home() / ".local" / "state" / "athan-pi")
)
REMOTE_MAX_MB = int(os.environ.get("REMOTE_MAX_MB", "1024"))  # largest track it will download

# Off while HEARTBEAT_URL is unset. Not ATHAN_*: the URL holds a token and run_athan.py logs every ATHAN_* variable.
HEARTBEAT_URL = os.environ.get("HEARTBEAT_URL", "")
HEARTBEAT_INTERVAL = float(os.environ.get("HEARTBEAT_INTERVAL", "57"))
