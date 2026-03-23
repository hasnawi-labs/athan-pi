"""
Configuration for Athan Pi: location, API parameters, and paths.
Override via environment: ATHAN_CITY, ATHAN_COUNTRY, ATHAN_STATE, ATHAN_TIMEZONE,
ATHAN_AUDIO_DIR, etc.
"""
import os
from pathlib import Path

# Base directory: repo root (parent of this file's directory)
BASE_DIR = Path(__file__).resolve().parent

# Location and API (Berlin defaults from Aladhan timingsByCity)
CITY = os.environ.get("ATHAN_CITY", "Berlin")
COUNTRY = os.environ.get("ATHAN_COUNTRY", "DE")
STATE = os.environ.get("ATHAN_STATE", "Berlin")
TIMEZONE_STRING = os.environ.get("ATHAN_TIMEZONE", "Europe/Berlin")
METHOD = int(os.environ.get("ATHAN_METHOD", "3"))
SHAFAQ = os.environ.get("ATHAN_SHAFAQ", "general")
TUNE = os.environ.get("ATHAN_TUNE", "0,-2,0,0,2,2,0,1,0")
CALENDAR_METHOD = os.environ.get("ATHAN_CALENDAR_METHOD", "UAQ")

# Path to athan audio files (fajr.mp3, dhuhr.mp3, etc.)
ATHAN_AUDIO_DIR = Path(
    os.environ.get("ATHAN_AUDIO_DIR", str(BASE_DIR / "athan-audio"))
).resolve()

# Prayer names we play (API keys) and their audio filenames (lowercase + .mp3)
PRAYERS = ("Fajr", "Dhuhr", "Asr", "Maghrib", "Isha")

# Prayers to skip (comma-separated, e.g. ATHAN_SKIP=Dhuhr,Asr)
_skip_raw = os.environ.get("ATHAN_SKIP", "")
SKIP_PRAYERS: frozenset[str] = frozenset(
    p.strip() for p in _skip_raw.split(",") if p.strip() in PRAYERS
)
