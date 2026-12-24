#!/usr/bin/env python3
"""Self-check: python3 test_athan.py"""
import datetime
import http.server
import os
import subprocess
import sys
import threading
import time
from zoneinfo import ZoneInfo

import remote
from config import PRAYERS
from run_athan import audio_path, load_prayer_times, next_prayer_and_delta, parse_time, start_heartbeat, timings_for

TZ = ZoneInfo("Europe/Berlin")


def minutes(hhmm):
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def test_times_file():
    """The shipped years must be complete, ordered and gap-free."""
    times = load_prayer_times()
    days = sorted(times)
    for day in days:
        entry = times[day]
        assert set(entry) == set(PRAYERS), f"{day}: {entry}"
        order = [minutes(entry[p]) for p in PRAYERS]
        assert order == sorted(order), f"{day} out of order: {entry}"
        assert all(parse_time(t) for t in entry.values()), f"{day}: unparsable time"
    for a, b in zip(days, days[1:]):
        gap = datetime.date.fromisoformat(b) - datetime.date.fromisoformat(a)
        assert gap.days == 1, f"gap between {a} and {b}"
    print(f"  ✓ {len(days)} days, {days[0]} → {days[-1]}")


def test_lookup_and_overrides():
    times = load_prayer_times()
    day = min(times)
    assert timings_for(times, day) == times[day]

    os.environ["ATHAN_OVERRIDE_FAJR"] = "10:00"
    try:
        assert timings_for(times, day)["Fajr"] == "10:00"
        assert times[day]["Fajr"] != "10:00", "override leaked into the loaded table"
    finally:
        del os.environ["ATHAN_OVERRIDE_FAJR"]
    print("  ✓ lookup + overrides")


def test_reuse_last_year():
    """Days past the table reuse the same date, an hour later where only the new year has DST."""
    e = {"Fajr": "05:00", "Dhuhr": "12:00", "Asr": "15:00", "Maghrib": "18:00", "Isha": "20:00"}
    later = {p: f"{int(t[:2]) + 1:02d}:00" for p, t in e.items()}
    table = {d: e for d in ("2026-02-28", "2026-03-27", "2026-03-28", "2026-10-25")}
    assert timings_for(table, "2026-03-28") == e
    assert timings_for(table, "2027-03-27") == e        # winter time both years
    assert timings_for(table, "2027-03-28") == later    # DST starts 29 Mar 2026, 28 Mar 2027
    assert timings_for(table, "2027-10-25") == later    # DST ends 25 Oct 2026, 31 Oct 2027
    assert timings_for(table, "2028-02-29") == e        # leap day falls back to 28 Feb
    assert timings_for(table, "2027-07-01") is None
    print("  ✓ reuse last year's table, DST-shifted")


def test_next_prayer():
    today = {"Fajr": "06:00", "Dhuhr": "12:00", "Asr": "15:00",
             "Maghrib": "17:00", "Isha": "19:00"}
    tomorrow = dict(today, Fajr="05:58")
    day = datetime.date(2026, 1, 15)

    at = lambda h, m: datetime.datetime.combine(day, datetime.time(h, m), tzinfo=TZ)
    assert next_prayer_and_delta(at(5, 0), today, TZ, tomorrow) == (
        "Fajr", datetime.timedelta(hours=1))
    assert next_prayer_and_delta(at(12, 30), today, TZ, tomorrow) == (
        "Asr", datetime.timedelta(hours=2, minutes=30))
    # After Isha it rolls over to tomorrow's Fajr, not today's.
    assert next_prayer_and_delta(at(20, 0), today, TZ, tomorrow) == (
        "Fajr", datetime.timedelta(hours=9, minutes=58))
    # No data for tomorrow: nothing to announce rather than a wrong time.
    assert next_prayer_and_delta(at(20, 0), today, TZ, None) == (None, None)
    print("  ✓ next prayer + midnight rollover")


def test_athan_files():
    """Every prayer's assigned file ships, and ATHAN_AUDIO_<PRAYER> reassigns just that one."""
    for prayer in PRAYERS:
        assert audio_path(prayer).is_file(), f"{prayer}: {audio_path(prayer)} missing"
    out = subprocess.run(
        [sys.executable, "-c", "import config; print(config.ATHAN_FILES['Asr'], config.ATHAN_FILES['Isha'])"],
        env={**os.environ, "ATHAN_AUDIO_ASR": "other.mp3", "ATHAN_AUDIO_ISHA": ""},
        cwd=os.path.dirname(os.path.abspath(__file__)), check=True, capture_output=True, text=True,
    ).stdout.split()
    assert out == ["other.mp3", "nuaina.mp3"], out
    print("  ✓ athan file per prayer")


def test_heartbeat():
    """It keeps beating after a failed beat, with the User-Agent Cloudflare lets through."""
    hits = []

    class Push(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.headers["User-Agent"])
            self.send_response(500 if len(hits) == 1 else 200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Push)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    start_heartbeat(f"http://127.0.0.1:{server.server_port}/api/push/token", 0.05)
    deadline = time.monotonic() + 5
    while len(hits) < 3 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(hits) >= 3, hits
    assert set(hits) == {remote.USER_AGENT}, hits
    print("  ✓ heartbeat keeps beating through a failure")


if __name__ == "__main__":
    test_times_file()
    test_lookup_and_overrides()
    test_reuse_last_year()
    test_next_prayer()
    test_athan_files()
    test_heartbeat()
    print("all good ✅")
