"""Does a source point at something real? Asked before config.yml is written.

Two separate surprises made this exist, and both looked identical from the
outside — a series sitting at 0 present, every episode reported "no source has
it", for a week:

  * `junior-vets` is a real iview slug whose page still loads publicly, but the
    show is out of its catch-up window. The API answers 200 with an
    `unavailableMessage` and no episodes. Nothing was misconfigured; there was
    simply nothing there, and no way to tell from the UI.
  * a YouTube channel that genuinely carries the show, 500 videos deep, past a
    `catalogue_limit` of 40. The URL is right, the listing works, and the show
    is not in the part of it anybody looked at.

So a check that only answers "does this URL respond" is worthless here. What a
human needs before saving is: is the address right, is there anything behind it
today, and — the one that catches the second case — is the show I mean actually
in the part of the listing that gets read.

A third surprise came later: ZeeKay validated as "ok, usable, 18 mentions" while
every probe of every video on it failed. A listing says nothing about whether
yt-dlp can play what's in it. So, when config.yml asks, a check also probes one
or two of the listed videos. See playability.py.

This never raises: a source that blows up while being checked is a verdict, not
a crash. The series form doesn't call it in its own process. check_within runs
it in a child the web can kill, `reefarr check-one`, and check_child_main is
that child, where a raise would end the check with no verdict, and that stops
the save. See CHECK_BUDGET for why a child.
"""

from __future__ import annotations

import json
import logging
import math
import sys
import time

from . import manualgrab, statefile, ytdlopts
from .matcher import names_series, titles_agree
from .playability import PER_SAVE, Failure, Playability, spot_check
from .sources import REGISTRY, build
from .sources.base import Source, Verdict, mask_address

log = logging.getLogger(__name__)


def _mentions(titles: list[str], expect: str) -> int:
    """How many listed titles look like they're for `expect`.

    Same predicate the numbering key matches on (matcher.names_series), so what
    this reports before a save is exactly what the runner will act on after it.
    A form that counted differently to the matcher would be worse than no count.

    Only meaningful for a source whose address is a *place* shows live — see
    Source.scoped_to_one_show and check_source below.
    """
    return sum(1 for t in titles if names_series(t, expect))


def check_source(
    spec_type: str,
    options: dict,
    limit: int = 40,
    expect: str | None = None,
    credentials_file=None,
    ytdl_defaults=None,
    probes: int | None = None,
    min_duration: int | None = None,
) -> Verdict:
    """One source's verdict. `expect` is the Sonarr series title, when known.

    `limit` should be the `catalogue_limit` this source will actually run with,
    so the check reads the same slice of the listing the runner will — checking
    600 videos and then configuring the runner to read 40 would report a show
    the runner never sees. The series form passes that or CHECK_DEPTH, whichever
    is less, so a deep listing fits inside the save's CHECK_BUDGET; past
    CHECK_DEPTH it reads the start of what the runner reads, and its row says so.

    `credentials_file` is passed through for the same reason: a paid source
    checked without the login is a different source to the one that will run.

    `probes` is how many of the listed videos this check may also probe to see
    whether they play (playability.py). None, the default, probes nothing: it
    costs a save seconds per source, so it's off unless config.yml asks for it.
    `min_duration` is the series' own, so a clip isn't what gets probed.
    """
    cls = REGISTRY.get(spec_type)
    if cls is None:
        return Verdict(ok=False, usable=False, summary=f"unknown source type {spec_type!r}")

    try:
        # build(), not cls(**options), so the check runs with the source's own
        # yt-dlp options — a source that only lists or probes under a particular
        # player client has to be checked under it too, or the form reports a
        # failure the runner would never have had
        source = build(spec_type, options, credentials_file, ytdl_defaults)
    except ytdlopts.BadOption as exc:
        return Verdict(ok=False, usable=False, summary=f"{spec_type}: {exc}")
    except TypeError as exc:
        # a missing or misspelled option — `show` for iview, `url` for youtube
        return Verdict(ok=False, usable=False, summary=f"{spec_type}: {exc}")
    except Exception as exc:  # noqa: BLE001 — a title_regex re can't compile, a raise in resolve_opts
        return _unbuildable(spec_type, options, exc)

    listed: list = []
    try:
        if probes is not None:
            _remember_listing(source, listed)
        verdict = source.validate(limit)
    except Exception as exc:  # noqa: BLE001 — a broken source is a verdict, not a 500
        return _unbuildable(spec_type, options, exc)

    if expect and cls.scoped_to_one_show:
        # The address already picked one show, so the listing is that show's
        # episodes and their titles are episode titles. Counting how many of
        # "The Orphan", "Island of Giants" mention "Walking With Dinosaurs"
        # answers nothing and returns zero — which read on screen as a warning
        # about a source that was completely correct.
        #
        # The question worth asking here is whether the show the address
        # resolved to is the show Sonarr means, which is a far stronger check:
        # it catches a slug that resolves to an entirely different programme,
        # which no amount of episode-title counting ever could.
        if verdict.show_title:
            verdict.show_matches = titles_agree(verdict.show_title, expect)
    elif expect and verdict.titles:
        verdict.mentions = _mentions(verdict.titles, expect)

    # last, once the row knows whether the series is in this listing at all
    if probes is not None and _worth_probing(verdict):
        verdict.playability = spot_check(source, listed, expect, probes=probes,
                                         min_duration=min_duration)
    return verdict


def _worth_probing(verdict: Verdict) -> bool:
    """Whether probing could tell anybody something this row doesn't already.

    A listing that failed has nothing to ask about, and an unusable one (no
    login, nothing available) has already said why. One that never names the
    series, or an address that resolved to some other show, is a warning
    already, and a video of another show playing fine says nothing about this
    one. Probing it anyway would also spend the save's two probes
    (playability.PER_SAVE) that the sources after it could have used.
    """
    return (verdict.ok and verdict.usable
            and verdict.mentions != 0 and verdict.show_matches is not False)


def _remember_listing(source: Source, into: list) -> None:
    """Keep what the source's own validate() lists, for the probe to use.

    Every validate() lists through enumerate(), once. Listing again would double
    what a save costs and could come back different, so this keeps the answer
    validate() got instead, without any source having to hand it over.
    """
    listing = getattr(source, "enumerate", None)
    if listing is None:
        return

    def remembered(limit):
        found = listing(limit)
        into[:] = found
        return found

    source.enumerate = remembered


# ── in a child the web can kill ──────────────────────────────────────────

# What one save's checks may cost the page, all of its sources together.
#
# Why a child. check_source lists the address it is given, and a YouTube
# source's address can be anything at all. Listed in the web process, one on a
# host that answers 200 and then streams without end grew that process by
# hundreds of megabytes a second (9.7 GB in 16) while the save never answered,
# and nothing caps that container's memory, so it was the box's to lose, and
# Sonarr's with it. Nothing can stop a thread from outside (manualgrab says why,
# above MAX_PROBES), so each source is checked in a child that is killed when
# its time is up, that watches its own size (manualgrab.guard_memory), and that
# holds one of the grab page's places while it runs: those bound the web
# container's memory, whatever its children are for.
#
# One child a source, not one a save. Each verdict is then the answer of the
# child that gave it, so the source that hung is the one the page names, and
# the save's two probes are handed out between sources by the web process
# (web._validate_sources), off each answer in turn. It costs a start a source:
# about two seconds before the network matters, measured listing a local page,
# half a second of it importing and the rest yt-dlp setting itself up.
#
# The 45 seconds are the save's, not each source's: every source on the form is
# checked against one deadline, so a save answers inside the minute a reverse
# proxy gives a page however many of its sources hang (the grab page's 45,
# manualgrab.PROBE_BUDGET, is the same number for the same reason). A healthy
# save is well inside it: a start, a listing (a page, then a request for each
# thirty videos, read no deeper than CHECK_DEPTH) and two probes at most, of
# seconds each. What only just fits is a save whose probes stall on every
# read: each is two of playability.SOCKET_TIMEOUT on YouTube, about 20 seconds,
# so two take about 41. Behind a quick listing that answers inside 45 and the
# source reads Won't play; behind a listing of more than a few seconds (5.4,
# measured) the check is stopped at 45, and its source could not be checked.
#
# A check that ran and gave no verdict, because it was killed at the deadline or
# past its memory, died, or answered with something that is not one, stops the
# save, as a check that raised does (check_source's own except makes it a
# verdict that is not ok): an address that never finishes answering would do
# to the fetch loop's listing, which has no clock, what it did here. A check
# that was never started (too little of the save's time was left, every place
# was taken, or the child could not be started) is a warning, and Save anyway
# passes it. Nothing was asked of that address, so nothing says it is wrong.
# Blocking it would guard nothing,
# since anything that posts the form's confirm field skips every check, and it
# would leave a hand edit of config.yml as the only way to save while a page on
# the LAN keeps the places full, or while the sources above it are slow.
CHECK_BUDGET = 45

# How deep the series form lists a source: its catalogue_limit, or this many
# where that is more (web._validate_sources). A healthy YouTube listing runs
# about 46 entries a second after about a second for its first page, measured
# on the workstation against a real channel, so a source read 2000 or 2500 deep
# was still listing when the save's 45 ran out and was killed, which stops the
# save, and every later save of that series checks it again. The rate is not
# steady: three runs of 1000 deep on the same machine and channel took 21, 22
# and 32 seconds, and 32 with a child's start (up to 3.6 s measured) and two
# probes leaves a few seconds of the 45. So 500 (config.example.yml's channel
# search is read that deep, and its ZeeKay source, at 700, is checked to 500),
# which at those runs' rates reads in about 11 to 16 seconds (500 itself was not
# timed) and leaves room for those and for a second source to start. The box
# has not been measured.
# The fetch loop still reads the whole catalogue_limit; the row of a check that
# read to this depth says it read the first CHECK_DEPTH of that many.
CHECK_DEPTH = 500

# A source is started only while more than this share of the save's clock is
# left. One stopped at the deadline has then had longer than all the sources
# above it together, so most of the time that ran out was its own, and its row
# can say it had no answer. One whose turn comes later is not started, and
# warns: sources above it that are slow but healthy (deep listings, probes) are
# as slow on every retry, and blaming whichever source the time ran out on
# would stop that save the same way each time.
_LEAST_LEFT = 0.5

# what a child's answer may carry: each text cut to this, and of the titles
# listed, the ones the form shows (Verdict.samples) and reads, and no others
_MAX_TEXT = 1000
_SAMPLES = 8
# a request is one source off the form, a series title and two small blocks
_MAX_REQUEST = 1024 * 1024

# what each part of a request has to be: check_source's arguments, then the
# seconds its alarm is set for. Exact types, so that a bool is not a count
_REQUEST = {"type": (str,), "options": (dict,), "limit": (int,), "expect": (str, type(None)),
            "credentials_file": (str, type(None)), "ytdl_defaults": (dict, type(None)),
            "probes": (int, type(None)), "min_duration": (int, type(None)),
            "lifetime": (int, float)}


def _child_argv() -> list[str]:
    """How the child is started, and a seam for a test to put a stand-in there."""
    return [sys.executable, "-m", "reefarr", "check-one"]


def _unbuildable(spec_type, options, exc: Exception) -> Verdict:
    """The row for a source that raised while it was built or listed.

    The source by its type and host (_where), never its options: an address can
    carry a login or a token, and so can what was raised about it, which is
    masked the way the listing's own line is. The summary is drawn on the series
    form, a page with no login, so it carries the same masked text and never the
    raw one."""
    url = _address_of(options)
    try:
        said = str(exc)
    except Exception:  # noqa: BLE001 — an exception whose text can't be read is its type
        said = type(exc).__name__
    said = mask_address(said, url) if url else said
    log.warning("validating %s: %s", _where(spec_type, options), said)
    return Verdict(ok=False, usable=False, summary=f"{spec_type}: could not be checked — {said}")


# The options a source may be given an address in: a YouTube `url`, and a
# CuriosityStream `series`, which takes an address as well as an id.
_ADDRESS_OPTIONS = ("url", "series")


def _address_of(options) -> str | None:
    """The address this source was given, if it was given one."""
    if not isinstance(options, dict):
        return None
    for key in _ADDRESS_OPTIONS:
        value = options.get(key)
        if isinstance(value, str) and "://" in value:
            return value
    return None


def _where(spec_type, options) -> str:
    """The source as a log line may name it: its type, and the host alone of an
    address that is a URL. The rest of one can carry a token.

    The form keeps an address as it was typed, so its host can hold characters
    that would go into the container log as they are (an escape, a bell, a line
    separator) and run to any length. Each that doesn't print reads as a "?",
    and no more of it is kept than a DNS name can hold."""
    url = _address_of(options)
    if url is None:
        return str(spec_type)
    host = "".join(c if c.isprintable() and not c.isspace() else "?"
                   for c in manualgrab._host_of(url)[:253])
    return f"{spec_type} on {host}"


def _unstarted(spec_type, said: str) -> Verdict:
    """The row for a source whose check was never started. It warns, and Save
    anyway passes it (see CHECK_BUDGET): nothing was asked of its address, so
    nothing says the address is wrong. It made no probes, so it counts none."""
    return Verdict(ok=True, usable=False, summary=f"{spec_type}: {said}", unanswered=True)


def _unanswered(spec_type, said: str, spent: int | None = None) -> Verdict:
    """The row for a source whose check ran and gave no verdict. It stops the
    save (see CHECK_BUDGET), and says why in words that never quote the address.

    `spent` is the probes it was given, where a child ran and may have made them
    before it ended. They count as made, so the next source is not handed a
    fresh pair: the save counts them off an unchecked playback result
    (web._validate_sources), which the form never draws on a row that failed."""
    verdict = Verdict(ok=False, usable=False, summary=f"{spec_type}: {said}", unanswered=True)
    if spent:
        verdict.playability = Playability(state="unchecked", source=str(spec_type), probed=spent,
                                          error=said)
    return verdict


def check_within(spec_type: str, options: dict, limit: int = 40, expect: str | None = None,
                 credentials_file=None, ytdl_defaults=None, probes: int | None = None,
                 min_duration: int | None = None, deadline: float | None = None) -> Verdict:
    """check_source in a child process, answered by `deadline` (a time.monotonic())
    or stopped: the check the series form makes before it saves. A save hands
    every source one deadline; with none, it is CHECK_BUDGET from now.

    The verdict is the child's, rebuilt field by field (_verdict_from). Where none
    came, the row says why. Never started, it warns (_unstarted): no more than
    half of the save's time was left for this source's turn (_LEAST_LEFT), every
    place was taken, or the child could not be started. Started, it stops the
    save (_unanswered): killed when the time ran out or past its memory, or
    ended without one.
    """
    where = _where(spec_type, options)
    budget = CHECK_BUDGET if deadline is None else deadline - time.monotonic()
    if budget <= CHECK_BUDGET * _LEAST_LEFT:
        log.warning("source check for %s was not started: the sources before it used half "
                    "or more of this save's %gs.", where, CHECK_BUDGET)
        return _unstarted(spec_type, f"not checked — the sources above it used most of this "
                                     f"save's {CHECK_BUDGET:g} seconds, so it wasn't started")
    request = json.dumps({
        "type": spec_type, "options": options, "limit": limit, "expect": expect,
        # where the login is, never the login: the child reads it there itself,
        # so it is never in a pipe, an argv or this process
        "credentials_file": None if credentials_file is None else str(credentials_file),
        "ytdl_defaults": ytdl_defaults, "probes": probes, "min_duration": min_duration,
        # the alarm that ends a child whose parent has gone, ten seconds past
        # the kill as the look-up's is, so that it never comes first
        "lifetime": budget + 10,
    }).encode()

    taken, running = manualgrab.take_place()
    if not taken:
        log.warning("source check for %s was not started: %d look-ups and source checks are "
                    "already running, which is the most allowed.", where, running)
        return _unstarted(spec_type, "not checked — other checks are already running, so this "
                                     "one wasn't started. Try again in a minute")
    try:
        try:
            proc = manualgrab.start_child(_child_argv())
        except OSError as exc:
            log.warning("source check for %s could not be started: %s", where, exc)
            return _unstarted(spec_type, "not checked — the check could not be started; the log "
                                         "says why")
        code, out = manualgrab.wait_or_kill(proc, request, budget, "source check: a check child")
    finally:
        manualgrab.give_place()

    if code is None:
        log.warning("source check for %s gave up after %gs and its check was killed.",
                    where, budget)
        return _unanswered(spec_type, f"could not be checked — it had no answer when this "
                                      f"save's {CHECK_BUDGET:g} seconds ran out, so it was "
                                      f"stopped", probes)
    if code == manualgrab.CHILD_TOO_BIG:
        log.warning("source check for %s was stopped: the check grew past %d MiB.",
                    where, manualgrab.MAX_CHILD_MEMORY // (1024 * 1024))
        return _unanswered(spec_type, "could not be checked — that address sent more than a "
                                      "check will hold, so it was not read", probes)
    verdict = _verdict_from(out) if code == 0 else None
    if verdict is None:
        log.warning("source check for %s: the check ended with status %s and no usable answer.",
                    where, code)
        return _unanswered(spec_type, "could not be checked — the check stopped before it had "
                                      "an answer; the log says why", probes)
    return verdict


def check_child_main(stdin=None) -> int:
    """`reefarr check-one`: one source checked, in a process of its own.

    The request is one line of JSON on stdin (_REQUEST says what is in it) and
    the answer is one line of JSON on stdout, the verdict as _carried sends it,
    and nothing else is ever on stdout (manualgrab.answer_stream). It ends
    whatever the parent does: killed when the save's time is up, by its alarm
    if the parent has gone, by its own memory guard past MAX_CHILD_MEMORY.

    Whatever stdin holds, a request that is not one ends with exit 2, a line on
    stderr and nothing on stdout, before anything is moved or started.
    """
    stream = stdin if stdin is not None else sys.stdin.buffer
    try:
        request = json.loads(stream.read(_MAX_REQUEST))
        if not isinstance(request, dict):
            raise TypeError("not an object")
        for name, kinds in _REQUEST.items():
            if type(request[name]) not in kinds:
                raise TypeError(name)
        # json.loads hands back inf for 1e999 and NaN for NaN, neither of which
        # can be a clock; isfinite raises OverflowError for an int too big for a float
        if not math.isfinite(request["lifetime"]):
            raise ValueError("not a finite number")
    # RecursionError: 60,000 "[" in a row is a valid start to a JSON array
    except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
        print("check-one: no usable request on stdin", file=sys.stderr)
        return 2

    answer_out = manualgrab.answer_stream(request["lifetime"])
    verdict = check_source(request["type"], request["options"], limit=request["limit"],
                           expect=request["expect"], credentials_file=request["credentials_file"],
                           ytdl_defaults=request["ytdl_defaults"], probes=request["probes"],
                           min_duration=request["min_duration"])
    answer_out.write(json.dumps(_carried(verdict)).encode())
    answer_out.flush()
    return 0


def _cut(text):
    return text[:_MAX_TEXT] if isinstance(text, str) else text


def _carried(verdict: Verdict) -> dict:
    """A verdict as the child sends it: what the form reads off one, and only
    that. Each text is cut and only the titles the form shows go, so the answer
    is a few kilobytes whatever the page it came from said. What is counted
    over every title (`counted`, `mentions`) was counted before it went."""
    play = verdict.playability
    return {
        "ok": verdict.ok, "usable": verdict.usable, "summary": _cut(verdict.summary),
        "titles": [_cut(t) for t in verdict.samples], "counted": verdict.counted,
        "truncated": verdict.truncated, "mentions": verdict.mentions,
        "show_title": _cut(verdict.show_title), "show_matches": verdict.show_matches,
        "playability": None if play is None else {
            "state": play.state, "source": play.source, "probed": play.probed,
            "player_client": _cut(play.player_client), "played": _cut(play.played),
            "failures": [{"title": _cut(f.title), "reason": _cut(f.reason), "drm": f.drm,
                          "about_video": f.about_video, "rate_limited": f.rate_limited}
                         for f in play.failures],
            "error": _cut(play.error), "ytdlp_version": _cut(play.ytdlp_version),
        },
    }


class _NotAnAnswer(ValueError):
    """What a check child sent is not a verdict."""


def _value(value, kind: type, optional: bool = False):
    """One field of what a check child sent, if it is what a verdict holds
    there: text, cut to _MAX_TEXT; a count, from 0 up and never a bool; or a
    flag. None only where the field may be empty. Anything else raises, and the
    whole answer goes with it."""
    if value is None and optional:
        return None
    if kind is str and isinstance(value, str):
        return value[:_MAX_TEXT]
    if kind is int and statefile.whole(value) is not None:
        return value
    if kind is bool and isinstance(value, bool):
        return value
    raise _NotAnAnswer(kind.__name__)


def _verdict_from(raw: bytes) -> Verdict | None:
    """What a check child wrote, as a Verdict, or None where it is not one.

    The child is this program, but it is a process that read somebody else's
    page, and what it says is read as though somebody else wrote it: parsed the
    way a state file is (statefile.parse, so NaN, an int past int64 and half a
    surrogate pair are gone first), every field held to the type the form reads
    it as, and the verdict believed whole or not at all."""
    try:
        data = statefile.parse(raw.decode("utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("titles"), list):
            return None
        play = data.get("playability")
        return Verdict(
            ok=_value(data.get("ok"), bool), usable=_value(data.get("usable"), bool),
            summary=_value(data.get("summary"), str),
            titles=[_value(t, str) for t in data["titles"][:_SAMPLES]],
            counted=_value(data.get("counted"), int),
            truncated=_value(data.get("truncated"), bool),
            mentions=_value(data.get("mentions"), int, optional=True),
            show_title=_value(data.get("show_title"), str, optional=True),
            show_matches=_value(data.get("show_matches"), bool, optional=True),
            playability=None if play is None else _playability_from(play),
        )
    # RecursionError: nested too deep to decode, which is neither of json's own
    except (ValueError, RecursionError):
        return None


def _playability_from(raw) -> Playability:
    if not isinstance(raw, dict) or not isinstance(raw.get("failures"), list):
        raise _NotAnAnswer("playability")
    return Playability(
        state=_value(raw.get("state"), str), source=_value(raw.get("source"), str),
        probed=_value(raw.get("probed"), int),
        player_client=_value(raw.get("player_client"), str, optional=True),
        played=_value(raw.get("played"), str, optional=True),
        # no more of them than a save can probe
        failures=[_failure_from(f) for f in raw["failures"][:PER_SAVE]],
        error=_value(raw.get("error"), str, optional=True),
        ytdlp_version=_value(raw.get("ytdlp_version"), str, optional=True),
    )


def _failure_from(raw) -> Failure:
    if not isinstance(raw, dict):
        raise _NotAnAnswer("failure")
    return Failure(_value(raw.get("title"), str), _value(raw.get("reason"), str),
                   drm=_value(raw.get("drm"), bool),
                   about_video=_value(raw.get("about_video"), bool),
                   rate_limited=_value(raw.get("rate_limited"), bool))
