#!/usr/bin/env python3
"""Self-check for remote playback: python3 test_remote.py

No audio and no network: a fake media-center and WorkOS run on 127.0.0.1, and the
"player" is a small python process that sleeps, so stopping and killing it is real.
"""
import json
import logging
import os
import shutil
import types
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import remote

FIXTURES = json.load(open(Path(__file__).parent / "docs" / "remote-playback.json"))
SECRET, TOKEN_PREFIX = "s3cret-value", "tok-"

# Logs its arguments, then sleeps FAKE_SECONDS and exits FAKE_EXIT. FAKE_STUBBORN ignores TERM.
PLAYER = [sys.executable, "-c", """
import os, signal, sys, time
if os.environ.get("FAKE_STUBBORN"):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
open(os.environ["FAKE_LOG"], "a").write(" ".join(sys.argv[1:]) + "\\n")
time.sleep(float(os.environ.get("FAKE_SECONDS", "30")))
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
"""]

LOGS: list[str] = []


class _Capture(logging.Handler):
    def emit(self, record):
        LOGS.append(record.getMessage())


logging.getLogger("athan").addHandler(_Capture())


def iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def wait_for(pred, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.02)
    raise AssertionError("timed out")


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _json(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _cloudflare(self):
        """media.hasna.io sits behind Cloudflare, which turns urllib's default agent away."""
        if self.headers.get("User-Agent", "").startswith("Python-urllib"):
            self._json(403, {"detail": "error code: 1010"})
            return True
        return False

    def do_POST(self):
        s = self.server
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self._cloudflare():
            return
        if self.path == "/oauth2/token":
            form = urllib.parse.parse_qs(body.decode())
            assert form["grant_type"] == ["client_credentials"] and form["client_secret"] == [SECRET]
            s.tokens += 1
            return self._json(200, {"access_token": f"{TOKEN_PREFIX}{s.tokens}",
                                    "expires_in": s.expires_in, "token_type": "bearer"})
        s.syncs.append((self.headers.get("Authorization"), json.loads(body)))
        if s.unauthorized:
            s.unauthorized -= 1
            return self._json(401, {"detail": "unauthenticated"})
        req = json.loads(body)
        reply = {"protocol_version": 1, "server_time": iso(s.now()), "poll_seconds": 2,
                 "acked": [a["command_id"] for a in req["acks"]],
                 "command": s.commands.pop(0) if s.commands else None}
        self._json(200, reply)

    def do_GET(self):
        s = self.server
        if self._cloudflare():
            return
        s.downloads.append(self.headers.get("Authorization"))
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/content")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", str(s.claimed_length or len(s.content)))
        self.end_headers()
        if s.slow:
            time.sleep(s.slow)
        self.wfile.write(s.content)


def serve():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    srv.tokens, srv.expires_in, srv.syncs, srv.downloads = 0, 3600, [], []
    srv.commands, srv.unauthorized, srv.content, srv.claimed_length, srv.slow = [], 0, b"ID3" * 100, 0, 0
    srv.skew = timedelta(0)
    srv.now = lambda: datetime.now(timezone.utc) + srv.skew
    srv.url = f"http://127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


class Env:
    """A temp dir, a fake server, a coordinator and a worker, with the player's env set."""

    def __init__(self, **worker_kw):
        self.tmp = Path(tempfile.mkdtemp())
        self.log = self.tmp / "player.log"
        os.environ.update(FAKE_LOG=str(self.log), FAKE_SECONDS="30", FAKE_EXIT="0")
        os.environ.pop("FAKE_STUBBORN", None)
        self.srv = serve()
        (self.tmp / "secret").write_text(SECRET + "\n")
        self.worker_kw = worker_kw
        self.coord = remote.Coordinator(player=PLAYER, grace=0.3)
        self.worker = self.new_worker()

    def new_worker(self):
        return remote.Worker(self.coord, self.srv.url, self.srv.url + "/oauth2/token",
                             "client_test", self.tmp / "secret", self.tmp / "state",
                             **self.worker_kw)

    def spawns(self) -> list:
        return self.log.read_text().splitlines() if self.log.exists() else []

    def play(self, gen=1, url="/content", expires_in=25, cid=None, media=None):
        cmd = dict(FIXTURES["sync_response_play"]["command"])
        # a fresh media id each time, so no test plays another's kept copy by accident
        cmd.update(command_id=cid or str(uuid.uuid4()), generation=gen, media_id=media or str(uuid.uuid4()),
                   content_url=self.srv.url + url, expires_at=iso(self.srv.now() + timedelta(seconds=expires_in)))
        return cmd

    def stop(self, target, gen):
        cmd = dict(FIXTURES["sync_response_stop"]["command"])
        cmd.update(command_id=str(uuid.uuid4()), generation=gen, target_command_id=target,
                   expires_at=iso(self.srv.now() + timedelta(seconds=25)))
        return cmd

    def send(self, cmd):
        """Deliver one command and run the sync that carries it."""
        self.srv.commands.append(cmd)
        self.worker.sync_once()
        return cmd

    def acks(self) -> dict:
        """The latest acknowledgement the server saw for each command."""
        seen = {}
        for _, body in self.srv.syncs:
            for a in body["acks"]:
                seen[a["command_id"]] = (a["outcome"], a["reason"])
        return seen

    def close(self):
        self.coord.shutdown()
        self.srv.shutdown()


def test_contract_matches_fixtures():
    assert list(remote.ACK_REASONS) == FIXTURES["ack_reasons"]
    assert list(remote.END_REASONS) == FIXTURES["end_reasons"]
    e = Env()
    e.worker.sync_once()
    sent = e.srv.syncs[0][1]
    want = FIXTURES["sync_request_idle"]
    assert set(sent) == set(want) and set(sent["playback"]) == set(want["playback"])
    assert sent["playback"] == dict(want["playback"]) and sent["report_seq"] == 1
    # The fixture's content_url is on media.hasna.io, not this server: refused, never fetched.
    cmd = e.send(dict(FIXTURES["sync_response_play"]["command"], generation=1))
    e.worker.sync_once()
    assert e.acks()[cmd["command_id"]] == ("failed", "bad_command") and not e.srv.downloads
    e.close()
    print("  ✓ shapes and codes match docs/remote-playback.json")


def test_play_to_the_end():
    e = Env()
    os.environ["FAKE_SECONDS"] = "0.2"
    cmd = e.send(e.play())
    wait_for(lambda: e.coord.snapshot()["state"] == "playing")
    snap = e.coord.snapshot()
    assert snap["source"] == "media_center" and snap["busy"] and snap["command_id"] == cmd["command_id"]
    assert 0 <= snap["position"] < 1, snap  # how far in, for Previous on media-center
    wait_for(lambda: e.coord.snapshot()["state"] == "idle")
    assert e.coord.last_end["reason"] == "finished"
    e.worker.sync_once()
    assert e.acks()[cmd["command_id"]] == ("applied", None)
    # Repeated delivery of a handled command re-sends the acknowledgement, never a second player.
    e.send(cmd)
    e.worker.sync_once()
    assert len(e.spawns()) == 1
    path = e.spawns()[0]
    assert path == str(e.tmp / "state" / "cache" / cmd["media_id"]) and TOKEN_PREFIX not in path
    assert not list((e.tmp / "state" / "downloads").iterdir()), "a partial download was left behind"
    assert Path(path).exists(), "the finished track is kept for next time"
    assert e.srv.downloads == [f"Bearer {TOKEN_PREFIX}1"], "content fetched with the M2M token"
    e.close()
    print("  ✓ play, natural end, duplicate delivery, cleanup")


def test_busy_is_rejected_and_never_replayed():
    e = Env()
    first = e.send(e.play(gen=1))
    wait_for(e.spawns)
    pid = e.coord.proc.pid
    second = e.send(e.play(gen=2))
    e.worker.sync_once()
    assert e.acks()[second["command_id"]] == ("rejected", "device_busy")
    assert e.coord.proc.pid == pid and e.coord.snapshot()["command_id"] == first["command_id"]
    e.coord.stop(first["command_id"])
    e.worker.sync_once()
    time.sleep(0.2)
    assert len(e.spawns()) == 1, "a rejected Play started later"
    e.close()
    print("  ✓ Play while busy is rejected and never replayed")


def ss(line):
    """The -ss position a player was started with, from its logged argv."""
    parts = line.split()
    return float(parts[parts.index("-ss") + 1]) if "-ss" in parts else None


def test_athan_pauses_and_resumes():
    e = Env()
    cmd = e.send(e.play(gen=1))
    wait_for(e.spawns)  # the player is up and running
    time.sleep(0.5)
    proc, during = e.coord.proc, {}

    def athan():
        during.update(e.coord.snapshot())
        during["killed"] = proc.poll() is not None
        busy = e.send(e.play(gen=2))  # a Play during the athan, with a paused session
        e.worker.sync_once()
        during["busy_ack"] = e.acks()[busy["command_id"]]
        os.environ["FAKE_SECONDS"] = "0.3"  # the resumed player ends on its own
        return "played"

    assert e.coord.native(athan) == "played"
    assert during["killed"], "remote player still running during the athan"
    assert during["source"] == "athan" and during["busy"] and during["command_id"] is None
    want = FIXTURES["sync_request_suspended"]["playback"]
    assert set(during) - {"killed", "busy_ack"} == set(want) and set(during["suspended"]) == set(want["suspended"])
    paused = during["suspended"]
    assert paused["command_id"] == cmd["command_id"] and 0.4 <= paused["position"] < 2, paused
    assert during["busy_ack"] == ("rejected", "device_busy")
    wait_for(lambda: len(e.spawns()) == 2)
    assert ss(e.spawns()[0]) is None and abs(ss(e.spawns()[1]) - paused["position"]) <= 0.1, e.spawns()
    assert e.spawns()[1].split()[-1] == e.spawns()[0].split()[-1], "resumed a different file"
    wait_for(lambda: e.coord.snapshot()["state"] == "idle")
    assert e.coord.last_end == {**e.coord.last_end, "command_id": cmd["command_id"], "reason": "finished"}
    assert e.coord.snapshot()["suspended"] is None
    # the track is kept for next time; nothing partial is left
    assert (e.tmp / "state" / "cache" / cmd["media_id"]).exists()
    assert not list((e.tmp / "state" / "downloads").iterdir())
    e.close()
    print("  ✓ the athan pauses remote playback, which resumes where it stopped")


def test_second_athan_keeps_counting():
    e = Env()
    e.send(e.play(gen=1))
    wait_for(e.spawns)
    time.sleep(0.4)
    e.coord.native(lambda: None)
    wait_for(lambda: len(e.spawns()) == 2)
    first = ss(e.spawns()[1])
    time.sleep(0.5)
    seen = {}
    e.coord.native(lambda: seen.update(e.coord.snapshot()["suspended"]))
    assert seen["position"] >= first + 0.4, (first, seen)  # counted from the -ss offset
    wait_for(lambda: len(e.spawns()) == 3)
    assert abs(ss(e.spawns()[2]) - seen["position"]) <= 0.1
    e.close()
    print("  ✓ a second athan saves the position counted from the resume point")


def test_athan_during_download():
    e = Env()
    e.srv.slow = 0.5
    e.send(e.play())
    assert e.coord.snapshot()["state"] == "starting"
    seen = {}

    def athan():
        time.sleep(0.9)  # outlasts the download
        seen["paused"] = e.coord.snapshot()["suspended"]
        seen["spawns"] = len(e.spawns())

    e.coord.native(athan)
    assert seen["paused"]["position"] is None and seen["spawns"] == 0, seen
    wait_for(e.spawns)  # the download finished during the athan; its track starts after it
    assert ss(e.spawns()[0]) is None and e.coord.snapshot()["state"] == "playing"
    assert e.coord.last_end is None
    e.close()
    print("  ✓ a download keeps going through the athan and plays after it")


def test_start_at():
    e = Env()
    e.send(dict(e.play(), start_at=42.5))
    wait_for(e.spawns)
    assert ss(e.spawns()[0]) == 42.5, e.spawns()
    assert 42.5 <= e.coord.snapshot()["position"] < 44, "position counts from the start point"
    e.close()
    # an athan during the download keeps the asked-for start, and plays from it afterwards
    e = Env()
    e.srv.slow = 0.5
    e.send(dict(e.play(), start_at=90))
    seen = {}
    e.coord.native(lambda: (time.sleep(0.9), seen.update(e.coord.snapshot()["suspended"])))
    assert seen["position"] == 90, seen
    wait_for(e.spawns)
    assert ss(e.spawns()[0]) == 90, e.spawns()
    e.close()
    e = Env()
    for gen, bad in enumerate(["12", -1, True, float("nan"), 86400], start=1):
        cmd = e.send(dict(e.play(gen=gen), start_at=bad))
        e.worker.sync_once()
        assert e.acks()[cmd["command_id"]] == ("failed", "bad_command"), bad
    assert not e.srv.downloads
    e.close()
    print("  ✓ a Play can start part-way in, through an athan during its download")


def test_pause_and_resume():
    e = Env()
    cmd = e.send(e.play(gen=1))
    wait_for(e.spawns)
    time.sleep(0.5)
    proc = e.coord.proc
    pause = e.send(dict(e.stop(cmd["command_id"], gen=2), action="pause"))
    e.worker.sync_once()
    assert e.acks()[pause["command_id"]] == ("applied", None)
    wait_for(lambda: proc.poll() is not None)  # its player is gone, the session is not
    snap = e.coord.snapshot()
    assert snap["state"] == "paused" and snap["busy"] and snap["command_id"] == cmd["command_id"]
    held = snap["position"]
    assert 0.4 <= held < 2, snap
    time.sleep(0.3)
    assert e.coord.snapshot()["position"] == held, "the place moved while paused"
    busy = e.send(e.play(gen=3))  # a paused speaker is still taken
    e.worker.sync_once()
    assert e.acks()[busy["command_id"]] == ("rejected", "device_busy")
    # an athan while paused plays, and the track is still paused after it
    e.coord.native(lambda: None)
    time.sleep(0.2)
    assert e.coord.snapshot()["state"] == "paused" and len(e.spawns()) == 1
    e.send(dict(e.stop(cmd["command_id"], gen=4), action="resume"))
    wait_for(lambda: len(e.spawns()) == 2)
    assert abs(ss(e.spawns()[1]) - held) <= 0.1, e.spawns()
    assert e.coord.snapshot()["state"] == "playing"
    stale = e.send(dict(e.stop(str(uuid.uuid4()), gen=5), action="pause"))
    e.worker.sync_once()
    assert e.acks()[stale["command_id"]] == ("rejected", "stale_stop")
    # paused during the athan: it stays paused when the athan ends
    e.coord.native(lambda: e.coord.pause(cmd["command_id"]))
    time.sleep(0.2)
    assert e.coord.snapshot()["state"] == "paused" and len(e.spawns()) == 2
    e.send(e.stop(cmd["command_id"], gen=6))  # Stop ends a paused session
    wait_for(lambda: e.coord.snapshot()["state"] == "idle")
    assert e.coord.last_end["reason"] == "stopped" and len(e.spawns()) == 2
    e.close()
    print("  ✓ pause keeps the place, through an athan too; resume carries on; stop ends it")


def test_download_progress():
    e = Env()
    e.srv.content, e.srv.slow = b"x" * (300 * 1024), 0.3
    seen = []
    real = e.coord.downloading
    e.coord.downloading = lambda cid, got: (seen.append(got), real(cid, got))
    e.send(e.play())
    wait_for(lambda: e.coord.snapshot()["state"] == "starting")
    assert e.coord.snapshot()["download"] is None  # nothing in yet
    wait_for(e.spawns)
    total = 300 * 1024
    assert seen[-1] is None and seen[-2] == (total, total) and len(seen) >= 5, seen
    assert e.coord.snapshot()["download"] is None, "progress cleared once it is in"
    e.close()
    print("  ✓ download progress is reported while it runs")


def test_kept_tracks():
    e = Env()
    os.environ["FAKE_SECONDS"] = "0.1"
    media = str(uuid.uuid4())
    e.send(e.play(gen=1, media=media))
    wait_for(lambda: len(e.spawns()) == 1 and e.coord.snapshot()["state"] == "idle")
    kept = e.tmp / "state" / "cache" / media
    os.utime(kept, (1, 1))  # as if last played long ago
    e.send(e.play(gen=2, media=media))  # the same track again: no download
    wait_for(lambda: len(e.spawns()) == 2 and e.coord.snapshot()["state"] == "idle")
    assert len(e.srv.downloads) == 1 and e.spawns()[1] == str(kept), e.spawns()
    assert time.time() - kept.stat().st_mtime < 60, "playing it again keeps it another 30 days"

    # unplayed for 30 days: swept, unless the speaker holds it right now
    stale, held = e.tmp / "state" / "cache" / str(uuid.uuid4()), e.tmp / "state" / "cache" / str(uuid.uuid4())
    for f in (stale, held):
        f.write_bytes(b"x")
        os.utime(f, (time.time() - 31 * 86400,) * 2)
    e.coord.media_id = held.name
    e.worker.sweep()
    assert not stale.exists() and held.exists() and kept.exists()

    # short of room: the least recently played go first, never the one in use
    newer = e.tmp / "state" / "cache" / str(uuid.uuid4())
    newer.write_bytes(b"x")
    os.utime(kept, (time.time() - 5 * 86400,) * 2)
    cache, real = e.tmp / "state" / "cache", remote.shutil.disk_usage
    files = len(list(cache.iterdir()))
    # each file dropped frees 100 bytes; a 100-byte download needs exactly one gone
    remote.shutil.disk_usage = lambda _: types.SimpleNamespace(free=100 * (files - len(list(cache.iterdir()))))
    e.worker.min_free = 0
    try:
        e.worker.sweep(need=100)
    finally:
        remote.shutil.disk_usage = real
    assert not kept.exists() and newer.exists() and held.exists(), "oldest first, never the one in use"
    e.coord.media_id = None
    e.close()
    print("  ✓ tracks are kept: replayed without a download, swept after 30 days unplayed or for room")


def test_stop_during_the_athan_cancels_the_resume():
    e = Env()
    cmd = e.send(e.play(gen=1))
    wait_for(e.spawns)
    acks = {}

    def athan():
        stop = e.send(e.stop(cmd["command_id"], gen=2))
        e.worker.sync_once()
        acks.update(e.acks())
        acks["source"] = e.coord.snapshot()["source"]
        acks["stop"] = stop["command_id"]
        return "athan finished"

    assert e.coord.native(athan) == "athan finished"
    assert acks[acks["stop"]] == ("applied", None) and acks["source"] == "athan"
    time.sleep(0.3)
    assert len(e.spawns()) == 1, "a stopped session resumed"
    assert e.coord.last_end == {**e.coord.last_end, "command_id": cmd["command_id"], "reason": "stopped"}
    assert e.coord.snapshot()["state"] == "idle" and e.coord.owner is None
    e.close()
    print("  ✓ Stop during the athan cancels the resume and leaves the athan alone")


def test_resume_that_cannot_start():
    e = Env()
    cmd = e.send(e.play(gen=1))
    wait_for(e.spawns)
    time.sleep(0.2)
    path = Path(e.spawns()[0].split()[-1])
    e.coord.native(lambda: path.unlink())  # the file is gone by the time it should resume
    wait_for(lambda: e.coord.last_end)
    assert e.coord.last_end == {**e.coord.last_end, "command_id": cmd["command_id"],
                                "reason": "preempted_by_athan"}
    assert len(e.spawns()) == 1 and e.coord.snapshot()["state"] == "idle"
    e.close()
    print("  ✓ a resume that cannot start ends as preempted_by_athan")


def test_stop_targets_one_session():
    e = Env()
    os.environ["FAKE_STUBBORN"] = "1"  # ignores TERM, so this also covers the kill
    cmd = e.send(e.play(gen=1))
    wait_for(e.spawns)  # up, and already ignoring TERM
    proc = e.coord.proc
    stale = e.send(e.stop(str(uuid.uuid4()), gen=2))
    assert proc.poll() is None, "a Stop for another session touched this one"
    stop = e.send(e.stop(cmd["command_id"], gen=3))
    e.worker.sync_once()
    assert proc.poll() is not None and e.coord.last_end["reason"] == "stopped"
    assert e.acks()[stale["command_id"]] == ("rejected", "stale_stop")
    assert e.acks()[stop["command_id"]] == ("applied", None)
    # A remote Stop can never end the athan.
    e.coord.native(lambda: assert_(not e.coord.stop("athan") and not e.coord.stop(None)))
    e.close()
    print("  ✓ Stop ends only its session, kills a stubborn player, never the athan")


def assert_(cond):
    assert cond


def test_races():
    coord = remote.Coordinator(player=PLAYER)
    wins = []
    go = threading.Barrier(8)

    def play(i):
        go.wait()
        if coord.reserve(f"cmd{i}", "m"):
            wins.append(i)

    threads = [threading.Thread(target=play, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(wins) == 1, wins
    # A Play racing the athan: while the athan plays, nothing remote holds the speaker.
    coord.finish(f"cmd{wins[0]}", "stopped")
    for _ in range(50):
        go, seen = threading.Barrier(2), []
        t = threading.Thread(target=lambda: (go.wait(), coord.reserve("r", "m")))
        t.start()
        go.wait()
        coord.native(lambda: seen.append(coord.snapshot()["source"]))
        t.join()
        assert seen == ["athan"], seen
        coord.finish("r", "stopped")  # a Play that came after the athan ended
        assert coord.owner is None
    # A late exit from an old player never clears the new session.
    assert coord.reserve("new", "m")
    coord.finish("old", "finished")
    coord.finish("new", "finished", proc=object())
    assert coord.owner == "new"
    print("  ✓ races: one Play wins, Play vs athan, stale exits")


def test_expired_and_unparseable():
    e = Env()
    e.srv.skew = timedelta(seconds=120)  # the server's clock decides, not ours
    late = e.play(gen=1)
    late["expires_at"] = iso(datetime.now(timezone.utc) + timedelta(seconds=30))
    e.send(late)
    e.srv.skew = timedelta(0)
    junk = e.send({"command_id": str(uuid.uuid4()), "generation": 2, "action": "reboot",
                   "expires_at": iso(e.srv.now() + timedelta(seconds=25))})
    e.worker.sync_once()
    assert e.acks()[late["command_id"]] == ("rejected", "expired")
    assert e.acks()[junk["command_id"]] == ("failed", "bad_command")
    assert not e.spawns()
    e.close()
    print("  ✓ expired by server time, and unknown actions, never start")


def test_crash_recovery():
    e = Env()
    cmd = e.send(e.play(gen=5))
    wait_for(e.spawns)
    e.coord.proc.kill()  # the process "dies"; the state file still says a session was live
    e.coord.owner = e.coord.proc = None
    e.coord = remote.Coordinator(player=PLAYER, grace=0.3)
    e.worker = e.new_worker()
    assert e.coord.last_end["reason"] == "crashed" and e.coord.last_end["command_id"] == cmd["command_id"]
    e.send(cmd)  # the server repeats it: no second player, the old acknowledgement again
    e.send(e.play(gen=3))  # older than one already handled: never started
    time.sleep(0.2)
    assert len(e.spawns()) == 1, e.spawns()
    e.worker.sync_once()
    assert e.acks()[cmd["command_id"]] == ("applied", None)
    e.close()
    print("  ✓ restart reports the lost session as crashed and replays nothing")


def test_download_limits():
    e = Env(max_bytes=200)
    cmd = e.send(e.play(gen=1))
    wait_for(lambda: e.coord.last_end)
    assert e.coord.last_end == {**e.coord.last_end, "command_id": cmd["command_id"], "reason": "too_large"}
    e.worker.max_bytes = 10 ** 9
    e.send(e.play(gen=2, url="/redirect"))  # would carry the token elsewhere: refused
    wait_for(lambda: e.coord.last_end["reason"] == "download_failed")
    e.srv.claimed_length = 10_000  # promised more than it sent
    short = e.send(e.play(gen=3))
    wait_for(lambda: e.coord.last_end["command_id"] == short["command_id"])
    assert e.coord.last_end["reason"] == "download_failed"
    e.srv.claimed_length, e.worker.min_free = 0, 10 ** 15
    e.send(e.play(gen=4))
    wait_for(lambda: e.coord.last_end["reason"] == "no_disk_space")
    assert not e.spawns() and not list((e.tmp / "state" / "downloads").iterdir())
    e.close()
    print("  ✓ size, disk, redirect and short-body limits")


def test_tokens_and_outage():
    e = Env()
    e.srv.expires_in = 0  # already due for renewal: every call fetches anew
    e.worker.sync_once()
    e.worker.sync_once()
    assert e.srv.tokens == 2
    e.srv.expires_in, e.srv.unauthorized = 3600, 1  # revoked: drop it and fetch a fresh one
    try:
        e.worker.sync_once()
        raise AssertionError("401 not raised")
    except remote.urllib.error.HTTPError as err:
        assert err.code == 401
    e.worker.sync_once()
    assert e.srv.tokens == 4 and e.srv.syncs[-1][0] == f"Bearer {TOKEN_PREFIX}4"
    # Outage: the loop keeps going and the athan path never waits on the network.
    e.srv.shutdown()
    e.srv.server_close()
    stop = threading.Event()
    t = threading.Thread(target=e.worker.run, args=(stop,), daemon=True)
    t.start()
    time.sleep(0.3)
    started = time.monotonic()
    assert e.coord.native(lambda: "ok") == "ok" and time.monotonic() - started < 0.1
    assert t.is_alive()
    stop.set()
    t.join(5)
    secrets = [m for m in LOGS if TOKEN_PREFIX in m or SECRET in m]
    assert not secrets, secrets
    print("  ✓ token renewal, revocation, outage, nothing secret logged")


def test_unconfigured_is_off():
    import config
    saved = config.MEDIA_CENTER_URL
    config.MEDIA_CENTER_URL = ""
    try:
        assert remote.start_worker() is None
    finally:
        config.MEDIA_CENTER_URL = saved
    print("  ✓ off when unconfigured")


if __name__ == "__main__":
    test_contract_matches_fixtures()
    test_play_to_the_end()
    test_busy_is_rejected_and_never_replayed()
    test_athan_pauses_and_resumes()
    test_second_athan_keeps_counting()
    test_athan_during_download()
    test_start_at()
    test_pause_and_resume()
    test_download_progress()
    test_kept_tracks()
    test_stop_during_the_athan_cancels_the_resume()
    test_resume_that_cannot_start()
    test_stop_targets_one_session()
    test_races()
    test_expired_and_unparseable()
    test_crash_recovery()
    test_download_limits()
    test_tokens_and_outage()
    test_unconfigured_is_off()
    print("all good ✅")
