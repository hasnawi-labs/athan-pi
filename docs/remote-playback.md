# Remote playback protocol, version 1

media-center tells the athan-pi Raspberry Pi to play a library item. The browser is
only a controller: the Pi polls media-center over HTTPS and plays the sound itself, so
nothing listens on the Pi.

This file and `remote-playback.json` are copied verbatim into both repos
(`media-center/docs/` and `athan-pi/docs/`). Both test suites load the JSON. Change
them together or not at all.

## Rules that never bend

- A remote Play starts only on an idle speaker. It never stops, pauses, ducks or mixes
  over anything already playing, remote or native. Busy means rejected, and a rejected
  Play is never retried later.
- The athan wins. When athan-pi is about to play an athan it stops remote audio first,
  without waiting, and remembers where the track was. When the athan ends, the track
  resumes from that point (a download still running just keeps going and starts after
  the athan). A restart never resumes anything.
- A remote Stop only stops the remote session it names. It can never stop an athan.
- Starting, downloading and unknown ownership all count as busy.

## Who calls what

| Caller | Credential | Routes |
|---|---|---|
| Browser, iOS app, `/yt` | WorkOS AuthKit session cookie `wos_session` | `/media/remote/devices...` |
| athan-pi | WorkOS M2M access token, `Authorization: Bearer` | `/media/remote/device/...` |

A session cookie is never accepted on a device route and a bearer token is never
accepted on a user route. The device's identity comes from its token's `client_id`,
never from the request.

## Timing

| | Seconds |
|---|---|
| Poll interval while healthy | 2 |
| Backoff ceiling after failures, with jitter | 30 |
| Command lifetime: the Pi must not start a command after `expires_at` | 30 |
| Device counts as offline after no sync for | 15 |
| Content URL stays valid after dispatch | 600 |

`expires_at` is judged against `server_time` from the latest sync response, not the
Pi's own clock.

## Device sync

`POST /media/remote/device/sync`, sent every poll. The body reports what the speaker is
doing and acknowledges commands. The response confirms acknowledgements and carries at
most one command.

- `boot_id` is new each time the worker starts. `report_seq` counts up from 1 within a
  boot. The server refuses a report whose `report_seq` is not higher than the last one
  from the same boot (`409 stale_report`) and any report from a boot it has already seen
  replaced (`409 stale_boot`).
- The Pi repeats each acknowledgement until it appears in `acked`.
- The server repeats an unacknowledged command, with the same `command_id`, on every
  sync until it is acknowledged. The Pi keeps a high-water `generation` on disk and
  answers a command at or below it by repeating the stored acknowledgement. It never
  starts a player twice for one command.

### Commands

`play`: `media_id`, `title`, `content_url`, `start_at`. `content_url` is absolute and is fetched
with the same bearer token. `start_at` is the second to start from, or `null` for the
beginning; anything but `null` or a number from 0 to under 86400 is `bad_command`. Its body is the audio (or a video's audio track, or the
video itself when it has none), streamed with a `Content-Length`. The Pi keeps each
track it has fetched, by `media_id`, and plays that copy instead of fetching again; a copy
goes once it has not played for 30 days, or sooner, least recently played first, when the
disk needs room. So a Play may never fetch its `content_url`.

`stop`: `target_command_id`, the Play it ends.

`pause`, `resume`: `target_command_id`, the Play they act on. Pause stops the player and
keeps its place, as the athan does, and the session keeps the speaker (`busy`, state
`paused`); paused while still downloading, it just does not start. Resume carries on from
that place. A session paused during the athan stays paused when the athan ends, and a
Resume then lets it carry on once the athan is over. Stop ends a paused session.

### Acknowledgements

An acknowledgement records the Pi's decision on a command, made at once:

| `outcome` | Meaning | `reason` |
|---|---|---|
| `applied` | Play: the speaker was idle and is now reserved for this command; download has started. Stop, Pause, Resume: the target was the current remote session (or the one the athan holds) and it was done. | `null` |
| `rejected` | The command was valid but not carried out. `stale_stop`: the target is not the current session, for a Pause or Resume too. | `device_busy`, `expired`, `stale_stop` |
| `failed` | The command could not be understood. | `bad_command` |

What happens after `applied` (download, playback, the end) shows up in `playback`, not
in acknowledgements.

### Playback report

| Field | Values |
|---|---|
| `state` | `idle`, `starting` (reserved, downloading), `playing` (player process running; this is not proof of sound), `paused` (a remote session paused from media-center: it still holds the speaker), `error` (the worker cannot play at all, see `error`) |
| `source` | `none`, `media_center`, `athan`, `native_other`, `unknown` |
| `busy` | `true` unless `state` is `idle` and `source` is `none` |
| `command_id`, `media_id` | The remote session owning the speaker, when `source` is `media_center` |
| `error` | `player_missing` or `null` |
| `last_end` | The most recent remote session that ended: `command_id`, `reason`, `at` |
| `suspended` | A remote session paused for the athan, or `null`: `command_id`, `media_id`, `position` (seconds it resumes from; while it was still downloading, the Play's `start_at`). While it is set, `source` is `athan`. |
| `position` | Seconds into the remote track playing now, or `null` (nothing playing, still downloading, or an older Pi). Previous on media-center reads it. While `paused`, the place it will resume from. |
| `download` | While the track downloads: `received` bytes, of `total` (`null` when the server sent no length). Otherwise `null`. |

A Stop whose `target_command_id` is the suspended session cancels the resume.

`last_end.reason`: `finished`, `stopped`, `preempted_by_athan` (only if a session paused
for the athan could not be resumed), `download_failed`,
`too_large`, `no_disk_space`, `timeout`, `player_failed`, `shutdown`, `crashed`
(the worker restarted mid-session, so nothing was replayed).

### Errors

JSON `{"detail": "<code>"}`. `400 unsupported_protocol`, `401 unauthenticated`,
`403 device_disabled`, `404 not_found`, `409 stale_boot`, `409 stale_report`,
`410 gone` (content URL used outside its window or for a command no longer current).

## Browser API

`GET /media/remote/devices` lists devices the user may see: `id`, `name`, `online`,
`last_seen`, `playback` (the latest report, or `null`), `pending` (a queued or
dispatched command, or `null`), `last_command` (the most recent finished command),
`queue`, `previous` and `repeat` (below), and `can_control` (whether this user holds a grant for it).

`POST /media/remote/devices/{device_id}/commands` with `request_id` (a UUID the client
makes, reused on retry) and either `{"action": "play", "media_id", "start_at"?, "context"?}`
or `{"action": "stop" | "pause" | "resume", "target_command_id"}`. Answers `202` with the
queued command. A Pause sent before its Play was delivered waits behind it; a Stop cancels it.
`start_at` (optional, seconds, 0 to under 86400) starts the track part-way in, so a phone
or browser can hand over where it was. Items the list starts always start at the beginning.
`context` (optional) is the list the Play came from, as the app's player would walk it:
`{"back": [media_id, ...], "next": [media_id, ...], "autoplay": true, "repeat": false}`, at most 200 each.
It replaces the speaker's list (below); ids that are gone or not playable are dropped.
Acceptance does not mean playback started: poll the command or the device.

`GET /media/remote/devices/{device_id}/commands/{command_id}` returns one command.

### The speaker's list: Up Next, Previous and Next

The list lives on the server; the Pi never sees it and plays one command at a time. It
holds what played (`back`), the current Play, and Up Next. `GET /media/remote/devices`
adds `queue`, the upcoming media IDs in order, and `previous`, whether anything played
before.
`PUT /media/remote/devices/{device_id}/queue` with `{"items": [media_id, ...]}`
(at most 200, each a playable library item) replaces the upcoming list; it needs the
same grant as Play.

- The server starts the next item, as an ordinary Play, on a sync that reports the
  speaker idle with no command in flight. Nothing is ever interrupted, except by Previous
  and Next.
- When a track ends the next one starts only if the list's `autoplay` is on (it is unless
  a Play's `context` turned it off). Off, the speaker waits after each track for Next,
  and its list stays however long that takes.
- With `repeat` on, a track that `finished` starts again from the beginning, as a new
  Play, whatever `autoplay` says, and Up Next waits. `PUT
  /media/remote/devices/{device_id}/repeat` with `{"on": true}` or `{"on": false}` sets it
  (same grant as Play; `409 nothing_playing` when there is no track to repeat). Next and
  Previous move on and the new track repeats; a Stop, or a track that fails, turns it off.
- A queued item refused `device_busy` goes back to the head of the queue. A person's own
  Play is never retried, and if the Pi refuses it, its list is dropped.
- The queue is cleared when the session before it ended `crashed` or `shutdown`, or
  when nothing advanced it for 2 minutes (the queue was set, or the last queued track
  ended), so audio never starts by surprise long after.
- `POST /media/remote/devices/{device_id}/step` with `{"by": 1}` (Next) or `{"by": -1}`
  (Previous), as the app's player does them. Next moves to the first item of Up Next.
  Previous starts the current track again once its `position` is past 3 seconds (or
  unknown), otherwise goes back one; with nothing playing it plays the last track again.
  The current session is stopped and the new item starts once the Pi reports it idle.
  Answers `200` with the new `queue`, or `409 nothing_next` / `409 nothing_back`.
- A plain Stop of the current session also lets the list move on (with autoplay on). To
  stop everything, clear the queue first, then Stop.

Command `status`: `queued`, `dispatched`, then `applied`, `rejected` or `failed` from
the Pi, or `expired`, `superseded` (a Stop arrived before the Play was delivered),
`revoked` (the sender lost their grant before delivery) or `failed` with reason
`media_gone` (the item was deleted before delivery) from the server.

Errors: `401 unauthenticated`, `403 forbidden`, `404 unknown_device`,
`404 media_not_found`, `404 not_found` (a Stop whose target is not a Play on this
device), `409 device_offline`, `409 device_busy` (with `source` and `state`),
`409 request_id_reused`, `409 nothing_next`, `409 nothing_back`, `409 nothing_playing`, `415 unsupported_media`,
`422 bad_command` (a Play without `media_id`, or a Stop with `media_id`, `start_at`,
`context` or no `target_command_id`), `422` for any other malformed body.
