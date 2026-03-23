#!/usr/bin/env python3
"""
Athan Pi: fetch prayer times from Aladhan API, tick every 5 seconds,
and play the corresponding audio when each prayer time is reached.
"""
import json
import logging
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta, time as dt_time
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from config import (
    ATHAN_AUDIO_DIR,
    CALENDAR_METHOD,
    CITY,
    COUNTRY,
    METHOD,
    PRAYERS,
    SHAFAQ,
    SKIP_PRAYERS,
    STATE,
    TIMEZONE_STRING,
    TUNE,
)

LOG = logging.getLogger("athan")
LOG.setLevel(logging.INFO)
LOG.addHandler(logging.StreamHandler(sys.stdout))

API_BASE = "https://api.aladhan.com/v1/timingsByCity"
TICK_SECONDS = 5
PLAY_WINDOW_SECONDS = 15  # Only play if prayer time fell within this window (wiggle room)
CACHE_FILE = Path(__file__).resolve().parent / ".athan_timings_cache.json"
COUNTERS_FILE = Path(__file__).resolve().parent / ".athan_counters.json"
COUNTERS_EPOCH = "28-02-2026"  # Counts are since this date (restart-proof)


def get_tz():
    return ZoneInfo(TIMEZONE_STRING)


def today_str(tz: ZoneInfo) -> str:
    """Current date in configured TZ as DD-MM-YYYY."""
    return datetime.now(tz).strftime("%d-%m-%Y")


def fetch_timings(for_date: str) -> dict[str, str] | None:
    """Fetch timings for given date (DD-MM-YYYY). Returns dict of prayer -> HH:MM or None."""
    params = {
        "city": CITY,
        "country": COUNTRY,
        "state": STATE,
        "method": METHOD,
        "shafaq": SHAFAQ,
        "tune": TUNE,
        "timezonestring": TIMEZONE_STRING,
        "calendarMethod": CALENDAR_METHOD,
    }
    url = f"{API_BASE}/{for_date}"
    try:
        r = requests.get(url, params=params, timeout=15)
        r.raise_for_status()
        data = r.json()
        timings = data.get("data", {}).get("timings", {})
        out = {p: timings[p] for p in PRAYERS if p in timings and timings[p]}
        if len(out) == len(PRAYERS):
            return out
        LOG.warning("⚠️ API returned incomplete timings: %s", list(timings.keys()))
        return out if out else None
    except requests.RequestException as e:
        LOG.warning("⚠️ Fetch failed for %s: %s", for_date, e)
        return None


def load_cached_timings() -> tuple[str, dict[str, str]] | None:
    """Return (cached_date, timings) or None."""
    if not CACHE_FILE.exists():
        return None
    try:
        with open(CACHE_FILE) as f:
            obj = json.load(f)
        d = obj.get("date")
        t = obj.get("timings")
        if d and t and isinstance(t, dict):
            return (d, {k: v for k, v in t.items() if k in PRAYERS})
    except (json.JSONDecodeError, OSError):
        pass
    return None


def save_timings_cache(for_date: str, timings: dict[str, str]) -> None:
    try:
        with open(CACHE_FILE, "w") as f:
            json.dump({"date": for_date, "timings": timings}, f)
    except OSError as e:
        LOG.warning("⚠️ Could not write cache: %s", e)


def _default_counters() -> dict:
    """Default counter state: per-prayer and total, since COUNTERS_EPOCH."""
    return {
        "since": COUNTERS_EPOCH,
        "total": 0,
        **{p: 0 for p in PRAYERS},
    }


def load_counters() -> dict:
    """Load persisted athan counters; return default dict if missing or invalid."""
    if not COUNTERS_FILE.exists():
        return _default_counters()
    try:
        with open(COUNTERS_FILE) as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError):
        return _default_counters()
    # Ensure all prayer keys and total exist
    out = _default_counters()
    out["since"] = data.get("since", COUNTERS_EPOCH)
    out["total"] = int(data.get("total", 0))
    for p in PRAYERS:
        out[p] = int(data.get(p, 0))
    return out


def save_counters(counters: dict) -> None:
    """Persist athan counters to COUNTERS_FILE."""
    try:
        with open(COUNTERS_FILE, "w") as f:
            json.dump(counters, f, indent=2)
    except OSError as e:
        LOG.warning("⚠️ Could not write counters: %s", e)


def increment_athan_counter(prayer: str) -> None:
    """Increment the count for this prayer and total, then persist (restart-proof)."""
    counters = load_counters()
    counters[prayer] = counters.get(prayer, 0) + 1
    counters["total"] = counters.get("total", 0) + 1
    save_counters(counters)
    LOG.info("📊 Athan count since %s — %s: %d, total: %d", counters["since"], prayer, counters[prayer], counters["total"])


def ensure_timings(for_date: str) -> dict[str, str] | None:
    """Get timings for date: fetch from API; on failure use cache if same date."""
    timings = fetch_timings(for_date)
    if timings:
        save_timings_cache(for_date, timings)
        return timings
    cached = load_cached_timings()
    if cached and cached[0] == for_date:
        LOG.info("📦 Using cached timings for %s", for_date)
        return cached[1]
    if cached:
        LOG.warning("⚠️ Using stale cache for %s (cache date %s)", for_date, cached[0])
        return cached[1]
    return None


def apply_timing_overrides(timings: dict[str, str]) -> None:
    """Apply ATHAN_OVERRIDE_<PRAYER> env vars (e.g. ATHAN_OVERRIDE_FAJR=10:30) for testing."""
    for prayer in PRAYERS:
        key = f"ATHAN_OVERRIDE_{prayer.upper()}"
        val = os.environ.get(key, "").strip()
        if not val:
            continue
        if parse_time(val) is None:
            LOG.warning("⚠️ Invalid override %s=%r (use HH:MM)", key, val)
            continue
        timings[prayer] = val
        LOG.info("🧪 Override %s → %s", prayer, val)


def parse_time(hh_mm: str) -> dt_time | None:
    """Parse 'HH:MM' to time; return None on error."""
    try:
        parts = hh_mm.strip().split(":")
        if len(parts) >= 2:
            return dt_time(int(parts[0]) % 24, int(parts[1]) % 60, 0)
    except (ValueError, IndexError):
        pass
    return None


def next_prayer_and_delta(
    now: datetime, timings: dict[str, str], tz: ZoneInfo
) -> tuple[str | None, timedelta | None]:
    """Return (next_prayer_name, time_until) or (None, None). Next prayer is the next one after now today, or Fajr tomorrow if all passed."""
    if not timings:
        return (None, None)
    today = now.date()
    # Build (prayer, datetime) for today
    slots: list[tuple[datetime, str]] = []
    for prayer in PRAYERS:
        if prayer not in timings:
            continue
        t = parse_time(timings[prayer])
        if t is None:
            continue
        dt = datetime.combine(today, t, tzinfo=tz)
        slots.append((dt, prayer))
    slots.sort(key=lambda x: x[0])
    for slot_dt, prayer in slots:
        if slot_dt > now:
            return (prayer, slot_dt - now)
    # All passed today; next is Fajr tomorrow
    if "Fajr" not in timings:
        return (None, None)
    t = parse_time(timings["Fajr"])
    if t is None:
        return (None, None)
    tomorrow = today + timedelta(days=1)
    fajr_dt = datetime.combine(tomorrow, t, tzinfo=tz)
    return ("Fajr", fajr_dt - now)


def audio_path(prayer: str) -> Path:
    """Path to mp3 for prayer (e.g. Fajr -> athan-audio/fajr.mp3)."""
    return ATHAN_AUDIO_DIR / f"{prayer.lower()}.mp3"


def play_athan(prayer: str) -> bool:
    """Run ffplay for the prayer's audio file. Return True if played."""
    path = audio_path(prayer)
    if not path.exists():
        LOG.warning("⚠️ Audio file missing: %s", path)
        return False
    try:
        subprocess.run(
            ["ffplay", "-nodisp", "-autoexit", str(path)],
            check=True,
            capture_output=True,
        )
        LOG.info("✅ Finished playing athan: %s", prayer)
        return True
    except FileNotFoundError:
        LOG.error("❌ ffplay not found. Install ffmpeg (e.g. apt install ffmpeg).")
        raise
    except subprocess.CalledProcessError as e:
        LOG.warning("⚠️ ffplay failed for %s: %s", path, e)
        return False


def main() -> None:
    if not shutil.which("ffplay"):
        LOG.error("❌ ffplay not found. Install ffmpeg (e.g. apt install ffmpeg).")
        sys.exit(1)

    tz = get_tz()
    last_fetch_date: str | None = None
    timings: dict[str, str] = {}
    played: set[tuple[str, str]] = set()  # (date_str, prayer)

    # Log all ATHAN_* env vars for debugging
    athan_env = {k: v for k, v in os.environ.items() if k.startswith("ATHAN_")}
    if athan_env:
        LOG.info("🔧 ATHAN_* env vars: %s", athan_env)
    if SKIP_PRAYERS:
        LOG.info("⏭️ Skipping prayers: %s", sorted(SKIP_PRAYERS))

    # Startup: fetch today's timings
    today = today_str(tz)
    LOG.info("📡 Fetching timings for %s (%s)", today, TIMEZONE_STRING)
    fresh = ensure_timings(today)
    if not fresh:
        LOG.error("❌ No timings available. Exiting.")
        sys.exit(1)
    timings = fresh
    apply_timing_overrides(timings)
    last_fetch_date = today

    # Optional: play an arbitrary athan once at startup (for testing)
    test_prayer = os.environ.get("ATHAN_TEST_PLAY", "").strip()
    if test_prayer and test_prayer in PRAYERS:
        LOG.info("🧪 Test play (ATHAN_TEST_PLAY=%s): playing %s", test_prayer, test_prayer)
        if play_athan(test_prayer):
            increment_athan_counter(test_prayer)

    while True:
        time.sleep(TICK_SECONDS)
        now = datetime.now(tz)
        today = today_str(tz)

        # Refresh if new day
        if last_fetch_date != today:
            LOG.info("📅 New day: fetching timings for %s", today)
            fresh = ensure_timings(today)
            if fresh:
                timings = fresh
                apply_timing_overrides(timings)
                last_fetch_date = today
            # else keep previous timings and retry next tick

        # Only play when we have today's timings
        if last_fetch_date != today or not timings:
            continue

        # Log tick and time until next prayer
        next_name, delta = next_prayer_and_delta(now, timings, tz)
        if delta is not None and next_name is not None:
            total_secs = int(delta.total_seconds())
            hours, remainder = divmod(total_secs, 3600)
            minutes, seconds = divmod(remainder, 60)
            if hours > 0:
                delta_str = f"{hours}h {minutes}m"
            elif minutes > 0:
                delta_str = f"{minutes}m {seconds}s"
            else:
                delta_str = f"{seconds}s"
            LOG.info(
                "🕐 Tick at %s — next prayer: %s in %s",
                now.strftime("%H:%M:%S"),
                next_name,
                delta_str,
            )
        else:
            LOG.info("🕐 Tick at %s — no next prayer", now.strftime("%H:%M:%S"))

        now_time = now.time()
        window_start = now - timedelta(seconds=PLAY_WINDOW_SECONDS)
        for prayer in PRAYERS:
            if prayer in SKIP_PRAYERS:
                continue
            if prayer not in timings:
                continue
            t = parse_time(timings[prayer])
            if t is None:
                continue
            if now_time < t:
                continue
            key = (today, prayer)
            if key in played:
                continue
            # Only play if prayer time fell within the play window (wiggle room)
            # (don't play prayers that were already in the past when the script started)
            prayer_dt = datetime.combine(now.date(), t, tzinfo=tz)
            if prayer_dt <= window_start:
                continue
            LOG.info("▶️ Playing athan: %s", prayer)
            if play_athan(prayer):
                played.add(key)
                increment_athan_counter(prayer)


if __name__ == "__main__":
    main()
