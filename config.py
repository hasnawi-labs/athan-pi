"""
Configuration for Athan Pi: timezone, prayer times file, and audio paths.
Override via environment: ATHAN_TIMEZONE, ATHAN_TIMES_FILE, ATHAN_AUDIO_DIR, ATHAN_SKIP.
"""
import os
from pathlib import Path

# Base directory: repo root (parent of this file's directory)
BASE_DIR = Path(__file__).resolve().parent

TIMEZONE_STRING = os.environ.get("ATHAN_TIMEZONE", "Europe/Berlin")

# Pre-extracted prayer times (see tools/extract_prayer_times.py)
TIMES_FILE = Path(
    os.environ.get("ATHAN_TIMES_FILE", str(BASE_DIR / "prayer-times.json"))
).resolve()

# Path to athan audio files (fajr.mp3, dhuhr.mp3, etc.)
ATHAN_AUDIO_DIR = Path(
    os.environ.get("ATHAN_AUDIO_DIR", str(BASE_DIR / "athan-audio"))
).resolve()

# Prayer names we play and their audio filenames (lowercase + .mp3)
PRAYERS = ("Fajr", "Dhuhr", "Asr", "Maghrib", "Isha")

# Prayers to skip (comma-separated, e.g. ATHAN_SKIP=Dhuhr,Asr)
_skip_raw = os.environ.get("ATHAN_SKIP", "")
SKIP_PRAYERS: frozenset[str] = frozenset(
    p.strip() for p in _skip_raw.split(",") if p.strip() in PRAYERS
)
