"""
Remote playback from media-center. Protocol: docs/remote-playback.md.

One Coordinator owns the speaker, and every player goes through it. The athan always
wins: native() pauses remote audio before it plays, without waiting, and the track resumes
where it stopped once the athan ends. A remote Play only ever takes an idle speaker and
never stops anything. The Worker polls media-center over HTTPS, downloads a
track to a private file and plays it through the Coordinator. Standard library only.
"""
from __future__ import annotations

import http.client
import json
import logging
import os
import random
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

LOG = logging.getLogger("athan.remote")

PROTOCOL = 1
PLAYER = ["ffplay", "-nodisp", "-autoexit", "-loglevel", "error"]
GRACE_SECONDS = 2.0  # a remote player gets this long to exit before SIGKILL
# Cloudflare refuses urllib's default "Python-urllib/3.x" with error 1010, so name ourselves.
USER_AGENT = "athan-pi/1"
MAX_BACKOFF = 30
DOWNLOAD_TIMEOUT = 1800  # a big track over the Pi's Wi-Fi and the tunnel takes minutes
MIN_FREE_BYTES = 200 * 1024 * 1024
CACHE_DAYS = 30  # a kept track goes once it has not played for this long
KEEP_ACKS = 50  # acknowledgements remembered on disk, for re-sending to a repeated command

# The codes the protocol allows, checked against docs/remote-playback.json by the tests.
ACK_REASONS = ("device_busy", "expired", "stale_stop", "bad_command")
END_REASONS = ("finished", "stopped", "preempted_by_athan", "download_failed", "too_large",
               "no_disk_space", "timeout", "player_failed", "shutdown", "crashed")


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(s: str) -> float:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


class Coordinator:
    """Who has the speaker: None, "athan", or a remote command id.
    ponytail: a threading lock, because the scheduler and the worker share one process.
    A player in another process would need a file lock instead."""

    def __init__(self, player=PLAYER, grace: float = GRACE_SECONDS):
        self._lock = threading.Lock()
        self._cv = threading.Condition(self._lock)  # wakes a session waiting out an athan
        self.player = list(player)
        self.grace = grace
        self.on_end = None  # called with each last_end, outside the lock
        self.owner: str | None = None
        self.media_id: str | None = None
        self.proc: subprocess.Popen | None = None
        self.started = self.offset = 0.0  # the running player's monotonic start and its -ss
        self.resume_at: float | None = None  # where a session given back by the athan restarts
        self.suspended: dict | None = None  # the remote session the athan paused
        self.paused = False  # the remote session was paused from media-center; it keeps its place
        self.got: tuple[int, int] | None = None  # bytes downloaded so far, of how many (0: unknown)
        self.cancel = threading.Event()
        self.error: str | None = None
        self.last_end: dict | None = None

    def snapshot(self) -> dict:
        with self._lock:
            owner, media, proc, error, last_end, susp, paused, got = (
                self.owner, self.media_id, self.proc, self.error, self.last_end, self.suspended,
                self.paused, self.got)
            # how far into the track: counted from where this player started (its -ss)
            at = self.offset + (time.monotonic() - self.started) if proc else (
                self.resume_at if paused else None)
        remote = owner not in (None, "athan")
        if owner == "athan":
            state, source = "playing", "athan"
        elif remote:
            state, source = ("paused" if paused else "playing" if proc else "starting"), "media_center"
        else:
            state, source = ("error" if error else "idle"), "none"
        pos = susp and susp["position"]
        return {
            "state": state, "source": source,
            "busy": not (state == "idle" and source == "none"),
            "command_id": owner if remote else None,
            "media_id": media if remote else None,
            "error": error, "last_end": last_end,
            "suspended": susp and {"command_id": susp["command_id"], "media_id": susp["media_id"],
                                   "position": None if pos is None else round(pos, 1)},
            "position": round(at, 1) if remote and at is not None else None,
            "download": {"received": got[0], "total": got[1] or None} if remote and got else None,
        }

    def native(self, play):
        """Run the athan's player. Remote audio is stopped first, without waiting, and its
        position kept; a download keeps going. When the athan ends the remote session gets
        the speaker back and resumes from where it was."""
        with self._lock:
            victim = self.owner if self.owner not in (None, "athan") else None
            proc = self.proc
            if victim:
                # still downloading: it starts where the Play asked, once it gets the speaker back
                pos = self.offset + (time.monotonic() - self.started) if proc else self.resume_at
                self.suspended = {"command_id": victim, "media_id": self.media_id,
                                  "position": pos, "cancel": self.cancel, "paused": self.paused}
            self.owner, self.media_id, self.proc, self.paused = "athan", None, None, False
        if victim:
            LOG.info("🕌 Pausing remote playback for the athan")
            if proc:
                self._kill(proc)
        try:
            return play()
        finally:
            with self._cv:
                self.owner, s, self.suspended = None, self.suspended, None
                if s and not s["cancel"].is_set():  # not stopped meanwhile: give it back
                    self.owner, self.media_id, self.cancel = s["command_id"], s["media_id"], s["cancel"]
                    self.resume_at, self.paused = s["position"], s["paused"]  # still paused if it was
                self._cv.notify_all()

    def reserve(self, command_id: str, media_id: str, start_at: float | None = None) -> threading.Event | None:
        """Take an idle speaker for a remote Play, or None when anything at all holds it,
        a session paused for the athan included. `start_at` is the second it starts from."""
        with self._lock:
            if self.owner is not None or self.suspended or self.error:
                return None
            self.owner, self.media_id, self.proc = command_id, media_id, None
            self.resume_at, self.paused, self.got = start_at, False, None
            self.cancel = threading.Event()
            return self.cancel

    def run(self, command_id: str, path: Path, cancel: threading.Event) -> None:
        """Play a reserved, downloaded session to its end: through any athan pauses, each
        time resuming where it stopped. Its own process group, so a stop reaches only it.
        Returns once the session is over, whoever ended it."""
        end, first = None, True
        while end is None:
            with self._cv:
                while not cancel.is_set() and (self.owner != command_id or self.paused):
                    if self.owner != command_id:
                        s = self.suspended
                        if not (s and s["command_id"] == command_id):
                            return  # ended or replaced while it was not playing
                    self._cv.wait()  # the athan has the speaker, or someone paused it
                if cancel.is_set():
                    return
                pos, self.resume_at = self.resume_at or 0.0, None
                args = [*self.player, *(["-ss", f"{pos:.1f}"] if pos > 0 else []), str(path)]
                try:
                    if not path.exists():
                        raise OSError("download is gone")
                    proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                            stderr=subprocess.DEVNULL, start_new_session=True)
                except OSError:
                    self.owner = self.media_id = None
                    end = self._record(command_id, "player_failed" if first else "preempted_by_athan")
                    break
                self.proc, self.started, self.offset = proc, time.monotonic(), pos
            LOG.info("▶️ Remote playback %s %s%s", command_id, "started" if first else "resumed",
                     f" at {pos:.1f}s" if pos else "")
            first = False
            rc = proc.wait()
            with self._cv:
                if self.owner == command_id and self.proc is proc and not cancel.is_set():
                    self.owner = self.media_id = self.proc = None
                    end = self._record(command_id, "finished" if rc == 0 else "player_failed")
                # otherwise the athan or a pause stopped it (loop and wait) or a stop ended it
        self._notify(end)

    def pause(self, command_id: str) -> bool:
        """Pause the named remote session: its player stops and its place is kept, as for
        the athan, and the speaker stays its own. Still downloading, it just will not start.
        Paused while the athan plays, it stays paused once the athan ends."""
        with self._cv:
            s = self.suspended
            if command_id and s and s["command_id"] == command_id:
                s["paused"] = True
                return True
            if command_id in (None, "athan") or self.owner != command_id or self.cancel.is_set():
                return False
            proc, self.proc, self.paused = self.proc, None, True
            if proc:
                self.resume_at = self.offset + (time.monotonic() - self.started)
        if proc:
            LOG.info("⏸️ Remote playback %s paused at %.1fs", command_id, self.resume_at)
            self._kill(proc)
        return True

    def resume(self, command_id: str) -> bool:
        """Carry the named session on from where it was paused; during the athan, once the
        athan ends."""
        with self._cv:
            s = self.suspended
            if command_id and s and s["command_id"] == command_id:
                s["paused"] = False
                return True
            if command_id in (None, "athan") or self.owner != command_id or self.cancel.is_set():
                return False
            self.paused = False
            self._cv.notify_all()
            return True

    def downloading(self, command_id: str, got: tuple[int, int] | None) -> None:
        """How far the session's download is, for the report; None once it is over."""
        with self._lock:
            s = self.suspended
            if self.owner == command_id or (s and s["command_id"] == command_id):
                self.got = got

    def finish(self, command_id: str, reason: str, proc=None) -> None:
        """A remote session ended. A late call for a session already stopped or replaced
        changes nothing. A session paused for the athan can end too (its download failed)."""
        with self._cv:
            s = self.suspended
            if proc is None and s and s["command_id"] == command_id:
                self.suspended = None
            elif self.owner != command_id or (proc is not None and self.proc is not proc):
                return
            else:
                self.owner = self.media_id = self.proc = None
            end = self._record(command_id, reason)
            self._cv.notify_all()
        self._notify(end)

    def stop(self, command_id: str | None, reason: str = "stopped") -> bool:
        """Stop the named remote session, paused for the athan or not. Anything else, the
        athan included, is untouched. The speaker stays reserved until the player is gone."""
        with self._cv:
            s = self.suspended
            if command_id and s and s["command_id"] == command_id:
                s["cancel"].set()  # no resume, and a running download stops
                self.suspended = None
                end = self._record(command_id, reason)
                self._cv.notify_all()
            elif command_id in (None, "athan") or self.owner != command_id or self.cancel.is_set():
                return False
            else:
                self.cancel.set()
                proc, end = self.proc, None
        if end:
            self._notify(end)
            return True
        if proc:
            self._kill(proc)
        self.finish(command_id, reason)
        return True

    def shutdown(self) -> None:
        with self._lock:
            paused = self.suspended and self.suspended["command_id"]
        self.stop(paused, "shutdown")
        self.stop(self.owner, "shutdown")

    def _kill(self, proc: subprocess.Popen) -> None:
        """Our own process group only, never by name: TERM, a short wait, then KILL."""
        for sig, wait in ((signal.SIGTERM, self.grace), (signal.SIGKILL, 5)):
            try:
                os.killpg(proc.pid, sig)
            except (ProcessLookupError, PermissionError):
                return
            try:
                proc.wait(timeout=wait)
                return
            except subprocess.TimeoutExpired:
                continue

    def _record(self, command_id: str, reason: str) -> dict:
        assert reason in END_REASONS, reason
        self.last_end = {"command_id": command_id, "reason": reason, "at": utcnow()}
        return self.last_end

    def _notify(self, end) -> None:
        if end and self.on_end:
            self.on_end(end)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib would carry the Authorization header to wherever a redirect points."""

    def redirect_request(self, *args, **kwargs):
        return None


class Worker:
    """Polls media-center, acknowledges commands and runs them through the Coordinator."""

    def __init__(self, coord: Coordinator, base_url: str, token_url: str, client_id: str,
                 secret_file: Path, state_dir: Path, max_bytes: int = 1024 * 1024 * 1024,
                 download_timeout: float = DOWNLOAD_TIMEOUT, min_free: int = MIN_FREE_BYTES):
        self.coord, self.base, self.token_url = coord, base_url.rstrip("/"), token_url
        self.client_id, self.secret_file = client_id, Path(secret_file)
        self.max_bytes, self.download_timeout, self.min_free = max_bytes, download_timeout, min_free
        self.opener = urllib.request.build_opener(_NoRedirect)
        self.boot_id, self.seq, self.poll = str(uuid.uuid4()), 0, 2
        self._lock = threading.Lock()
        self._token: tuple[str, float] | None = None
        self._clock: tuple[float, float] | None = None  # (server epoch, local monotonic)

        self.state_file = Path(state_dir) / "remote-state.json"
        self.downloads = Path(state_dir) / "downloads"
        self.downloads.mkdir(parents=True, exist_ok=True)
        os.chmod(state_dir, 0o700)
        os.chmod(self.downloads, 0o700)
        for leftover in self.downloads.iterdir():  # a crash mid-download leaves these
            leftover.unlink()
        # finished downloads, kept by media id so playing one again needs no download;
        # a file's mtime is when it last played
        self.cache = Path(state_dir) / "cache"
        self.cache.mkdir(exist_ok=True)
        os.chmod(self.cache, 0o700)
        self.sweep()

        self.state = self._load()
        if self.state["session"]:
            # The worker died while a session was live. Report it, never replay it.
            self.state["last_end"] = {"command_id": self.state["session"], "reason": "crashed",
                                      "at": utcnow()}
            self.state["session"] = None
            self._save()
        coord.last_end = self.state["last_end"]
        coord.on_end = self._ended
        if not shutil.which(coord.player[0]):
            coord.error = "player_missing"

    # --- persistence ---

    def _load(self) -> dict:
        state = {"high_water": 0, "acks": {}, "pending": [], "session": None, "last_end": None}
        try:
            state.update(json.loads(self.state_file.read_text()))
        except (OSError, ValueError):
            pass
        return state

    def _save(self) -> None:
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state))
        os.replace(tmp, self.state_file)

    def _ack(self, cid: str, gen: int, outcome: str, reason: str | None, session=None) -> None:
        """Recorded on disk before anything it allows starts."""
        assert reason is None or reason in ACK_REASONS, reason
        with self._lock:
            s = self.state
            s["high_water"] = max(s["high_water"], gen)
            s["acks"][cid] = {"command_id": cid, "generation": gen, "outcome": outcome,
                              "reason": reason}
            for old in list(s["acks"])[:-KEEP_ACKS]:
                if old not in s["pending"]:
                    del s["acks"][old]
            if cid not in s["pending"]:
                s["pending"].append(cid)
            if session:
                s["session"] = session
            self._save()
        LOG.info("📨 Command %s: %s%s", cid, outcome, f" ({reason})" if reason else "")

    def _ended(self, end: dict) -> None:
        with self._lock:
            if self.state["session"] == end["command_id"]:
                self.state["session"] = None
            self.state["last_end"] = end
            self._save()
        LOG.info("⏹️ Remote session %s ended: %s", end["command_id"], end["reason"])

    # --- HTTP ---

    def _bearer(self) -> str:
        """A WorkOS M2M access token, fetched with client credentials and renewed a minute
        before it expires. The secret is read from its file each time, so rotating it needs
        no restart."""
        if self._token and time.monotonic() < self._token[1]:
            return self._token[0]
        form = urllib.parse.urlencode({
            "grant_type": "client_credentials", "client_id": self.client_id,
            "client_secret": self.secret_file.read_text().strip(),
        }).encode()
        req = urllib.request.Request(self.token_url, data=form, method="POST", headers={
            "Content-Type": "application/x-www-form-urlencoded", "User-Agent": USER_AGENT})
        with self.opener.open(req, timeout=15) as r:
            body = json.load(r)
        ttl = int(body.get("expires_in", 300))
        self._token = (body["access_token"], time.monotonic() + ttl - min(60, ttl / 2))
        return self._token[0]

    def _open(self, url: str, body=None, timeout: float = 15):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method="POST" if data else "GET", headers={
            "Authorization": f"Bearer {self._bearer()}", "Content-Type": "application/json",
            "User-Agent": USER_AGENT})
        try:
            return self.opener.open(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            if e.code == 401:
                self._token = None  # revoked or expired early: fetch a fresh one next time
            raise

    def same_origin(self, url: str) -> bool:
        a, b = urllib.parse.urlsplit(url), urllib.parse.urlsplit(self.base)
        return (a.scheme, a.hostname, a.port) == (b.scheme, b.hostname, b.port)

    def server_now(self) -> float:
        if not self._clock:
            return time.time()
        epoch, mono = self._clock
        return epoch + (time.monotonic() - mono)

    # --- the loop ---

    def run(self, stop: threading.Event) -> None:
        delay = 0.0
        while not stop.is_set():
            if time.monotonic() - self._swept > 3600:
                self.sweep()
            try:
                self.sync_once()
                delay, wait = 0.0, self.poll
            except Exception as e:  # never let the worker die, and never reach the scheduler
                delay = min(MAX_BACKOFF, max(self.poll, delay * 2))
                wait = random.uniform(delay / 2, delay)
                code = getattr(e, "code", None)
                LOG.warning("📡 Sync failed (%s), retrying in %.0fs",
                            f"HTTP {code}" if code else type(e).__name__, wait)
            stop.wait(wait)

    def sync_once(self) -> None:
        with self._lock:
            acks = [self.state["acks"][c] for c in self.state["pending"]]
        self.seq += 1
        body = {"protocol_version": PROTOCOL, "boot_id": self.boot_id, "report_seq": self.seq,
                "playback": self.coord.snapshot(), "acks": acks}
        with self._open(self.base + "/media/remote/device/sync", body) as r:
            reply = json.load(r)
        self._clock = (parse_ts(reply["server_time"]), time.monotonic())
        self.poll = min(MAX_BACKOFF, max(1, int(reply.get("poll_seconds") or 2)))
        confirmed = set(reply.get("acked") or [])
        if confirmed:
            with self._lock:
                self.state["pending"] = [c for c in self.state["pending"] if c not in confirmed]
                self._save()
        if reply.get("command"):
            self.handle(reply["command"])

    def handle(self, cmd: dict) -> None:
        try:
            cid = str(uuid.UUID(cmd["command_id"]))
            gen = int(cmd["generation"])
        except (KeyError, TypeError, ValueError):
            LOG.warning("⚠️ Ignoring a command without an id or generation")
            return
        with self._lock:
            seen = gen <= self.state["high_water"]
            known = cid in self.state["acks"]
            if seen and known and cid not in self.state["pending"]:
                self.state["pending"].append(cid)  # it was repeated: say the same thing again
                self._save()
        if seen:
            if not known:  # older than one already handled, and forgotten: never start it
                self._ack(cid, gen, "rejected", "expired")
            return

        action = cmd.get("action")
        try:
            expires = parse_ts(cmd["expires_at"])
            if action == "play":
                media = str(uuid.UUID(cmd["media_id"]))
                url = cmd["content_url"]
                assert isinstance(url, str) and self.same_origin(url)
                start_at = cmd.get("start_at")  # optional: carry on where a phone or browser was
                assert start_at is None or (type(start_at) in (int, float) and 0 <= start_at < 86400)
            elif action in ("stop", "pause", "resume"):
                target = str(uuid.UUID(cmd["target_command_id"]))
            else:
                raise ValueError(action)
        except (AssertionError, KeyError, TypeError, ValueError):
            return self._ack(cid, gen, "failed", "bad_command")
        if self.server_now() >= expires:
            return self._ack(cid, gen, "rejected", "expired")

        if action != "play":
            done = {"stop": self.coord.stop, "pause": self.coord.pause, "resume": self.coord.resume}[action](target)
            # stale_stop: the target is not the current session, for a Pause or Resume too
            return self._ack(cid, gen, "applied" if done else "rejected", None if done else "stale_stop")

        cancel = self.coord.reserve(cid, media, start_at)
        if cancel is None:
            return self._ack(cid, gen, "rejected", "device_busy")
        self._ack(cid, gen, "applied", None, session=cid)
        threading.Thread(target=self._play, args=(cid, url, cancel, media), daemon=True,
                         name=f"remote-{cid[:8]}").start()

    def _play(self, cid: str, url: str, cancel: threading.Event, media: str) -> None:
        kept = self.cache / media  # media is a parsed UUID, so this stays inside the cache
        try:
            if kept.exists():
                LOG.info("💾 Remote playback %s from the Pi's own copy", cid)
                path, reason = kept, None
            else:
                path, reason = self._download(url, cancel, cid)
                self.coord.downloading(cid, None)
                if path:  # whole and checked: keep it for next time
                    path = path.replace(kept)
            if cancel.is_set():
                return  # stopped; whoever did it recorded why
            if reason:
                return self.coord.finish(cid, reason)
            os.utime(path)  # played now, so it stays another CACHE_DAYS
            # the file outlives the session, so a pause or the athan can resume from it
            self.coord.run(cid, path, cancel)
        except Exception:
            LOG.exception("❌ Remote playback %s failed", cid)
            self.coord.finish(cid, "download_failed")

    def _in_use(self) -> set[str]:
        """Media the speaker holds now, playing or paused: never swept."""
        with self.coord._lock:
            s = self.coord.suspended
            return {m for m in (self.coord.media_id, s and s["media_id"]) if m}

    def sweep(self, need: int = 0) -> None:
        """Drop kept tracks not played for CACHE_DAYS. With `need`, also the least recently
        played ones until that many more bytes fit above MIN_FREE_BYTES."""
        self._swept = time.monotonic()
        keep, old = self._in_use(), time.time() - CACHE_DAYS * 86400
        kept = []
        for f in self.cache.iterdir():
            try:
                kept.append((f.stat().st_mtime, f))
            except OSError:
                pass
        for played, f in sorted(kept):
            short = need and shutil.disk_usage(self.cache).free - need < self.min_free
            if f.name not in keep and (played < old or short):
                f.unlink(missing_ok=True)
                LOG.info("🧹 Dropped the Pi's copy of %s (%s)", f.name, "room" if short else "unplayed 30 days")

    def _download(self, url: str, cancel: threading.Event, cid: str = "") -> tuple[Path | None, str | None]:
        """The whole file, into the private directory. The token stays in this process: the
        player only ever sees a local path."""
        part = None
        try:
            with self._open(url, timeout=30) as r:
                size = int(r.headers.get("Content-Length") or 0)
                if size > self.max_bytes:
                    return None, "too_large"
                if shutil.disk_usage(self.downloads).free - size < self.min_free:
                    self.sweep(need=size)  # older kept tracks make way first
                if shutil.disk_usage(self.downloads).free - size < self.min_free:
                    return None, "no_disk_space"
                fd, name = tempfile.mkstemp(dir=self.downloads)
                part = Path(name)
                deadline, got = time.monotonic() + self.download_timeout, 0
                with os.fdopen(fd, "wb") as f:
                    while chunk := r.read(64 * 1024):
                        if cancel.is_set():
                            return None, None
                        if time.monotonic() > deadline:
                            return None, "timeout"
                        got += len(chunk)
                        if got > self.max_bytes:
                            return None, "too_large"
                        f.write(chunk)
                        self.coord.downloading(cid, (got, size))
            if size and got != size:
                return None, "download_failed"
            done, part = part, None
            return done, None
        except socket.timeout:
            return None, "timeout"
        except (OSError, ValueError, http.client.HTTPException):  # HTTPError, URLError, short body
            return None, "download_failed"
        finally:
            if part:
                part.unlink(missing_ok=True)


COORDINATOR = Coordinator()


def start_worker() -> Worker | None:
    """Start polling media-center in a daemon thread, or log why it stays off."""
    import config

    if not (config.MEDIA_CENTER_URL and config.WORKOS_AUTHKIT_DOMAIN and config.WORKOS_CLIENT_ID):
        LOG.info("📴 Remote playback off: set MEDIA_CENTER_URL, WORKOS_AUTHKIT_DOMAIN and "
                 "WORKOS_CLIENT_ID to turn it on")
        return None
    url = urllib.parse.urlsplit(config.MEDIA_CENTER_URL)
    if url.scheme != "https" and url.hostname not in ("localhost", "127.0.0.1", "::1"):
        LOG.error("❌ Remote playback off: MEDIA_CENTER_URL must be https")
        return None
    secret = Path(config.WORKOS_CLIENT_SECRET_FILE)
    if not secret.is_file():
        LOG.error("❌ Remote playback off: no client secret at %s", secret)
        return None
    worker = Worker(COORDINATOR, config.MEDIA_CENTER_URL,
                    f"https://{config.WORKOS_AUTHKIT_DOMAIN}/oauth2/token",
                    config.WORKOS_CLIENT_ID, secret, Path(config.REMOTE_STATE_DIR),
                    max_bytes=config.REMOTE_MAX_MB * 1024 * 1024)
    threading.Thread(target=worker.run, args=(threading.Event(),), daemon=True,
                     name="remote").start()
    LOG.info("📡 Remote playback on: polling %s", config.MEDIA_CENTER_URL)
    return worker
