#!/usr/bin/env python3
"""
Athan Pi: read prayer times from prayer-times/json/<year>.json (local
wall-clock times), tick every 5 seconds, and play
the corresponding audio when each prayer time is reached. Fully offline.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import date, datetime, timedelta, time as dt_time
from pathlib import Path
from zoneinfo import ZoneInfo

import remote
from config import (
    ATHAN_AUDIO_DIR,
    ATHAN_FILES,
    HEARTBEAT_INTERVAL,
    HEARTBEAT_URL,
    PRAYERS,
    SKIP_PRAYERS,
    TIMES_DIR,
    TIMEZONE_STRING,
)

LOG = logging.getLogger("athan")
LOG.setLevel(logging.INFO)
LOG.addHandler(logging.StreamHandler(sys.stdout))

TICK_SECONDS = 5
PLAY_WINDOW_SECONDS = 15  # Only play if prayer time fell within this window (wiggle room)
LOW_DATA_DAYS = 30  # Warn at startup when the table is about to run out
COUNTERS_FILE = Path(__file__).resolve().parent / ".athan_counters.json"
COUNTERS_EPOCH = "28-02-2026"  # Counts are since this date (restart-proof)


def get_tz():
    return ZoneInfo(TIMEZONE_STRING)


def load_prayer_times() -> dict[str, dict[str, str]]:
    """Merge {YYYY-MM-DD: {prayer: 'HH:MM'}} from every *.json in TIMES_DIR. Exits if unusable."""
    files = sorted(TIMES_DIR.glob("*.json"))
    times: dict[str, dict[str, str]] = {}
    data: dict = {}
    for path in files:
        try:
            with open(path) as f:
                data = json.load(f)
            times.update(data["times"])
        except (OSError, ValueError, KeyError, TypeError) as e:
            LOG.error("❌ Could not read prayer times from %s: %s", path, e)
            sys.exit(1)
    if not times:
        LOG.error("❌ No prayer times in %s", TIMES_DIR)
        sys.exit(1)
    LOG.info(
        "📖 Loaded %d days (%s → %s) from %s for %s, %s",
        len(times), min(times), max(times), ", ".join(p.name for p in files),
        data.get("location", "?"), data.get("method", "?"),
    )
    return times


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


def timings_for(all_times: dict, day: str) -> dict[str, str] | None:
    """Timings for a YYYY-MM-DD date, with ATHAN_OVERRIDE_* applied. None if unknown."""
    entry = all_times.get(day) or reused_entry(all_times, day)
    if not entry:
        return None
    timings = {p: entry[p] for p in PRAYERS if entry.get(p)}
    missing = [p for p in PRAYERS if p not in timings]
    if missing:
        LOG.warning("⚠️ %s has no time for: %s", day, ", ".join(missing))
    apply_timing_overrides(timings)
    return timings


def reused_entry(all_times: dict, day: str) -> dict[str, str] | None:
    """Failsafe for a day the table lacks: the same calendar day from its latest year.

    The sun is within about a minute of where it was on that date, but DST starts
    and ends on different dates each year, so each time keeps its UTC instant
    (e.g. 28 Mar 2026 was winter time, 28 Mar 2027 is summer time: an hour later).
    """
    mmdd = day[5:]
    same_day = [d for d in all_times if d[5:] in (mmdd, "02-28" if mmdd == "02-29" else mmdd)]
    if not same_day:
        return None
    src = max(same_day)
    LOG.warning("⚠️ %s is not in %s, reusing %s", day, TIMES_DIR, src)
    tz, src_date, target = get_tz(), date.fromisoformat(src), date.fromisoformat(day)
    entry = {}
    for prayer, hh_mm in all_times[src].items():
        t = parse_time(hh_mm)
        if t is None:
            continue
        shift = (datetime.combine(target, t, tzinfo=tz).utcoffset()
                 - datetime.combine(src_date, t, tzinfo=tz).utcoffset())
        entry[prayer] = (datetime.combine(target, t) + shift).strftime("%H:%M")
    return entry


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
    now: datetime, timings: dict[str, str], tz: ZoneInfo, tomorrow_timings: dict[str, str] | None
) -> tuple[str | None, timedelta | None]:
    """Return (next_prayer_name, time_until) or (None, None). Next prayer is the next one after now today, or the first one tomorrow if all passed."""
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
    if not tomorrow_timings or "Fajr" not in tomorrow_timings:
        return (None, None)
    t = parse_time(tomorrow_timings["Fajr"])
    if t is None:
        return (None, None)
    fajr_dt = datetime.combine(today + timedelta(days=1), t, tzinfo=tz)
    return ("Fajr", fajr_dt - now)


def audio_path(prayer: str) -> Path:
    """Path to the audio file assigned to this prayer in ATHAN_FILES."""
    return ATHAN_AUDIO_DIR / ATHAN_FILES[prayer]


def play_athan(prayer: str) -> bool:
    """Run ffplay for the prayer's audio file. Return True if played."""
    path = audio_path(prayer)
    if not path.is_file():
        LOG.warning("⚠️ Audio file missing: %s", path)
        return False
    try:
        # Through the coordinator: remote audio from media-center is stopped first.
        remote.COORDINATOR.native(lambda: subprocess.run(
            ["ffplay", "-nodisp", "-autoexit", str(path)],
            check=True,
            capture_output=True,
        ))
        LOG.info("✅ Finished playing athan: %s", prayer)
        return True
    except FileNotFoundError:
        LOG.error("❌ ffplay not found. Install ffmpeg (e.g. apt install ffmpeg).")
        raise
    except subprocess.CalledProcessError as e:
        LOG.warning("⚠️ ffplay failed for %s: %s", path, e)
        return False


def start_heartbeat(url: str, interval: float) -> None:
    """GET url every interval seconds from a daemon thread."""
    def beat() -> None:
        while True:
            try:
                request = urllib.request.Request(url, headers={"User-Agent": remote.USER_AGENT})
                with urllib.request.urlopen(request, timeout=10) as response:
                    LOG.info("💓 Heartbeat sent (HTTP %d)", response.status)
            except Exception as e:
                LOG.warning("⚠️ Heartbeat failed: %s", e)
            time.sleep(interval)

    threading.Thread(target=beat, name="heartbeat", daemon=True).start()


def main() -> None:
    if not shutil.which("ffplay"):
        LOG.error("❌ ffplay not found. Install ffmpeg (e.g. apt install ffmpeg).")
        sys.exit(1)

    tz = get_tz()
    all_times = load_prayer_times()
    played: set[tuple[str, str]] = set()  # (date_str, prayer)

    # Log all ATHAN_* env vars for debugging
    athan_env = {k: v for k, v in os.environ.items() if k.startswith("ATHAN_")}
    if athan_env:
        LOG.info("🔧 ATHAN_* env vars: %s", athan_env)
    if SKIP_PRAYERS:
        LOG.info("⏭️ Skipping prayers: %s", sorted(SKIP_PRAYERS))
    LOG.info("🎵 Athan files: %s", ATHAN_FILES)
    for prayer in PRAYERS:
        if prayer not in SKIP_PRAYERS and not audio_path(prayer).is_file():
            LOG.error("❌ %s will not play, audio file missing: %s", prayer, audio_path(prayer))

    try:
        remote.start_worker()
    except Exception:  # remote playback is optional; the athan must run regardless
        LOG.exception("❌ Remote playback failed to start; the athan is unaffected")

    now = datetime.now(tz)
    today = now.date().isoformat()
    timings = timings_for(all_times, today)
    if not timings:
        LOG.error("❌ %s is not in %s — regenerate it with tools/extract_mawaqit_pdf.py",
                  today, TIMES_DIR)
        sys.exit(1)
    LOG.info("🕌 Today (%s): %s", today, timings)
    tomorrow_timings = timings_for(all_times, (now.date() + timedelta(days=1)).isoformat())
    days_left = (datetime.fromisoformat(max(all_times)).date()
                 - datetime.fromisoformat(today).date()).days
    if days_left < LOW_DATA_DAYS:
        LOG.warning("⚠️ Prayer times run out in %d days (last: %s); later days reuse the same"
                    " date from the table. Add next year's calendar.", days_left, max(all_times))
    last_day = today

    if HEARTBEAT_URL:
        start_heartbeat(HEARTBEAT_URL, HEARTBEAT_INTERVAL)
        LOG.info("💓 Heartbeat every %gs", HEARTBEAT_INTERVAL)

    # Optional: play an arbitrary athan once at startup (for testing)
    test_prayer = os.environ.get("ATHAN_TEST_PLAY", "").strip()
    if test_prayer and test_prayer in PRAYERS:
        LOG.info("🧪 Test play (ATHAN_TEST_PLAY=%s): playing %s", test_prayer, test_prayer)
        if play_athan(test_prayer):
            increment_athan_counter(test_prayer)

    while True:
        time.sleep(TICK_SECONDS)
        now = datetime.now(tz)
        today = now.date().isoformat()

        # Roll over to the new day's timings
        if last_day != today:
            LOG.info("📅 New day: %s", today)
            timings = timings_for(all_times, today)
            tomorrow_timings = timings_for(
                all_times, (now.date() + timedelta(days=1)).isoformat()
            )
            last_day = today
            if not timings:
                LOG.error("❌ No prayer times for %s — regenerate %s", today, TIMES_DIR)
        if not timings:
            continue

        # Log tick and time until next prayer
        next_name, delta = next_prayer_and_delta(now, timings, tz, tomorrow_timings)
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
    # systemd stops the service with SIGTERM: leave through the finally, ending remote audio.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        main()
    finally:
        remote.COORDINATOR.shutdown()
