"""Telling somebody when a file is stuck in staging, rather than waiting to be looked for.

The stuck-file note on the tracked-series page (see staging.py) only helps
somebody who opens that page, and in its first two days it was opened once.
The incident behind all of it — a 685MB Tom Scott episode in staging for five
days — was never a problem anybody went looking for. So: one POST the first
time a file gets stuck, one more when it finally leaves staging. Never one an
hour.

One POST, shaped for two different receivers. Home Assistant's webhook trigger
wants a JSON body and hands its fields to an automation as trigger.json. ntfy
shows a JSON body posted to a topic URL as raw JSON — its own JSON mode wants
the root URL and a "topic" in the body, which is no use to Home Assistant. What
ntfy (v2.10+) will do is template its message out of the body, so the same POST
carries X-Template/X-Message headers that Home Assistant ignores.

The title header is a fixed ASCII string on purpose: requests encodes headers as
latin-1, and a file name or one of Sonarr's reasons can hold anything. Those
travel in the body, where JSON escapes them, and ntfy pulls them out itself.

A notification must never cost a run anything: every exception swallowed, and
the first failure stops sending for the rest of the run, so a dead endpoint
costs one timeout rather than one per stuck file. requests' own five-second
timeout is per connect and per read, which a receiver answering a byte at a time
never trips, so each POST also runs against a wall clock on a thread of its own,
and a run's sends between them get a budget. Nothing counts as sent until the
receiver says 2xx, so a stuck file that didn't go goes again next cycle. A
redirect is a failure too, not a delivery: requests follows a 301/302 to a POST
by sending a GET with no body, which the far end answers 200 having been told
nothing.

The address is a bearer secret, so nothing here logs it — including the parts
of it requests and urllib3 quote back in their own messages.
"""

from __future__ import annotations

import datetime as dt
import functools
import json
import logging
import os
import re
import threading
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit

# `import requests`, never `from requests import post`: the test suite stubs
# requests with a module that has no post, and a from-import fails at import time
import requests

from . import statefile

log = logging.getLogger(__name__)

TIMEOUT_SECONDS = 5
# the whole of one POST, however it's answered: a connect and a read at the
# timeout above each, and no more. Past it the POST is left to finish or not on
# its own thread, and counts as a failure
SEND_SECONDS = 2 * TIMEOUT_SECONDS
# every POST in one run between them. A receiver that's alive but slow answers
# each one just inside SEND_SECONDS, and thirty stuck files would then cost the
# loop minutes. A stuck file still unsent when this runs out goes next run; a
# "cleared" still unsent doesn't go at all (see Notified)
FLUSH_SECONDS = 20
NOTIFIED_FILE = ".notified.json"
# the most stuck messages the fetch loop will keep in memory for a store that
# couldn't take them (see Notified). Files in staging already bound it, since
# the memory is pruned to what is still there; this is for a staging dir that
# can't be listed for as long as the process lives, where nothing would prune it
MAX_UNSAVED = 1000

# Sonarr's rejection reasons are joined with no cap (staging.import_file), and
# ntfy's message limit is 4,096 bytes; what it does with a templated message
# over that isn't documented. A receiver that refuses one message every time
# would, with the first-failure stop below, block every message queued behind it
# for good — so the free text is capped well short of anybody's limit.
MAX_TEXT = 1000

TITLE_STUCK = "Reefarr: Sonarr won't import a file"          # ASCII apostrophe — it's a header
TITLE_CLEARED = "Reefarr: a stuck file has left staging"

_REDACTED = "<webhook>"

# where urllib3 quotes the request path back: connectionpool's DEBUG request
# line under -v, connection's "Failed to parse headers (url=...)" at WARNING,
# and retry's DEBUG line (which requests' zero-retry default never reaches, but
# costs nothing to cover). A filter on a logger only sees records made on that
# logger, so each one needs its own.
_URLLIB3_LOGGERS = ("urllib3.connectionpool", "urllib3.connection", "urllib3.util.retry")

# one "enabled but no address" warning per process, not one per cycle
_warned_no_url = False

# the POST that outlived SEND_SECONDS, if one has. It's left to finish on its
# own, and no run starts another while it hasn't, so a receiver that never
# stops answering holds one thread and one connection, not one a cycle
_stalled: threading.Thread | None = None

# FLUSH_SECONDS is measured on this, and a test can wind it on
_clock = time.monotonic


def _without_dot_segments(path: str) -> str:
    """RFC 3986's remove_dot_segments, which urllib3 applies to an http(s) path
    before it's sent: "/api/x/../webhook/<id>" goes as "/api/webhook/<id>"."""
    out: list[str] = []
    for segment in path.split("/"):
        if segment == "..":
            if out:
                out.pop()
        elif segment != ".":
            out.append(segment)
    if path.startswith("/") and (not out or out[0]):
        out.insert(0, "")
    if path.endswith(("/.", "/..")):
        out.append("")
    return "/".join(out)


def _any_escaping(piece: str) -> str:
    """A pattern for `piece` however it's %-escaped: every character as itself,
    or as its UTF-8 bytes %XX'd in either case. Between the address as typed and
    the log line, requests decodes an escaped unreserved character (%5F becomes
    _), urllib3 upper-cases every escape (%2b becomes %2B), and both escape what
    they don't allow ([ becomes %5B, a stray % becomes %25)."""
    out = []
    for char in piece:
        try:
            raw = char.encode("utf-8", "surrogateescape")   # what unquote made of a non-UTF-8 %XX
        except UnicodeEncodeError:
            raw = char.encode("utf-8", "surrogatepass")     # a lone surrogate, which urllib3 sends as is
        escaped = "".join(f"%[{b >> 4:X}{b >> 4:x}][{b & 15:X}{b & 15:x}]" for b in raw)
        out.append(f"(?:{re.escape(char)}|{escaped})")
    return "".join(out)


def _as_sent(url: str) -> set[str]:
    """`url` as requests and urllib3 really send it and quote it back, worked out
    by their own code rather than guessed at.

    _any_escaping's guess holds until a piece has a "%" that isn't an escape: a
    hand-typed id with a stray one, a token ending in one. urllib3 can't tell
    which escapes were meant then, so it escapes every "%" in that piece, the
    real escapes included, and "SECRET%zz%2Bid" goes as "SECRET%25zz%252Bid",
    which nothing decoded matches. Through a proxy it also leaves a dot segment
    glued to an escaped slash half-resolved: ".../x/%2e%2e/y%2F%2e%2e/webhook/<id>"
    goes as ".../y%2F../webhook/<id>".

    Empty when requests can't prepare the address — no scheme, say, where its
    MissingSchema says it as typed, which _patterns covers anyway — or isn't the
    real requests (the test suite's stub).
    """
    sent: set[str] = set()
    try:
        # imported here, not at the top: urllib3 comes with requests, and the
        # test suite has only a stub of requests and needn't have urllib3 at all
        from urllib3.util import parse_url
        prepared = requests.PreparedRequest()
        prepared.prepare_url(url, None)
        # from here on it's the only spelling requests has, so any message of
        # its own that quotes the address quotes this
        sent.add(prepared.url)
        adapter = requests.adapters.HTTPAdapter()
        # then what the adapter hands urllib3: the path and query without a
        # proxy, the whole URL through one (asked for its scheme, never
        # contacted). urllib3 sends a path just as it's given, and takes a whole
        # URL apart and puts it back together first
        for proxies in ({}, {"all": "http://proxy.invalid"}):
            target = adapter.request_url(prepared, proxies)
            if target.startswith("/"):
                path, _, query = target.partition("?")
            else:
                parsed = parse_url(target)
                target, path, query = parsed.url, parsed.path or "", parsed.query or ""
            sent |= {target, path, query}
    except Exception:
        pass    # keeping whatever it got to first
    return sent


@functools.lru_cache(maxsize=8)
def _patterns(url: str) -> tuple[re.Pattern, ...]:
    """Every recognisable piece of `url`, as patterns for redact(). Cached: the
    urllib3 filter below calls redact() on every record it sees."""
    parts = urlsplit(url)   # ValueError for an address it can't take apart
    username, password = parts.username or "", parts.password or ""
    query = f"?{parts.query}" if parts.query else ""
    resolved = _without_dot_segments(parts.path)
    pieces = {url, parts.path + query, parts.path, parts.query, username, password,
              resolved + query, resolved}
    decoded = {unquote(p, errors="surrogateescape") for p in pieces}
    # and resolved again after decoding: requests turns "%2e%2e" into "..", and
    # through a proxy urllib3 takes the whole URL apart once more after that and
    # resolves what it finds. Added decoded, not decoded again: a second unquote
    # would make "%2541" an "A", which isn't what's sent
    path = _without_dot_segments(unquote(parts.path, errors="surrogateescape"))
    decoded |= {path, path + unquote(query, errors="surrogateescape")}
    # and the wire's own spellings, added as they are: they're already what's sent
    decoded |= _as_sent(url)
    # a bare "/" is in every URL-ish string there is; replacing it hides nothing
    return tuple(re.compile(_any_escaping(p)) for p in decoded if len(p) > 1)


def redact(text: str, url: str) -> str:
    """`text` with every recognisable piece of `url` replaced.

    requests puts the whole URL into an InvalidURL/MissingSchema message;
    urllib3's "Max retries exceeded with url: /api/webhook/<id>" carries only
    the path and query — and for Home Assistant the path IS the secret, the host
    is just a LAN address. An ntfy token rides in the query (?auth=), and a
    basic-auth login can sit in the userinfo: both halves go, the user name as
    well as the password. None of it is necessarily spelt the way it was typed:
    see _any_escaping, _without_dot_segments and _as_sent.

    Every piece is looked for in the text as it came, and all they cover between
    them goes in one replacement. One piece at a time, whichever went first would
    break the match of any other it overlapped and leave the rest of that one in
    the text. Shortest first, a user name "tvg" on the topic "tvg-alerts" would
    log "/<webhook>-alerts". Longest first, an address whose "%2e%2e" cancels out
    the id breaks the same way: through a proxy it's sent as
    "http://ha:8123/api/webhook/", which is the start of what urllib3 says
    without one, "http://ha:8123/api/webhook/<id>/..".
    Never raises: it's called from the handlers that exist to stop a
    notification failing a run.
    """
    if not url or not text:
        return text
    try:
        patterns = _patterns(url)
    except Exception:
        # an address that can't be taken apart is still a secret — hide it whole
        return text.replace(url, _REDACTED)
    spans = sorted(m.span() for pattern in patterns for m in pattern.finditer(text))
    merged: list[list[int]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    for start, end in reversed(merged):
        text = text[:start] + _REDACTED + text[end:]
    return text


def describe(spec) -> str:
    """What `reefarr check` says: on or off, and whether the address is set.
    Never the address.

    Whether it's set is only ever known for the container check runs in, and
    only the fetch loop's is given the address (docker-compose.yml). Asked in
    reefarr-web, "not set, so nothing is sent" was always the answer, while
    the fetch loop could be sending fine, and its advice changed nothing.

    Nothing here can tell the two containers apart, so the not-set line is
    worded to be true in either: the fix first, because docs/notifications.md prescribes
    running this in the fetch loop and that is the reader who can act on it,
    and the web container as the qualifier. It used to open by sending the
    reader to the fetch loop, which in the fetch loop meant re-running the
    command they had just run.
    """
    if spec.enabled and spec.url:
        return "on — NOTIFY_WEBHOOK_URL is set"
    if spec.enabled:
        return ("on, but NOTIFY_WEBHOOK_URL is not set in this container. Add it to the .env "
                "beside docker-compose.yml, then docker compose up -d. Only the fetch loop "
                "(reefarr) is given the address, so asked in reefarr-web this line says "
                "nothing about whether anything is being sent")
    if spec.url:
        return "off (notify.enabled in config.yml); NOTIFY_WEBHOOK_URL is set"
    return "off (notify.enabled in config.yml)"


def _clip(text: str, limit: int = MAX_TEXT) -> str:
    text = text or ""
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def stuck_body(filename: str, detail: str, *, found_by: str, series: str | None = None,
               episode: str | None = None, tvdb_id: int | None = None) -> dict:
    detail = _clip(detail)
    said = (detail or "Sonarr won't import it").rstrip(".")
    return {
        "event": "stuck",
        "file": filename,
        "detail": detail,
        "found_by": found_by,          # "import" | "sweep"
        "series": series,
        "episode": episode,            # "S2026E23", Sonarr's numbering
        "tvdb_id": tvdb_id,
        "title": TITLE_STUCK,
        # the tracked-series page's own wording for what to do about it
        "message": (f"{filename}: {said}. Nothing deletes it — look at it in "
                    "Sonarr's manual import, or remove it by hand."),
    }


def cleared_body(filename: str, entry: dict) -> dict:
    # "left staging" is all that is known: an import (Move) and somebody deleting
    # it by hand look identical from here, so the message says both
    return {
        "event": "cleared",
        "file": filename,
        "detail": "",
        "found_by": None,
        "series": entry.get("series"),
        "episode": entry.get("episode"),
        "tvdb_id": entry.get("tvdb_id"),
        "title": TITLE_CLEARED,
        "message": f"{filename} has left staging: Sonarr imported it, or somebody removed it.",
    }


def headers(title: str) -> dict:
    # ntfy only; Home Assistant ignores all three. See the module docstring.
    return {"X-Title": title, "X-Template": "yes", "X-Message": "{{.message}}"}


def _mtime_ns(path: Path) -> int | None:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


def _listing(staging_dir: Path) -> set[str] | None:
    """Every name in staging, or None when it can't be listed — a missing or
    unreadable staging dir is not every file leaving at once.

    An empty one is, as far as anything here can tell. That's also what a
    compose bind mount looks like when the host disk behind it didn't mount:
    Docker creates the missing host path as an empty directory. Sonarr taking
    the last stuck file leaves exactly the same listing, so an empty one isn't
    second-guessed. docs/notifications.md says what that costs.
    """
    try:
        if not staging_dir.is_dir():
            return None
        return {p.name for p in staging_dir.iterdir()}
    except OSError:
        return None


def _marked(raw) -> dict:
    """One .notified.json entry as `told` and `cleared_body` use it: each field the
    type the writer put there, or left out. Its own fields only, and only as many
    of them as there were, so that what is saved back is what was read.

    The last three are what a "cleared" message is built from and posted as JSON,
    where a NaN is a body requests will not encode: one bad field is a message
    that never goes, and the ones queued behind it with it. An entry that is not a
    mapping is an empty one. It names a file that somebody was told about, which
    is all a "cleared" needs, and entry() reads it that way.
    """
    if not isinstance(raw, dict):
        return {}
    kept = {}
    for name, value in (
        ("at", statefile.stamp(raw.get("at"))),
        ("mtime_ns", statefile.whole(raw.get("mtime_ns"))),
        ("series", statefile.text(raw.get("series"))),
        ("episode", statefile.text(raw.get("episode"), 40)),
        ("tvdb_id", statefile.whole(raw.get("tvdb_id"), 0, statefile.ID_MAX)),
    ):
        # None where it was None, which mark() writes for a body with no series
        if value is not None or (name in raw and raw[name] is None):
            kept[name] = value
    return kept


class Notified:
    """.notified.json: the staging files somebody has already been told about.

    Keyed by file name, like the staging ledger and the "_staging" status rows,
    and pruned the way the ledger is: a name that has left staging is forgotten
    at the next save that works, and its "cleared" message has its one go
    straight after — or no go at all when it left while notify was off (see
    Notifier.flush), or when the run's sending stopped, on a failure or out of
    time, before it got there.

    A name alone isn't identity, though (see staging.staged). The stuck message
    says "remove it by hand"; if somebody does and the episode is still wanted,
    the next cycle downloads it again under the same name, and if Sonarr refuses
    that one too it is a new stuck file that was never absent at a save. So each
    entry keeps the file's mtime as well. A re-download gets a fresh one
    (downloader.py sets updatetime off and renames a new file into place); a
    leftover reused through the ledger, and the sweep's rescans, leave it alone.

    Missing, empty, truncated, not-a-dict or nested too deep to decode all load
    as empty. That costs one repeat message per file still stuck, which beats a
    run falling over on a notification's bookkeeping, and beats a file that can
    never be read stopping every message for good.

    A file that can't be saved is the other way to lose the record, and a stuck
    file is marked only once the receiver has answered 2xx, so with /config full
    or read-only the same message went again on every cycle. `unsaved` is what
    the fetch loop does about that: a dict it keeps for the life of the process
    (cmd_run makes it, and it rides on the config each cycle re-reads, because a
    Runner and everything under it are built afresh every cycle and would
    remember nothing) that holds each stuck message sent and not written down.
    It is read as if the file said it, and is emptied by the first save that
    works, which is when the file does say it. So with a store that works it is
    empty between flushes and the class behaves as it would without it; with one
    that doesn't, an unwritable store costs one repeat per restart and not one
    per cycle. It is added to only by mark(), which only follows a send the
    receiver answered 2xx, so a message that failed still goes again, and it
    is pruned to what is still in staging in save(), so a file that leaves and
    comes back is news again. It has no "cleared" in it: a file that leaves
    while the store is down is forgotten without one, as it is without this.
    """

    def __init__(self, path: str | Path, unsaved: dict | None = None):
        self.path = Path(path)
        # OSError and ValueError, and RecursionError for "[[[[..." — which is
        # neither, and would otherwise fail every flush() until somebody deleted
        # the file; the next save() here replaces it. And an entry that is not one
        # is not kept, so a save does not carry it on
        raw = statefile.load(self.path)
        self._data: dict = {
            name: _marked(entry) for name, entry in (raw.items() if isinstance(raw, dict) else ())
            if isinstance(name, str) and 0 < len(name) <= 255}
        self._unsaved = unsaved
        if unsaved:
            # over the file, not under it: it is the later of the two, since it
            # only holds what was sent after the last time the file was written
            self._data.update(unsaved)

    def told(self, name: str, mtime_ns: int | None) -> bool:
        """Whether this copy of `name` has been notified about already. A file
        with no mtime (it's gone) is never "told": {}.get() is None too."""
        return mtime_ns is not None and self.entry(name).get("mtime_ns") == mtime_ns

    def entry(self, name: str) -> dict:
        entry = self._data.get(name)
        return entry if isinstance(entry, dict) else {}

    def mark(self, name: str, body: dict, mtime_ns: int) -> None:
        # overwrites an entry for an earlier copy under the same name: that one
        # has gone, and nothing is gained by saying so over the top of this one
        entry = self._data[name] = {
            "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "mtime_ns": mtime_ns,
            "series": body.get("series"),
            "episode": body.get("episode"),
            "tvdb_id": body.get("tvdb_id"),
        }
        if self._unsaved is not None:
            # taken out and put back, so the newest is last and the oldest is
            # what goes when the ceiling is hit
            self._unsaved.pop(name, None)
            self._unsaved[name] = entry
            while len(self._unsaved) > MAX_UNSAVED:
                del self._unsaved[next(iter(self._unsaved))]

    def gone(self, present: set[str] | None) -> list[str]:
        if present is None:
            return []
        return [name for name in self._data if name not in present]

    def save(self, present: set[str] | None, *, quiet: bool = False) -> bool:
        """Write it back, forgetting what isn't in `present`. Whether that worked."""
        if present is not None:
            self._data = {name: e for name, e in self._data.items() if name in present}
            # whether the write below works or not. A file having left is what
            # ends a message's being remembered, and a store that stays broken
            # would otherwise hold the memory for ever, and keep a copy that
            # comes back under the same name and mtime from being news
            _forget_unsaved(self._unsaved, present)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            statefile.replace(self.path, json.dumps(self._data).encode("utf-8"))
            if self._unsaved is not None:
                # all of it is in the file now, which is what says so from here
                self._unsaved.clear()
            return True
        except OSError as exc:
            # a write that fails takes its temp file with it (statefile.replace).
            # Quiet while notify is off, which says nothing about anything: the
            # cost there is a late "cleared" or two once it's back on, not a repeat
            # the loop's memory is what makes it a restart and not the next run
            (log.debug if quiet else log.warning)(
                "notify: couldn't save %s (%s), so files already notified about "
                "may be notified again %s", self.path.name, exc,
                "after a restart" if self._unsaved is not None else "next run")
            return False


def _forget_unsaved(unsaved: dict | None, present: set[str] | None) -> None:
    """Drop from the loop's memory of unsaved messages every file that is no
    longer in staging. Not when staging can't be listed (`present` is None):
    that says nothing about whether anything left, the same rule as the file's."""
    if not unsaved or present is None:
        return
    for name in [name for name in unsaved if name not in present]:
        del unsaved[name]


class _RedactFilter(logging.Filter):
    """Takes the webhook address out of urllib3's own log lines. -v sets the root
    logger to DEBUG, and urllib3 then logs every request line — whose path, for
    Home Assistant, is the webhook id."""

    def __init__(self, url: str):
        super().__init__()
        self.url = url

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            text = record.getMessage()
        except Exception:
            return True
        clean = redact(text, self.url)
        if clean != text:
            record.msg, record.args = clean, None
        return True


def _guard_urllib3_log(url: str) -> None:
    # once per logger per process, however many Runners come and go
    for name in _URLLIB3_LOGGERS:
        logger = logging.getLogger(name)
        existing = next((f for f in logger.filters if isinstance(f, _RedactFilter)), None)
        if existing is not None:
            existing.url = url
        else:
            logger.addFilter(_RedactFilter(url))


class Notifier:
    """One run's notifications: queued as the run finds them, sent at the end.

    Built per Runner, and a Runner is built per cycle from a config read that
    cycle, so a notify.enabled toggled in config.yml counts from the next one.
    Nothing is held at module level except the one-off warning and a POST that
    outlived its deadline (see _stalled). The one thing that has to outlive a
    cycle and isn't either of those is the loop's memory of what it sent and
    .notified.json couldn't keep (see Notified), and it comes in on the config,
    as `notify_unsaved`: the only thing every Runner, the download queue's own
    Notifier included, is already handed each cycle. A config without one, which
    is a one-shot run's, remembers nothing, and says a stuck file again every run.
    """

    def __init__(self, cfg):
        global _warned_no_url
        # getattr: a Runner can be handed a cfg that isn't a Config (the CLI tests
        # build one from a SimpleNamespace), and a notification is the last thing
        # that should stop a run from being built
        spec = getattr(cfg, "notify", None)
        enabled = bool(getattr(spec, "enabled", False))
        self.url = getattr(spec, "url", "") or ""
        self.active = enabled and bool(self.url)
        # file name -> (the stuck POST for it, its mtime when it was found stuck)
        self._queued: dict[str, tuple[dict, int | None]] = {}
        # the loop's, kept across cycles by cmd_run; None outside it
        self._unsaved: dict | None = getattr(cfg, "notify_unsaved", None)
        self.path: Path | None = None
        self.staging_dir: Path | None = None
        if enabled and not self.url and not _warned_no_url:
            _warned_no_url = True
            log.warning(
                "notify.enabled is true in config.yml but NOTIFY_WEBHOOK_URL is not set, "
                "so no notifications are sent. The address is read from the environment "
                "only, never config.yml: put it in the .env beside docker-compose.yml and "
                "run docker compose up -d.")
        status_cache = getattr(cfg, "status_cache", None)
        staging_dir = getattr(cfg, "staging_dir", None)
        if status_cache is not None and staging_dir is not None:
            # beside the status cache, derived the way the staging ledger's path is,
            # so a test that points status_cache at a temp dir keeps this there too.
            # Worked out when off as well: flush() still prunes it then.
            self.path = Path(status_cache).with_name(NOTIFIED_FILE)
            self.staging_dir = Path(staging_dir)
        if self.active:
            _guard_urllib3_log(self.url)

    def saw(self, filename: str | None, outcome, *, found_by: str, series: str | None = None,
            episode: str | None = None, tvdb_id: int | None = None) -> None:
        """What one hand-over of `filename` to Sonarr came to (a staging.Import):
        each of the sweep's, then each of _fulfil's, as they happen.

        Every outcome, not only "stuck", and the latest look at a name wins. The
        sweep runs first, and _fulfil can then hand the same name over again —
        the leftover itself, reused through the ledger, or a fresh download over
        it — and find that import still running. That's a slow import, not a
        stuck file, whatever the sweep made of what was there before it. A series
        run twice in one run (Run now) is the same. A later "stuck" replaces an
        earlier one too: _fulfil's knows whose episode the file is.

        The mtime is taken now, when the file is found stuck, not at flush(): by
        then a different file can be sitting under the same name.
        """
        if not self.active or not filename:
            return
        try:
            self._queued.pop(filename, None)
            if outcome.state != "stuck":
                return
            body = stuck_body(filename, outcome.detail, found_by=found_by,
                              series=series, episode=episode, tvdb_id=tvdb_id)
            found = _mtime_ns(self.staging_dir / filename) if self.staging_dir is not None else None
            self._queued[filename] = (body, found)
        except Exception as exc:
            # this runs inside the sweep and _fulfil, between Sonarr refusing a
            # file and the result that says so. Raised from _fulfil it would fail
            # that series' row and, at the end, the run; from the sweep, which is
            # outside any series, it would end the run before the first one. No
            # notification is worth either
            log.warning("notify: couldn't queue the stuck message for %s (%s). The run carries "
                        "on without it.", filename, redact(f"{type(exc).__name__}: {exc}", self.url))

    def flush(self) -> None:
        """Send what this run found. Never raises.

        Off, it sends nothing and says nothing, but .notified.json still forgets
        the files that have left staging, as the staging ledger does whatever
        happens. Left to wait for the next time it's on, each of them would get a
        "cleared" then, however long ago it left — and maybe at a new address
        that was never told it was stuck. Only an existing file is touched, so a
        notifier that has never been switched on writes nothing.
        """
        if not self.active:
            self._forget_gone()
            return
        try:
            self._flush()
        except Exception as exc:
            log.warning("notify: this run's notifications stopped on an error (%s). Any stuck "
                        "file not recorded as sent is sent again next run.",
                        redact(f"{type(exc).__name__}: {exc}", self.url))

    def _forget_gone(self) -> None:
        try:
            # before the file is looked for: a store that can't be saved has no
            # file to find, and that is when there is a memory to prune
            if self._unsaved and self.staging_dir is not None:
                _forget_unsaved(self._unsaved, _listing(self.staging_dir))
            if self.path is None or not self.path.is_file():
                return
            told = Notified(self.path)
            present = _listing(self.staging_dir)
            # an unlistable staging dir is not everything leaving (see _listing),
            # and a store with nothing gone from it isn't worth a write
            if told.gone(present):
                told.save(present, quiet=True)
        except Exception as exc:
            log.debug("notify: couldn't prune %s while off: %s", NOTIFIED_FILE,
                      redact(f"{type(exc).__name__}: {exc}", self.url))

    def _flush(self) -> None:
        told = Notified(self.path, self._unsaved)
        deadline = _clock() + FLUSH_SECONDS
        ok = True
        for name, (body, found) in self._queued.items():
            mtime = _mtime_ns(self.staging_dir / name)
            # gone since it was found — _fulfil can import in the same run what
            # the sweep couldn't — or not the file that was found stuck, or this
            # very copy already told about
            if mtime is None or mtime != found or told.told(name, mtime):
                continue
            if not self._send(body, deadline):
                # a dead endpoint costs one timeout, not one per file. Unmarked,
                # so it's sent next cycle rather than written off
                ok = False
                break
            told.mark(name, body, mtime)
        present = _listing(self.staging_dir)
        # what has left, kept before the save forgets it: the entry is pruned
        # at the save whether its "cleared" goes or not
        gone = {name: told.entry(name) for name in told.gone(present)} if ok else {}
        if not told.save(present):
            # the save is the only thing that forgets a file that has left, so a
            # "cleared" sent ahead of one that failed went again every run for as
            # long as it kept failing. It waits for a save that works instead.
            # A "stuck" that went above is in the loop's memory by now (see
            # Notified), so it doesn't go again either
            return
        # best effort, once: "cleared" is news, not a problem
        for name, entry in gone.items():
            if not self._send(cleared_body(name, entry), deadline):
                break

    def _send(self, body: dict, deadline: float) -> bool:
        global _stalled
        if _clock() >= deadline:
            log.warning("notify: this run's messages have taken %ss between them, so nothing "
                        "more is sent this run; a stuck file that wasn't sent is tried again "
                        "next run. NOTIFY_WEBHOOK_URL is answering, but slowly.", FLUSH_SECONDS)
            return False
        if _stalled is not None and _stalled.is_alive():
            log.warning("notify: an earlier message to NOTIFY_WEBHOOK_URL still hasn't had an "
                        "answer, so nothing is sent this run. Check the receiver, and anything "
                        "between it and here, such as a proxy.")
            return False
        answer: dict = {}
        worker = threading.Thread(target=self._post, args=(body, answer),
                                  name="notify-post", daemon=True)
        worker.start()
        worker.join(SEND_SECONDS)
        if worker.is_alive():
            # left to finish on its own: there's no way to stop a thread, and a
            # daemon one doesn't hold up the process exiting
            _stalled = worker
            log.warning("notify: NOTIFY_WEBHOOK_URL didn't answer within %ss. Nothing more is "
                        "sent this run; a stuck file that wasn't sent is tried again next run. "
                        "Check the receiver, and anything between it and here, such as a proxy.",
                        SEND_SECONDS)
            return False
        if "error" in answer:
            exc = answer["error"]
            log.warning("notify: couldn't send to NOTIFY_WEBHOOK_URL (%s). Nothing more is sent "
                        "this run; a stuck file that wasn't sent is tried again next run. Check "
                        "the address and that the receiver is up.",
                        redact(f"{type(exc).__name__}: {exc}", self.url))
            return False
        status = answer.get("status")
        if isinstance(status, int) and 300 <= status < 400:
            # the code only — the Location header can carry the secret path
            log.warning("notify: NOTIFY_WEBHOOK_URL answered HTTP %s, a redirect, and a POST "
                        "doesn't survive one. Nothing more is sent this run, and every run "
                        "fails the same way until NOTIFY_WEBHOOK_URL is set to the address it "
                        "redirects to (usually the https:// one).", status)
            return False
        if not isinstance(status, int) or not 200 <= status < 300:
            # the code, never raise_for_status(): its message is the full URL
            log.warning("notify: NOTIFY_WEBHOOK_URL answered HTTP %s. Nothing more is sent this "
                        "run; a stuck file that wasn't sent is tried again next run. Check the "
                        "address and that the receiver is up.", status)
            return False
        log.info('notify: sent "%s" for %s', body["event"], body["file"])
        return True

    def _post(self, body: dict, answer: dict) -> None:
        """The POST itself, on _send's worker thread. Logs nothing: what happened
        goes back in `answer`, and _send says it."""
        try:
            # allow_redirects=False: requests would follow a 301/302 by turning
            # the POST into a GET with no body, and count the 200 at the end.
            # stream=True: without it requests reads the whole answer before it
            # returns, and only the status code means anything here — a body that
            # never ends (a camera's address pasted by mistake) would be read
            # into memory for as long as it kept coming
            response = requests.post(self.url, json=body, headers=headers(body["title"]),
                                     timeout=TIMEOUT_SECONDS, allow_redirects=False, stream=True)
        except Exception as exc:
            answer["error"] = exc
            return
        answer["status"] = getattr(response, "status_code", None)
        try:
            # drops the connection rather than reading the body to reuse it
            response.close()
        except Exception:
            pass
