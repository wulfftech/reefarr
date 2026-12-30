"""Config loading. YAML for the boring stuff, environment for the secret stuff."""

from __future__ import annotations

import datetime
import logging
import math
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import yaml

from . import statefile, ytdlopts

log = logging.getLogger(__name__)

# What _warn_once has said in this process.
_WARNED: set[str] = set()


def _warn_once(message: str) -> None:
    """A warning about config.yml, once per process and not once per load. The web
    container loads the file for every page and every open tab's 3-second poll, so a
    warning per load is a log of nothing else. Said again after a restart, which is
    when somebody reads the log."""
    if message not in _WARNED:
        _WARNED.add(message)
        log.warning("%s", message)


def _on(value) -> bool:
    """A switch that starts something nobody asked for, read so only a yaml
    `true` turns it on.

    `is True` rather than bool(): a quoted "false" is a truthy string, and so
    are "no", [false] and {enabled: false}. For these five — probes on every
    save, a season read off a title, a POST to a webhook, sources: entries
    written with nobody watching, downloads started by a queue on its own
    timetable — a typo has to leave the thing off.
    """
    return value is True


# Problems PyYAML and ruamel word around a piece of the value itself. An
# unquoted value that starts with * is read as an alias, and one that starts
# with ! as a tag (or, with a second !, a tag handle), and each of these quotes
# the rest of it back: for a password typed without quotes, most of the
# password. Said as the fixed phrase instead, which is also the fix.
_QUOTES_THE_VALUE = ("found undefined alias", "could not determine a constructor for the tag",
                     "found undefined tag handle")
_UNQUOTED = "a value starting with * or ! (quote it)"


def _where(exc, problem: str | None = None) -> str:
    """A YAML parse error said as what went wrong and where, and nothing more.

    Its own str() carries a snippet of the text around each mark. `problem`
    and `context` say what kind of thing went wrong ("found unexpected end
    of stream", "while scanning a quoted scalar"), naming a character or a
    token's kind. A few name part of a value instead: an alias, a tag or a
    tag handle (see _QUOTES_THE_VALUE), and an anchor written twice, which is
    two values starting with the same &. Each of those is said as a fixed
    phrase, so what this returns never quotes a value. That holds for PyYAML,
    and for ruamel but for one: its duplicate-key problem quotes both of the
    key's values, so a caller that can be handed that says what went wrong
    itself, as `problem` (see configwriter._load). The marks' line and column
    count from 0.
    """
    def at(mark) -> str:
        return f"line {mark.line + 1}, column {mark.column + 1}"

    problem = problem or getattr(exc, "problem", None) or type(exc).__name__
    context, mark = getattr(exc, "context", None), getattr(exc, "context_mark", None)
    if problem.startswith(_QUOTES_THE_VALUE):
        problem = _UNQUOTED
    elif (context or "").startswith("found duplicate anchor"):
        # PyYAML's problem is "second occurrence", and the context names the
        # anchor, with the first one's mark
        problem, context = "a second value starting with the same & (quote them)", "the first"
    said = f"{problem} at {at(exc.problem_mark)}"
    if context and mark is not None:
        said += f", {context} from {at(mark)}"
    return said


def _unmarked(exc, text: str) -> str:
    """A PyYAML error that has no mark, said as what and where, and nothing more.

    The one it raises is ReaderError, for a character YAML doesn't allow
    anywhere: ESC from a pasted terminal escape, a form feed, NUL from an
    unclean shutdown. Its `position` counts characters into the text rather
    than lines, so this says it as a line and a column, the way _where says
    every other parse error, and names the character by its code point.
    Anything else with no mark says its kind.
    """
    position, character = getattr(exc, "position", None), getattr(exc, "character", None)
    if not isinstance(position, int):
        return type(exc).__name__
    line = text.count("\n", 0, position) + 1
    column = position - text.rfind("\n", 0, position)
    # the code point, as an int: PyYAML hands over ord() of the character
    code = f" (U+{character:04X})" if isinstance(character, int) else ""
    return f"a character YAML doesn't allow{code} at line {line}, column {column}"


def _block(value, name: str, holds: str) -> dict:
    """`value` as a block of settings, or refused by name.

    A scalar or a list where a block goes came out of Config.load as an
    AttributeError or a TypeError, and every page of the web UI said "a value
    of the wrong kind ('str' object has no attribute 'get')", naming nothing.
    `sonarr: http://sonarr:8989`, with no url: under it, is the likely one.
    `name` is where it is and `holds` what goes under it, for the message.
    Empty is the defaults, as `or {}` always read it: nothing under a block
    isn't a guess about what was meant. manage: doesn't come through here: with
    nothing under it, or {}, it's the defaults too, and a scalar is refused
    even when it's false, for the reason given where it's read.
    """
    value = value or {}
    if not isinstance(value, dict):
        raise SystemExit(f"config.yml: {name} has to be a block of settings, each indented "
                         f"under it ({holds}) as in config.example.yml")
    return value


# How much of a key a warning repeats: a setting's name is short, and a key is
# whatever was typed, which is not this program's to paste into a log whole.
_KEY_SAID = 40


def _unread(block: dict, known: frozenset, where: str) -> None:
    """Say, once per process, each key in `block` that Config.load doesn't read.

    A key under a block of settings is meant as one of them, and one this file
    doesn't know is nearly always one spelt wrong: `grace_dyas:` under fallback:
    ran the fallback on the default wait with nothing said. Said and not refused,
    the operator's choice (2026-10-21): a key a newer version reads, or a note kept
    under a block, must not stop the loop. The key is named, cut short and on one
    line, because it is the fix; its value is never said. `known` is a BLOCK_KEYS
    entry and `where` how a refusal names the block."""
    for key in block:
        if key in known:
            continue
        if isinstance(key, str) and key.isprintable():
            said = f"{key[:_KEY_SAID]}{'…' if len(key) > _KEY_SAID else ''}:"
        else:
            said = "a key that isn't plain text"
        _warn_once(f"config.yml: {where} holds {said}, which isn't one of its settings, so it "
                   "changes nothing. Check the spelling against config.example.yml")


# Long enough for any address, and short enough that what gets refused is never
# one. A hostname is 253 octets at most; a scheme, a port and Sonarr's URL Base
# on top of that don't come close.
_WEB_URL_MAX = 300

# RFC 3986's unreserved characters and sub-delims, plus the : / [ ] % that a
# scheme, a port, an IPv6 literal host and a percent-escape need — less the one
# sub-delim that matters inside an HTML attribute ('). @, ? and # are refused by
# name before this is reached and so cannot survive into the string it checks.
_ADDRESS_CHARS = re.compile(r"\A[A-Za-z0-9\-._~:/\[\]!$&()*+,;=%]+\Z")

# The three characters the allow-list above never sees, because urlsplit removes
# them from the string before it parses it. Checked separately and answered
# identically: one rule, one wording, so neither can be reworded off the other.
_PARSER_STRIPS = "\t\r\n"


def web_url(value) -> tuple[str, str]:
    """`sonarr.web_url` as an address a page may put in a link, or a refusal.

    Returns (url, reason); at most one is ever non-empty, and both empty means
    unset — which is the shipped default and is not a problem to report.

    Public, unlike every other helper in here, because the Settings form that
    saves this key validates with this rather than with a check of its own
    (web.save_sonarr_address). Two validators would mean a form that accepts
    what the loader then refuses — or the reverse, where a value saved from the
    form is one the next page load won't link to — and the operator finding out
    from the links not being there.

    This is the only Sonarr address anything renders, and it is never derived
    from, defaulted to, or fallen back to `sonarr.url`. That one is what the
    containers ask: a docker embedded-DNS name on the arr network, which the
    browser drawing the page cannot resolve, and which may carry a proxy login.
    sonarr._without_login is not a sanitiser for display either — it returns
    its input unchanged on two of its arms, and its job is keeping the login
    out of what requests asks and what exceptions quote.

    An href is worse than body text: it is in view-source, in the hover status
    bar, in "Copy link address", in history, in a bookmark, and it is sent to
    the proxy on click. The web UI has no auth in front of it and isn't meant
    to, so the rules here are the strict ones, and being strict costs nothing —
    a browser-facing Sonarr address has no reason to carry an @ at all, because
    the browser gets challenged and uses the keychain.

    Nothing in here ever echoes the value, which is the discipline _where keeps
    for a YAML error and for the same reason: a refusal that quoted the address
    would quote the login it was refused for.
    """
    return _address(value, "sonarr.web_url")


def _address(value, name: str) -> tuple[str, str]:
    """web_url's rules for any address config.yml holds, each refusal naming the key as `name`.
    verify.stt_url is held to them too: the Settings page shows it, and nothing it shows may
    carry a login."""
    bad_character = f"{name} has a character in it that can't be part of an address"
    if value is None:
        return "", ""
    if not isinstance(value, str):
        return "", f"{name} isn't an address"
    value = value.strip()
    if not value:
        return "", ""
    # First of the checks, because it bounds every one after it — and because
    # an address this long is not one anybody typed. See _WEB_URL_MAX.
    if len(value) > _WEB_URL_MAX:
        return "", f"{name} is longer than {_WEB_URL_MAX} characters"
    # Anywhere in the string, not just in the netloc: a password with an
    # unescaped "/" in it puts the @ into the path, so urlsplit reads no
    # username and the whole credential survives. __main__._sonarr_address
    # refuses exactly that case rather than guessing at it, and for a page it
    # is the refusal that's worth copying, not `check`'s disclosure.
    if "@" in value:
        return "", f"{name} has a login in it"
    # Before the parse rather than in the allow-list below, which is the only
    # place these three could be caught: urlsplit drops ASCII tab, CR and LF
    # from anywhere in the string before parsing it, so `:89\t89` came out as
    # port 8989 — a different address from the one submitted, stored under the
    # banner that says the address is saved, with nothing anywhere saying a
    # character had been dropped. Whitespace *around* the address is the strip
    # above and stays that way: trimming it changes no host and no port, and a
    # trailing space is already trimmed, so refusing a trailing newline while
    # accepting that would be a line drawn nowhere. Inside the address it is not
    # whitespace, it is the parser closing up two fragments.
    if any(character in value for character in _PARSER_STRIPS):
        return "", bad_character
    try:
        parts = urlsplit(value)
    except ValueError:  # "[" with no "]" after it
        return "", f"{name} isn't an address"
    # An allow-list, not a deny-list: a `javascript:` — hand-edited into the
    # file, or typed into the Settings form — reaching an href on a page with no
    # auth in front of it is script injection. Scheme-relative (//evil.example)
    # and bare (192.0.2.10:8989) are refused here too, and the form says so
    # rather than guessing a scheme: which one it guessed would decide whether
    # the link fails or silently downgrades a Sonarr behind TLS.
    if parts.scheme.casefold() not in ("http", "https"):
        return "", f"{name} isn't an http:// or https:// address"
    if parts.query or parts.fragment:
        # <base>/series/<slug> after either of those is a link that goes
        # nowhere, and an offer nobody can take is worse than no offer
        return "", f"{name} has a query or fragment on it"
    # What urlsplit parsed, never the string that was typed: an empty `?` or `#`
    # doesn't survive the round trip, so the string these checks passed and the
    # string that reaches the href have to be the one string. The three
    # characters it would have dropped without saying so are refused above
    # instead, which is the other half of the same rule.
    candidate = urlunsplit(parts)
    # ...and the rest of the checks are that one string's, for that reason.
    #
    # An allow-list again. A quote or an angle bracket in an href is the way out
    # of the attribute it sits in; a NUL, a \x0b or a U+2028 is a character the
    # parser and the eye disagree about; and `сonarr.lan` with a Cyrillic с is a
    # host that is not the one it reads as. Jinja's autoescape already stops the
    # quote leaving the attribute — this is the second lock, for the reason the
    # @ check gives: there is no auth in front of this, and one |safe added
    # later is the whole hole. An IDN host has to arrive punycoded, which is
    # what the browser sends anyway.
    if not _ADDRESS_CHARS.match(candidate):
        return "", bad_character
    # .hostname rather than .netloc: `http://:8989` has a netloc, which is
    # truthy, and no host at all — so this never fired and every row linked to
    # a dead one. It is "::1" for `http://[::1]:8989`, which is why the
    # brackets are in _ADDRESS_CHARS.
    if not parts.hostname:
        return "", f"{name} has no host in it"
    try:
        parts.port
    except ValueError:  # :99999, :abc — SplitResult.port only parses on demand
        # Refused for not parsing, not for being out of range: `http://x:` and
        # `http://x:0` are the browser's to sort out and the worst either costs
        # is one dead link.
        return "", f"{name} has a port that isn't one"
    return candidate.rstrip("/"), ""


# What each of the download queue's numbers is held to, by key. The Settings
# form reads these too, through number(), so the form and the loader draw the
# line in one place. Why each bound is where it is:
#   limit           1..50, whole. 0 would admit nothing and look like a full
#                   queue; turning the queue off is enabled: false.
#   max_hours       1..336 (a fortnight). Below an hour the cap kills ordinary
#                   downloads within minutes: a tiny number that reads as
#                   harmless and does the opposite of what the key is for,
#                   the shape of an interval_days of 0.001.
#   gap_minutes     0..1440 (a day). 0 is allowed and means no gap.
#   max_concurrent  1..50, whole. 0 reads as "turn the provider off", and that
#                   already has a key: max_per_run: 0.
BOUNDS = {
    "limit": {"lo": 1, "hi": 50, "whole": True},
    "max_hours": {"lo": 1, "hi": 336},
    "gap_minutes": {"lo": 0, "hi": 1440},
    "max_concurrent": {"lo": 1, "hi": 50, "whole": True},
    # the quality fallback's (FallbackSpec). A grace of 0 is allowed and means "the day it
    # airs", and a window past ten years would sweep the whole of a long show's gaps
    "grace_days": {"lo": 0, "hi": 365},
    "window_days": {"lo": 1, "hi": 3650},
    "max_grabs": {"lo": 1, "hi": 200, "whole": True},
    # how long a torrent may sit at "downloading metadata" before the fallback container clears
    # it. Under ten minutes a healthy magnet still asking the swarm for its metadata is thrown
    # away; past a week the switch does nothing anyone would notice
    "metadata_minutes": {"lo": 10, "hi": 10080},
    # how long a stalled download may go without progress before it is replaced. Under six hours
    # a swarm whose one seeder sleeps at night is given up on; past a month the switch does
    # nothing anyone would notice
    "stalled_hours": {"lo": 6, "hi": 720},
    # how long a torrent may sit in the watched qBittorrent category before it is reported
    # (LeftoverSpec). Under an hour every download going is on the list; past a year, none is
    "leftover_hours": {"lo": 1, "hi": 8760},
    # the episode splitter's (SplitSpec). A lead is how much of the episode before a piece may
    # open with when no keyframe is inside the black; past 10 s it is a scene, not a lead. A
    # time from the file's start runs to a day, which no file in a TV library comes near. A
    # gap is the stretch between two_cuts' two moments: a second to an hour. A black shorter
    # than 0.02 s is under one frame at 50 fps, and one over 5 s is a scene of its own
    "lead_seconds": {"lo": 0, "hi": 10},
    "split_at": {"lo": 0, "hi": 86400},
    "split_gap": {"lo": 1, "hi": 3600},
    "min_black": {"lo": 0.02, "hi": 5},
    # seconds between two calls to one OpenRouter model (VerifySpec). Past a minute a model adds
    # nothing to the gate's pace
    "openrouter_gap": {"lo": 0, "hi": 60},
    # The rest of the file's amounts, top level and under manage: and providers:. Most have no
    # ceiling, because none would mean anything and the forms that save two of them (Scan
    # every, a provider's max per run) have none either: a ceiling here and not there is a form
    # that saves what the loader refuses. The floors are where a smaller value stops being one:
    #   catalogue_limit         1, because 0 lists nothing, for every series.
    #   fuzzy_threshold         0 to 1, a difflib ratio. 1.5 is never reached, which turns the
    #                           fuzzy pass off without a word; that would be a setting of its own.
    #   max_runtime_ratio       1.5, because below it a listing that rounds, or TVDB leaving
    #                           the ads out of a runtime, refuses real episodes.
    #   interval_days           0.01, the Settings form's own floor. Below it the weekly scan
    #                           walks a whole catalogue every cycle.
    #   *_days that are whole   a ceiling of ten years, because each becomes a timedelta, and
    #                           one past what timedelta holds is an OverflowError mid-run.
    "max_per_run": {"lo": 0, "hi": None, "whole": True},
    "catalogue_limit": {"lo": 1, "hi": None, "whole": True},
    "fuzzy_threshold": {"lo": 0, "hi": 1},
    "max_runtime_ratio": {"lo": 1.5, "hi": None},
    "title_match_drift_days": {"lo": 0, "hi": 3650, "whole": True},
    "probe_retry_days": {"lo": 0, "hi": 3650, "whole": True},
    "max_probes_per_run": {"lo": 0, "hi": None, "whole": True},
    "catalogue_ttl_hours": {"lo": 0, "hi": None},
    "interval_days": {"lo": 0.01, "hi": None},
    "resolve_budget": {"lo": 0, "hi": None, "whole": True},
    "resolve_seconds": {"lo": 0, "hi": None},
}


def number(value, name: str, *, lo: float, hi: float | None,
           whole: bool = False) -> tuple[int | float | None, str]:
    """A numeric setting as the number it has to be, or a refusal naming it.

    Returns (value, "") or (None, reason); (None, "") means unset, which is the
    caller's default and not a problem to report. `name` is the key as the
    reader would find it in the file (queue.limit, providers.youtube.gap_minutes)
    and every reason starts with it. A whole number comes back as an int and
    anything else as a float, so 5.0 is 5 and a 24 is 24.0.

    Public, like web_url and for its reason: the Settings form that saves these
    keys validates with this rather than with a copy of its own, and two copies
    drift into a form that saves what the loader then refuses. The form turns
    its text into a number first, so a str only ever arrives from a hand edit.

    int() and float() are what every other number in this file goes through,
    and they are the wrong tools for these. int() takes true as 1 and quietly
    makes 2.5 into 2, and float() takes .nan, which compares false with
    everything: a cap of NaN hours is never passed, so it would never kill
    anything, and a NaN gap is either always over or never, depending on
    which way round the comparison is written. So each of those is refused,
    and said as what to write instead. The value itself is never echoed, which
    costs nothing here — the key and the range are the whole of the fix.

    `hi` None is no ceiling, and the range is said as "of `lo` or more".
    """
    if value is None:
        return None, ""
    wanted = (f"{name} has to be {'a whole number' if whole else 'a number'} "
              + (f"of {lo:g} or more" if hi is None else f"from {lo:g} to {hi:g}"))
    # before the number check, because a bool is an int: `limit: true` would
    # otherwise pass every check below as a queue of one place
    if isinstance(value, bool):
        return None, f"{wanted}, not true or false"
    # its own wording, because the fix is one keystroke: quoted, a number is
    # text, as "24" is to YAML
    if isinstance(value, str):
        return None, f"{wanted}, without quotes round it"
    if not isinstance(value, (int, float)):
        return None, wanted
    # an int is always finite, and math.isfinite on one past float's range
    # raises OverflowError rather than answering, so floats only
    if isinstance(value, float) and not math.isfinite(value):
        return None, f"{wanted}, and infinity and NaN aren't"
    # NaN passes this, both comparisons being false, which is why the check
    # above is its own and not left to this one
    if value < lo or (hi is not None and value > hi):
        return None, wanted
    if whole and isinstance(value, float) and not value.is_integer():
        return None, wanted
    if whole:
        return int(value), ""
    try:
        return float(value), ""
    except OverflowError:  # an int past a float's range, which only no ceiling lets this far
        return None, wanted


_TIME_OF_DAY = re.compile(r"\A([01]?[0-9]|2[0-3]):([0-5][0-9])\Z")


def time_of_day(value, name: str) -> tuple[str | None, str]:
    """A time of day as HH:MM, or a refusal naming `name`; (None, "") is unset.

    Public, like number(), because the Settings form checks with it.

    PyYAML reads an unquoted 3:30 or 23:59 as the base-60 numbers 210 and 1439 (YAML 1.1's
    sexagesimal ints; only a leading zero, as in 03:30, keeps it text), and ruamel, which writes
    config.yml for the Settings page, writes 23:59 unquoted, because in YAML 1.2 it is text. So
    a whole number from 0 to 1439 is read as the minutes past midnight it stands for, which is
    the time that was written. A bool is not one, though Python calls it an
    int. Nothing about the value is echoed: the key and the form are the whole of the fix."""
    if value is None:
        return None, ""
    wanted = f"{name} has to be a time of day as HH:MM, 24-hour (03:30)"
    if isinstance(value, int) and not isinstance(value, bool):
        if 0 <= value < 24 * 60:
            return f"{value // 60:02d}:{value % 60:02d}", ""
        return None, wanted
    if not isinstance(value, str):
        return None, wanted
    found = _TIME_OF_DAY.match(value.strip())
    if found is None:
        return None, wanted
    return f"{int(found.group(1)):02d}:{found.group(2)}", ""


def _profile_names(value, name: str) -> list[str]:
    """A list of Sonarr quality profile names. One name on its own is taken as a list of one,
    since that is what it means; anything else that isn't a list of text is refused by name."""
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise SystemExit(f"config.yml: {name} has to be a list of Sonarr quality profile names, "
                         "as in config.example.yml")
    return [v.strip() for v in value]


def _series_threshold(value, where: str) -> float | None:
    """A series' own fuzzy_threshold, held to what the top-level one is held to."""
    taken, refused = number(value, f"{where}: fuzzy_threshold", **BOUNDS["fuzzy_threshold"])
    if refused:
        raise SystemExit(f"config.yml: {refused}")
    return taken


def _titles(value, name: str) -> list[str]:
    """A list of episode titles, or none. One title on its own is a list of one; anything
    else that isn't a list of text is refused by name."""
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise SystemExit(f"config.yml: {name} has to be a list of episode titles, "
                         "as in config.example.yml")
    return [v.strip() for v in value]


def _entries(value, name: str, first: str) -> list:
    """_block for a list: `series:`, and each series' `sources:`."""
    value = value or []
    if not isinstance(value, list):
        raise SystemExit(f"config.yml: {name} has to be a list, each entry starting with "
                         f"- {first} as in config.example.yml")
    return value


def _filled(entry, name: str, needs: str) -> None:
    """One entry of an _entries list, refused where it is if there's nothing in
    it. `name` is where, and `needs` what an entry of that list can't do without."""
    if not entry:
        raise SystemExit(f"config.yml: {name} has nothing in it. Delete its -, or give it "
                         f"{needs} as in config.example.yml")


def _needs(entry: dict, key: str, name: str, what: str) -> None:
    """One entry of an _entries list, refused where it is if it hasn't got
    `key`, or has it with nothing after it. `what` is what goes there."""
    if entry.get(key) is None:
        raise SystemExit(f"config.yml: {name} has no {key}: ({what}). Give it one as in "
                         f"config.example.yml")


def _counted(value, name: str, default, key: str):
    """One of config.yml's amounts as it has it, `default` when it isn't set,
    and refused by name when it's anything number() refuses. `key` picks the
    bounds out of BOUNDS, `name` is where it is in the file.

    A SystemExit like every other refusal in here, so the fetch loop keeps the
    last config that loaded and the web UI shows the sentence, rather than a
    queue running on a cap of NaN hours. Not a bare int() or float(), which
    raise ValueError on a word with the word in the message, for the loop's
    reload to log, and take .nan (a fuzzy pass that never matches) and a 5.9
    (as 5) without a word."""
    got, reason = number(value, name, **BOUNDS[key])
    if reason:
        raise SystemExit(f"config.yml: {reason}")
    return default if got is None else got


def _whole(value) -> int | None:
    """`value` as the whole number it is, or None where it isn't one.

    Read the way manage._season_of reads a stored season: a "2" is 2 and a 2.0
    is 2, but a bool, a 2.5, a word or a list is not a number at all. The
    callers each say which key they were reading.
    """
    if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _counting(value, lo: int, refusal: str) -> int | None:
    """One of a series entry's whole numbers (tvdb_id, seasons_from,
    min_duration), None where it isn't set, and refused with `refusal` where it
    isn't one or is under `lo`.

    Read as `seasons:` reads its numbers (_whole), so a "2019" in quotes is 2019,
    as int() read it. Not int() itself, which takes true as 1 and a 2.5 as 2
    without a word, and raises on a word or .nan with the value in its message.
    The refusal names the key and never the value."""
    if value is None:
        return None
    got = _whole(value)
    if got is None or got < lo:
        raise SystemExit(refusal)
    return got


def _seasons(value, where: str) -> list[int] | None:
    """`seasons:` as the list of season numbers it has to be, or refused by name.

    The one value this file used to copy through untouched, and `seasons: 2026`
    — for a show whose seasons are calendar years, which is exactly what the
    example uses seasons: for — was carried three files off to
    sonarr._in_scope's `e.season not in seasons` and raised a TypeError there.
    That is not a shape anything downstream can say anything useful about: the
    fetch loop backed off every cycle and fetched nothing at all, including the
    series that were written correctly; web._Guarded read the TypeError as
    Sonarr not answering, so the page and `check` both told the reader to go
    and look at a healthy Sonarr; and the edit form, which joins this list to
    prefill its field, was a bare 500. Refused here, where every other shape
    this file can't use is refused.

    The numbers are coerced the way seasons_from and min_duration already are:
    a "2025" from a quoted list never equalled Sonarr's 2025, so the series
    quietly fetched nothing and said nothing was wrong. An empty list still
    means a list of no seasons, as `seasons: []` has always read.
    """
    if value is None:
        return None
    numbers = [_whole(season) for season in value] if isinstance(value, list) else [None]
    if None in numbers:
        raise SystemExit(f"config.yml: {where}: seasons: has to be a list of season numbers, "
                         f"e.g. [2025, 2026]. For \"this season and anything later\" use "
                         f"seasons_from: as in config.example.yml")
    return numbers


def _season(value, name: str) -> None:
    """A source's own `season:`, refused by name where it isn't a season number.

    One number rather than a list: the collection this entry points at is one
    season's worth of episodes and the API doesn't say which (see
    sources.curiositystream). CuriositystreamSource.__init__ int()s it, so a
    word here used to raise ValueError out of sources.build in the middle of a
    run. Checked for every source type, not just the ones that take a season —
    the per-source yt_dlp block is checked the same way, by ytdlopts.clean over
    every source whatever its type, and a season that isn't a number is a typo
    whichever type it was typed under.
    """
    if value in (None, ""):  # as CuriositystreamSource reads them: no season
        return
    if _whole(value) is None:
        raise SystemExit(f"config.yml: {name}: season: has to be a season number, e.g. 2, "
                         f"as in config.example.yml")


def _seconds(value) -> bool:
    """A timeout as requests takes one: an int or a float. Not a bool or a
    string, which urllib3 refuses (a quoted 30 as much as a yes), and not NaN or
    infinity, which it hands on to a socket that refuses them. Each of those
    fails every request the source makes, and the source lists nothing."""
    if isinstance(value, bool):
        return False
    return isinstance(value, int) or (isinstance(value, float) and math.isfinite(value))


def _hours(value) -> bool:
    """A number of hours as the runner reads one, with float(): a "24" as well
    as a 24. Not a bool, which float() reads as 1.0 or 0.0, and not NaN or
    infinity, against which a cached listing is never old enough to list again."""
    if isinstance(value, bool):
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):  # a list, a word, an int past a float's range
        return False


@dataclass(frozen=True)
class _Kind:
    """What one option under a source is read as. `said` is the kind as a
    refusal puts it ("has to be text"), `takes` whether a value is one, and
    `text` whether it is text: a value YAML read as something else is text
    again in double quotes, and the refusal says so."""

    said: str
    takes: Callable[[object], bool]
    text: bool = False


_TEXT = _Kind("text", lambda value: isinstance(value, str), text=True)
# ...or nothing after the key, which the source reads as there being none: a
# label that names the source by its type, no pattern
_TEXT_OR_NOTHING = _Kind("text", lambda value: value is None or isinstance(value, str),
                         text=True)


def _strips(value) -> bool:
    """A title_strip as YoutubeSource reads one: text, nothing after the key
    (nothing to take out), or a list of text, each item taken out in turn. Not
    an empty list, or an empty item in one: neither takes anything out, and
    each is a list somebody stopped writing. An item with nothing after its `-`
    is None, which isn't text."""
    if isinstance(value, list):
        return bool(value) and all(isinstance(item, str) and item for item in value)
    return value is None or isinstance(value, str)


# The kind of every option a source takes, by name: each shipped source class's
# constructor parameters, and the options read off SourceSpec.options by name
# (its label, and the runner's catalogue_limit and catalogue_ttl_hours). Two
# are not here, because each has a check of its own: `season` (_season) and
# the `yt_dlp:` block (ytdlopts.clean). A key that isn't here is one nothing
# reads: Config.load lets it through, and the source class drops it
# (**_ignored). tests/test_config_source_option_kinds.py fails on a parameter
# or a read missing from this, and on an entry nothing reads. The series form
# holds the two numbers it has fields for to these before it writes
# (web._parse_source), so it can't save one this refuses.
SOURCE_OPTIONS = {
    "label": _TEXT_OR_NOTHING,
    "url": _TEXT,
    "show": _TEXT,
    # a CuriosityStream collection's id, which written bare is an int, or the
    # address it was pasted from (sources.curiositystream.series_id)
    "series": _Kind("a series id or its address",
                    lambda value: isinstance(value, str)
                    or (isinstance(value, int) and not isinstance(value, bool))),
    "title_strip": _Kind("text, or a list of text that isn't empty and has no empty item",
                         _strips, text=True),
    "title_regex": _TEXT_OR_NOTHING,
    "timeout": _Kind("a number of seconds", _seconds),
    # the runner int()s it, which reads a "40" as 40, and a 2.5 as 2 and true as
    # 1: what _whole takes is what int() reads as the number written
    "catalogue_limit": _Kind("a whole number", lambda value: _whole(value) is not None),
    "catalogue_ttl_hours": _Kind("a number of hours", _hours),
    # 10's: whether a show is in segments, pinned (sources.tenplay)
    "segments": _Kind("true or false", lambda value: isinstance(value, bool)),
    # 10's: whether a two-story half-hour is cut at its middle ad break (sources.tenplay)
    "split_at_break": _Kind("true or false", lambda value: isinstance(value, bool)),
    # any source's: whether its seasons are numbered by year, where the provider
    # reference's default isn't what this source does (matcher.seasons_by_year)
    "year_seasons": _Kind("true or false", lambda value: isinstance(value, bool)),
    # any source's that titles its cards with the broadcast day (10's): whether a card takes its
    # number from the one episode Sonarr has that day (matcher.numbers_by_day)
    "match_by_day": _Kind("true or false", lambda value: isinstance(value, bool)),
}

# What YAML made of a bare value meant as text, by the type it came back as,
# for a refusal to say. In double quotes YAML reads any of them as the text
# written. The bool first, because a bool is an int.
_READ_AS = ((bool, "true or false (a bare yes, no, on or off is one)"),
            ((int, float), "a number"),
            (datetime.date, "a date"))

# Text that YAML 1.1 reads, written without quotes, as the number Python reads
# it as: plain decimal digits, with a sign and a fraction or without. int() and
# float() take more, and without quotes YAML reads some of it as something
# else: 1e3 is text to it, 030 the octal 24, and digits outside ASCII aren't
# digits to it at all. The rest is left out whole rather than sorted case by
# case, and for it a refusal says what the option has to be and no more.
_PLAIN_NUMBER = re.compile(r"[-+]?(?:0|[1-9][0-9]*)(?:\.[0-9]*)?")


def _unquoted(value):
    """The number YAML would read `value`, text that was in quotes, as without
    them: an int, or a float where it has a point. None where it isn't plain
    decimal digits (_PLAIN_NUMBER), for which taking the quotes off is no way
    out."""
    if not isinstance(value, str) or not _PLAIN_NUMBER.fullmatch(value):
        return None
    try:
        return float(value) if "." in value else int(value)
    except ValueError:  # past the 4300 digits int() reads out of text
        return None


def _called(source: dict) -> str:
    """What a refusal calls a source after its number: its label where it has
    one, as SourceSpec.label does, and its type where it hasn't. A label that
    isn't text doesn't name it: it is what is being refused."""
    label = source.get("label")
    return label if isinstance(label, str) and label else str(source["type"])


def _option(value, option, name: str) -> None:
    """One option under a source, refused by name where its value isn't the
    kind SOURCE_OPTIONS says it is read as. An option that isn't in there is
    let through.

    A source's options are handed to its class, and to the runner, as they are,
    and PyYAML reads YAML 1.1, where a bare yes, no, on or off is a bool. So
    `title_strip: yes` would raise in YoutubeSource._clean on the first video of
    every cycle, `url: yes` in the constructor, and `catalogue_limit: yes` would
    be int(True), a listing one video deep that nothing says anything about.
    Refused here, with every other shape this file can't use: at the first load
    that is fatal, and mid-run the loop keeps the last config that loaded.

    `name` is the series and the source, by number and by what _called calls
    it. Never the value: an address can carry a login, and the option and its
    kind are the whole of the fix. Where text was meant and YAML read something
    else, the way out is double quotes, and the refusal says so. A yes or a no
    where a number or an id goes is said as not true or false, because quoting
    it is no way out there. And a number in quotes where the option takes the
    number and not the text (`timeout: "30"`, which requests refuses) is told
    to lose them, where without them YAML reads it as a number the option
    takes (_unquoted).
    """
    kind = SOURCE_OPTIONS.get(option)
    if kind is None or kind.takes(value):
        return
    said = f"config.yml: {name}: {option}: has to be {kind.said}"
    if kind.text:
        read_as = next((what for cls, what in _READ_AS if isinstance(value, cls)), None)
        if read_as:
            said += f", and YAML read it as {read_as}. Write it in double quotes"
    elif isinstance(value, bool):
        said += ", not true or false"
    else:
        number = _unquoted(value)
        if number is not None and kind.takes(number):
            said += ", and in quotes it is text. Write it without them"
    raise SystemExit(said)


# Every top-level key Config.load reads, for the check that a config.yml has at
# least one of them. Kept here beside the class rather than derived from it: the
# reads are scattered through one long function, and a key added there and
# forgotten here would make a config holding only that key refused as if it were
# empty. tests/test_config_empty.py reads load's source for every raw.get() and
# fails on one that isn't listed. `recon` is not in it on purpose: it is refused
# by name, with its own message, before this is looked at.
TOP_LEVEL_KEYS = frozenset({
    "sonarr", "staging_dir", "sonarr_staging_dir", "series", "dry_run", "max_per_run",
    "catalogue_limit", "fuzzy_threshold", "refuse_date_ties", "title_match_drift_days", "yt_dlp",
    "placeholder_titles", "floor_per_source", "fuzzy_words_veto", "max_runtime_ratio",
    "probe_cache",
    "probe_retry_days", "max_probes_per_run", "validate_playability", "catalogue_cache",
    "catalogue_ttl_hours", "status_cache", "cutoff_cache", "progress_file", "schedule_file",
    "request_file", "manual_file", "downloads_file", "credentials_file", "notify", "providers",
    "manage", "queue", "dns_fallback", "fallback", "fallback_file", "split", "split_file",
    "verify", "verify_file", "manual_grab", "leftover_torrents",
})

# Every key Config.load reads inside each block, for _unread: a key under a block that
# isn't here is said once per process. tests/test_config_unread_keys.py reads load's
# source for every <block>.get("key") and fails on one missing here, and on one here
# that nothing reads. Top-level keys are not checked this way: a config.yml can carry
# keys that belong to some other tool (see TOP_LEVEL_KEYS). manage.auto_add has a
# warning of its own, so it is known here.
BLOCK_KEYS = {
    "sonarr": frozenset({"url", "api_key", "web_url"}),
    "notify": frozenset({"enabled"}),
    "series": frozenset({"tvdb_id", "sources", "note", "seasons", "seasons_from",
                         "min_duration", "check_air_date", "ignore_air_date", "fuzzy_threshold",
                         "fuzzy_words_veto", "placeholder_numbering_veto"}),
    # a source's options are checked against SOURCE_OPTIONS by kind; these three
    # have checks of their own
    "source": frozenset(SOURCE_OPTIONS) | {"type", "season", ytdlopts.SOURCE_KEY},
    "providers": frozenset({"max_per_run", "gap_minutes", "max_concurrent",
                            ytdlopts.SOURCE_KEY}),
    "manage": frozenset({"enabled", "interval_days", "platforms", "auto_source",
                         "read_seasons", "quality_profile", "root_folder", "monitor",
                         "resolve_budget", "resolve_seconds", "state_file", "auto_add"}),
    "queue": frozenset({"enabled", "limit", "max_hours"}),
    "fallback": frozenset({"enabled", "grace_days", "window_days", "run_at", "max_grabs",
                           "skip_profiles", "clear_metadata_stalls", "metadata_minutes",
                           "clear_stalled_downloads", "stalled_hours"}),
    "yt_dlp": frozenset({"format", "merge_output_format", "extra_opts"}),
    "leftover_torrents": frozenset({"enabled", "qbittorrent_url", "category", "hours"}),
    "split": frozenset({"enabled", "lead_seconds", "hold_original", "smart_cut", "series"}),
    # one series' entry under split.series
    "split_series": frozenset({"rule", "at", "gap_min", "gap_max", "min_black",
                               "needs_silence", "stretch", "leave_out"}),
    "verify": frozenset({"enabled", "stt_url", "same_video", "title_cards", "openrouter_gap",
                         "still", "subtitles", "audio"}),
    "manual_grab": frozenset({"tenplay_login"}),
}


def _hostnames(raw) -> list:
    """`dns_fallback:`, a list of names, each as dnsfallback.HOSTNAME has one.
    Nothing after the key is none. A name that isn't one is refused by its
    place in the list and never quoted: it is a line of the operator's, and
    what is wrong with it is that it isn't a name. A bare name where the list
    goes is refused too, since it reads as one name and would be taken as its
    letters."""
    from .dnsfallback import HOSTNAME

    if raw is None:
        return []
    if not isinstance(raw, list):
        raise SystemExit("dns_fallback: has to be a list of host names, e.g. [pubads.g.doubleclick.net], "
                         "as in config.example.yml")
    for n, name in enumerate(raw, 1):
        if not (isinstance(name, str) and HOSTNAME.fullmatch(name.rstrip("."))):
            raise SystemExit(f"dns_fallback: item {n} is not a host name (letters, digits, hyphens and dots, "
                             "like pubads.g.doubleclick.net)")
    return list(dict.fromkeys(name.lower().rstrip(".") for name in raw))


class NotYaml(ValueError):
    """config.yml doesn't parse. A ValueError, which is what it has always been
    to everything that catches one; its own class so the web UI can tell it
    from a value Config.load couldn't convert, and show its message as it is.
    That says where, never what (see _where). configwriter raises it too, for
    what ruamel won't load, which includes a key written twice, and, as its
    NotWritable, for a write whose result neither parser would load
    (configwriter._reads_back)."""


@dataclass
class SourceSpec:
    type: str
    options: dict = field(default_factory=dict)

    @property
    def label(self) -> str:
        return self.options.get("label") or self.type


@dataclass
class ProviderSpec:
    """Settings that belong to a *provider*, not to one series' use of it.

    The middle layer of three, and each layer exists because something real
    lives at exactly that scope:

        global      this box's manners     (max_per_run, yt_dlp.extra_opts)
        provider    this service's limits  (here)
        source      this one address       (SourceSpec.options)

    max_per_run is the one that forced this. A single global budget is spent by
    whichever series is processed first, so a run that finds thirty YouTube
    episodes never reaches CuriosityStream at all — and the provider you most
    want to go easy on is the paid one with a rate limit, which is precisely the
    one a global counter starves. Per-provider, a run can be told "twenty in
    total, and no more than three of them from CuriosityStream".

    None means no limit of its own: that provider is bounded only by the global
    max_per_run, which is today's behaviour and stays the default.

    With the download queue on (QueueSpec), this layer also carries the
    service's manners towards it: gap_minutes, how long after one download from
    here starts before the next may, and max_concurrent, how many from here may
    run at once. Both are per provider for the reason max_per_run is — YouTube
    rate-limits a box that asks too fast, and a paid CuriosityStream account
    is the one to go easiest on. With the queue off they pace only what it
    still holds while that drains, and after that nothing: the loop downloads
    one thing at a time anyway. None for either is the
    built-in default for that provider (see downloads.py), so a block nobody
    wrote them into still equals ProviderSpec().
    """

    max_per_run: int | None = None
    # yt-dlp options for every source of this type, beaten by a source's own.
    # Same closed vocabulary — see ytdlopts.KEYS.
    ytdl: dict = field(default_factory=dict)
    # minutes, start to start, and 0 is no gap. None = the built-in default
    gap_minutes: float | None = None
    # None = the built-in default, which for most providers is no cap
    max_concurrent: int | None = None


@dataclass
class NotifySpec:
    """Tell a webhook when a file gets stuck in staging. See notify.py.

    Off, and it takes two things to turn on: `notify.enabled` in config.yml and
    NOTIFY_WEBHOOK_URL in the environment. The address never comes from the
    yaml, for the reason the Sonarr API key doesn't: a Home Assistant webhook id
    or an ntfy topic is a password shaped like a URL, this repo is public, and
    config.yml is the file people paste into issues.
    """

    enabled: bool = False
    # repr=False, so a Config that ends up in a traceback or a log line doesn't
    # take the address with it
    url: str = field(default="", repr=False)


@dataclass
class SeriesSpec:
    tvdb_id: int
    sources: list[SourceSpec]
    note: str = ""
    seasons: list[int] | None = None  # None = every season sonarr says is missing
    # "this season and anything later". The honest way to say "the source
    # doesn't reach back before 2019" for a show whose seasons are calendar
    # years: an explicit `seasons` list saying the same thing silently stops
    # including new seasons the moment the year ticks over, which is a grabber
    # that quietly retires itself on New Year's Day.
    seasons_from: int | None = None
    # seconds — below this it's a promo clip, not an episode. None = work it out
    # from how long this source's videos usually are (see runner._derive_floor);
    # a number here overrides that outright.
    min_duration: int | None = None
    # whether a candidate's date has to agree with Sonarr's before it's taken.
    #
    # Off, because on iview it mostly can't. The date a catch-up service puts on
    # a video is when the video went up, and a season goes up in one drop: all
    # seven of Dr Karl's How Things Work S01 carry 2025-01-07 against TVDB's
    # weekly broadcast dates, so the disagreement grows by seven days an episode
    # and reached six weeks by E08. Nine correct matches an hour were being
    # refused on that, and no window wide enough to pass them is narrow enough
    # to catch anything.
    #
    # Turn it on for a series whose source dates its videos honestly — a YouTube
    # channel posting one episode a week — where the date is real evidence and
    # worth keeping as a check on the weaker title matches. It is a per-series
    # setting rather than per-source because it describes the show's publishing
    # habits, which is the thing that actually varies.
    check_air_date: bool = False
    # want an episode whatever Sonarr says about when it aired, including when it
    # says nothing. Off, so an episode needs an air date on or before today to be
    # wanted (sonarr._in_scope): an undated one may not have aired, and a future
    # one hasn't. TVDB has no dates at all for some series (Destination Moon,
    # from CuriosityStream, which has none to give), and those were never wanted,
    # so never fetched. On, an undated episode is wanted, for a running series as
    # much as an ended one. A future-dated one only once Sonarr has the series as
    # ended (sonarr.has_ended): a running series has episodes TVDB dates ahead,
    # and those are wanted on their day rather than as a no-match every run
    # until then. It changes what is wanted, not how a candidate is matched:
    # check_air_date and the date passes still read the dates there are.
    ignore_air_date: bool = False
    # this series' own fuzzy bar, over config.yml's fuzzy_threshold. A show whose
    # titles follow a formula ("Pups Save the X") crosses 0.82 on the formula
    # alone, and a higher bar for it alone leaves every other series as it is.
    fuzzy_threshold: float | None = None
    # this series' own fuzzy_words_veto, over config.yml's: on for a show whose titles
    # follow a formula, where the veto refuses the wrong episode, and left to the top
    # level elsewhere, where it also refuses retitled uploads. None: config.yml's.
    fuzzy_words_veto: bool | None = None
    # refuse a stated or printed number for an episode with a placeholder title ("Episode
    # 8") when a video in the same listing numbered for the same season, the claimant
    # included, is named for a different episode than its number names
    # (matcher.numbering_match). For a re-upload channel whose numbers can stop being
    # TVDB's partway through: Bondi Vet's calls Cook Islands, TVDB's S07E10, "Season 7 Ep
    # 8", and S07E08 is "Episode 8", which nothing else checks a number against. Off,
    # because it changes what matches; per series, because whether a channel's numbers can
    # be trusted is a fact about the one show.
    placeholder_numbering_veto: bool = False


@dataclass
class ManageSpec:
    """The weekly "what's on iview that Sonarr has never heard of" scan.

    `auto_source` is off, and that default is the whole design. A scan is
    read-only and costs one request per platform; writing `sources:` entries is
    what makes the runner start fetching, and it should take a deliberate act to
    turn on.

    What it will never do is add a series to Sonarr. There was a setting for
    that (`auto_add`) and it is gone: the library is somebody's own statement of
    what they want, and a timer is not entitled to an opinion about it. See
    manage.auto_source. `quality_profile` and `root_folder` are still needed by
    the add-a-series button, which is a person pressing it.
    """

    enabled: bool = True
    interval_days: float = 7
    platforms: list = field(default_factory=lambda: ["iview"])
    auto_source: bool = False
    # read "(Season N)" off a CuriosityStream collection's title: look the show
    # up without it, believe it only if TVDB's series has that season, and write
    # N into the `sources:` entry. Off by default. See manage.lookup_title.
    read_seasons: bool = False
    quality_profile: str = ""
    root_folder: str = ""
    # Sonarr's addOptions.monitor for the add button, and "none" is the default.
    #
    # An add that writes the show's `sources:` entry (every add from Manage shows
    # with a platform something here can fetch) arrives monitored regardless,
    # with "none" read as "all": the fetch loop skips what Sonarr doesn't
    # monitor, so an unmonitored one would be fetched from nothing. See
    # manage.add_to_sonarr. A narrower setting (future, firstSeason) is kept.
    #
    # "none" still holds for an add with no source, which is inert only if it
    # arrives unmonitored. A Sonarr with RSS indexers and a download client
    # attached (which is most of them) will happily start grabbing episodes of
    # anything monitored, and nothing here would be fetching that one at all.
    monitor: str = "none"
    # how many shows one scan will ask the platform and TVDB about, and how
    # long it may spend doing it. Resolutions are cached for good, so these are
    # a first-fill rate rather than a recurring cost. The seconds cap is the one
    # that matters: a TVDB lookup through Sonarr averages 3.3s, and the scan
    # rides the loop that answers "Run now". See manage.RESOLVE_SECONDS.
    resolve_budget: int = 250
    resolve_seconds: float = 300
    state_file: Path = Path("/config/.manage.json")


@dataclass
class QueueSpec:
    """The download queue. See downloads.py and pump.py. Off: a queue that
    started itself would be a behaviour change nobody asked for."""

    enabled: bool = False
    # places for unfinished downloads: waiting plus downloading. One that's
    # importing has stopped talking to the provider, so it holds no place
    limit: int = 5
    # the cap: hours of wall-clock time since an attempt first started, after
    # which that download is killed. Time spent waiting for its first start
    # doesn't count, and nor does a start taken back because it never reached
    # the provider (the child couldn't be started, or couldn't load
    # config.yml or reach Sonarr). After it the clock runs on, through a
    # restart or a stop that sends the download back to waiting to resume, so
    # a box that was off for longer than this kills the attempt when it's
    # back; a kill clears it, and the one retry gets a cap of its own
    max_hours: float = 24.0


@dataclass
class ManualGrabSpec:
    """The Manual grab page's switch. See docs/sources/tenplay.md.

    tenplay_login gives a pasted address that is exactly a 10 episode's
    (sources.tenplay.episode_address) the 10 login: for the page's look-up,
    and for the download, inline or queued. Off: the web UI has no login, so
    with it on anyone who can reach the page can have the box fetch a 10
    episode on the operator's account, and that is the operator's to decide.
    Only config.yml sets it, never the Settings page, for the same reason."""

    tenplay_login: bool = False


@dataclass
class FallbackSpec:
    """The quality fallback: an x264 for an episode past its grace period with no x265. See
    fallback.py. Off: it grabs releases Sonarr's own rules turned down, which is a thing to be
    asked for and not a thing to find running."""

    enabled: bool = False
    # how long after an episode airs before anything but an x265 will do
    grace_days: float = 3.0
    # how far back it looks. Older gaps are left alone: thousands of them are years old
    window_days: float = 60.0
    # once a day at this local time (the container's TZ). Text, HH:MM
    run_at: str = "03:30"
    # grabs one run may make, so a long gap in many series can't flood the download client
    max_grabs: int = 25
    # series on these quality profiles are skipped. Streaming Rip is the fetch loop's: those
    # series come from iview and YouTube, and no release is better than the broadcaster's
    skip_profiles: list = field(default_factory=lambda: ["Streaming Rip"])
    # Torrents in Sonarr's queue stuck at qBittorrent's "downloading metadata" (a magnet that
    # never found a peer) are removed, blocklisted and searched for again once they have sat
    # there this many minutes. Its own switch, not `enabled`'s: it acts on whatever Sonarr
    # grabbed, not only on the fallback's grabs. Off, because it removes downloads.
    clear_metadata_stalls: bool = False
    metadata_minutes: float = 30.0
    # Torrents stalled with no connections whose size left hasn't gone down for this many hours
    # are replaced, but only when Sonarr's own search has a release of the episode it would take
    # but for the stalled one in its queue. Its own switch, off, because it removes downloads.
    clear_stalled_downloads: bool = False
    stalled_hours: float = 48.0


@dataclass
class LeftoverSpec:
    """Torrents left behind in one qBittorrent category, listed on the web pages. See
    leftovers.py. Off: it asks a program this stack otherwise only reaches through Sonarr. It
    reads and never removes. Run by the quality fallback's container, whatever `fallback:` says."""

    enabled: bool = False
    # qBittorrent's web address on the arr network. No login is sent, so it has to let this
    # container in without one, and an address with a login in it is refused
    url: str = "http://qbittorrent:8080"
    # the one category looked at, exactly. Required when enabled: empty is qBittorrent's
    # "uncategorised", which nobody means by leaving it out
    category: str = ""
    # how long a torrent may be there: counted from when it finished, or from when it was added
    # for one that hasn't
    hours: float = 24.0


def _leftover_block(raw) -> LeftoverSpec:
    """`leftover_torrents:` as a LeftoverSpec, or refused by name. The address is never quoted
    back: see _address."""
    block = _block(raw, "leftover_torrents:", "enabled:, qbittorrent_url:, category:, hours:")
    _unread(block, BLOCK_KEYS["leftover_torrents"], "leftover_torrents:")
    url, refused = _address(block.get("qbittorrent_url"), "leftover_torrents.qbittorrent_url")
    if refused:
        raise SystemExit(f"config.yml: {refused}")
    category = block.get("category")
    if category is not None and not isinstance(category, str):
        raise SystemExit("config.yml: leftover_torrents.category has to be text, the category's "
                         "name as qBittorrent shows it")
    spec = LeftoverSpec(
        enabled=_on(block.get("enabled")),
        url=url or LeftoverSpec.url,
        category=(category or "").strip(),
        hours=_counted(block.get("hours"), "leftover_torrents.hours", LeftoverSpec.hours,
                       "leftover_hours"),
    )
    if spec.enabled and not spec.category:
        raise SystemExit("config.yml: leftover_torrents.category has to name the qBittorrent "
                         "category to look at, since enabled: is true")
    return spec


# How a series' files are cut. See reefarr/split/rules.py for what each does.
SPLIT_RULES = ("middle", "two_cuts", "fixed")
# Where two_cuts puts the stretch between its two moments (Arthur's "A Word From Us Kids"):
# on the end of the first episode, on the start of the second, or in neither.
SPLIT_STRETCH = ("first", "second", "dropped")


@dataclass
class SplitRule:
    """One series' rule under split.series. The defaults are `middle`'s, and every setting
    but `rule` and `leave_out` is used by two_cuts or fixed alone."""

    rule: str = "middle"
    # seconds from the file's start: where two_cuts looks for the end of the first story, and
    # where fixed cuts (None for fixed is the middle, k·D/n). two_cuts needs one
    at: float | None = None
    # two_cuts: the second moment starts this many seconds after the first one ends, or more,
    # and no more than gap_max
    gap_min: float = 60.0
    gap_max: float = 150.0
    # the shortest black that counts as one, and whether it has to overlap a silence. Ready Jet
    # Go!'s joins are one to three frames of black with the music carrying straight over
    min_black: float = 0.10
    needs_silence: bool = True
    stretch: str = "first"
    # Sonarr file ids the operator left out of this series' approval
    leave_out: list = field(default_factory=list)


@dataclass
class SplitSpec:
    """The episode splitter: files in the library that hold more than one episode, cut into one
    file per episode once the operator approves their series on the Episode splitter page. See
    docs/splitting.md. Off: switched on, it measures every such file, and an approval changes
    the library."""

    enabled: bool = False
    # how much of the episode before a piece may open with when no keyframe is inside the black
    lead_seconds: float = 2.0
    # a copy of each original kept in staging until its pieces are checked. Sonarr recycles the
    # original as soon as the first piece imports, so without it the recycle bin, emptied after
    # seven days, is the only way back
    hold_original: bool = True
    # a file with no keyframe near its black is cut anyway: the piece after the black is
    # re-encoded from there to its first keyframe and stream-copied from that keyframe on, where
    # its video can be matched (reefarr/split/smart.py). Off, those files are left out
    smart_cut: bool = False
    # per series, keyed by TVDB id. A series with no entry is cut by `middle`
    series: dict = field(default_factory=dict)


def _yes_no(value, name: str, default: bool) -> bool:
    """A switch that is on unless it's switched off (hold_original, needs_silence), read so
    only a yaml true or false sets it and anything else is refused by name. Not _on, which is
    for a switch that starts something and so reads a typo as off: a typo here would be a
    held copy nobody asked to give up. split.smart_cut is read this way too, though it is off
    unless switched on: a typo in it is said by name rather than left to look like the files
    it would cut have nothing to cut them with."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    raise SystemExit(f"config.yml: {name} has to be true or false")


def _tvdb_key(key, name: str) -> int:
    """A key under split.series as the TVDB id it is: ruamel writes the page's keys as numbers,
    and a hand edit may quote one. A bool, a negative, a 2.5 or a word is refused."""
    if isinstance(key, str) and key.isascii() and key.isdigit():
        key = int(key)
    if isinstance(key, bool) or not isinstance(key, int) or key < 1:
        raise SystemExit(f"config.yml: {name} has a key that isn't a TVDB id (a whole number)")
    return key


def _file_ids(value, name: str) -> list:
    """split.series.<id>.leave_out: Sonarr file ids, whole numbers of 1 or more."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise SystemExit(f"config.yml: {name} has to be a list of Sonarr file ids")
    out = []
    for item in value:
        got = _whole(item)
        if got is None or got < 1 or isinstance(item, str):
            raise SystemExit(f"config.yml: {name} has to be a list of Sonarr file ids "
                             "(whole numbers)")
        if got not in out:
            out.append(got)
    return out


def _split_block(raw) -> SplitSpec:
    """config.yml's `split:` as a SplitSpec, or a SystemExit naming what's wrong.

    Its own function rather than inline in Config.load, because split.series is a block per
    series: tests/test_config_unread_keys.py reads this function's source for the keys of both
    `split_raw` and `rule_raw`."""
    split_raw = _block(raw, "split:", "enabled:, lead_seconds:, hold_original:, smart_cut:, "
                                      "series:")
    _unread(split_raw, BLOCK_KEYS["split"], "split:")
    series_raw = _block(split_raw.get("series"), "split.series:",
                        "one block per TVDB id, each with rule: and its settings")
    series = {}
    for key, rule_raw in series_raw.items():
        tvdb = _tvdb_key(key, "split.series")
        where = f"split.series.{tvdb}"
        if tvdb in series:
            raise SystemExit(f"config.yml: split.series has {tvdb} twice")
        rule_raw = _block(rule_raw, f"{where}:", "rule:, at:, gap_min:, gap_max:, min_black:, "
                                                 "needs_silence:, stretch:, leave_out:")
        _unread(rule_raw, BLOCK_KEYS["split_series"], f"{where}:")
        rule = rule_raw.get("rule")
        rule = "middle" if rule is None else rule
        if rule not in SPLIT_RULES:
            raise SystemExit(f"config.yml: {where}.rule has to be one of "
                             f"{', '.join(SPLIT_RULES)}")
        stretch = rule_raw.get("stretch")
        stretch = "first" if stretch is None else stretch
        if stretch not in SPLIT_STRETCH:
            raise SystemExit(f"config.yml: {where}.stretch has to be one of "
                             f"{', '.join(SPLIT_STRETCH)}")
        at, reason = number(rule_raw.get("at"), f"{where}.at", **BOUNDS["split_at"])
        if reason:
            raise SystemExit(f"config.yml: {reason}")
        if rule == "two_cuts" and at is None:
            # two_cuts looks for the first story's end near `at`, and the middle is no
            # stand-in: Arthur's is 38 s before it, and its stretch is 104 s long
            raise SystemExit(f"config.yml: {where}.at is needed for two_cuts: the time from "
                             "the file's start where the first story ends")
        entry = SplitRule(
            rule=rule,
            at=at,
            gap_min=_counted(rule_raw.get("gap_min"), f"{where}.gap_min", SplitRule.gap_min,
                             "split_gap"),
            gap_max=_counted(rule_raw.get("gap_max"), f"{where}.gap_max", SplitRule.gap_max,
                             "split_gap"),
            min_black=_counted(rule_raw.get("min_black"), f"{where}.min_black",
                               SplitRule.min_black, "min_black"),
            needs_silence=_yes_no(rule_raw.get("needs_silence"), f"{where}.needs_silence",
                                  SplitRule.needs_silence),
            stretch=stretch,
            leave_out=_file_ids(rule_raw.get("leave_out"), f"{where}.leave_out"),
        )
        if entry.gap_max <= entry.gap_min:
            # nothing could ever be found between them, and every file of the series would be
            # left out with a reason that blames the files
            raise SystemExit(f"config.yml: {where}.gap_max has to be more than gap_min")
        series[tvdb] = entry
    return SplitSpec(
        enabled=_on(split_raw.get("enabled")),
        lead_seconds=_counted(split_raw.get("lead_seconds"), "split.lead_seconds",
                              SplitSpec.lead_seconds, "lead_seconds"),
        hold_original=_yes_no(split_raw.get("hold_original"), "split.hold_original",
                              SplitSpec.hold_original),
        smart_cut=_yes_no(split_raw.get("smart_cut"), "split.smart_cut", SplitSpec.smart_cut),
        series=series,
    )


# how Settings offers a way of checking an episode (verify/daemon.py) on Check Series: not at all,
# on its list unticked, or ticked
METHOD_MODES = ("off", "available", "default")
# each way's key in config.yml's `verify:` block, in the order Check Series lists them, and what an
# absent key means. title_cards and same_video were switches before: true is "default"
METHOD_KEYS = {"still": "still", "card": "title_cards", "subtitles": "subtitles",
               "audio": "audio", "same": "same_video"}
METHOD_DEFAULTS = {"still": "default", "card": "off", "subtitles": "default", "audio": "default",
                   "same": "off"}


def _mode(value, default: str) -> str:
    """A method's mode: one of METHOD_MODES, or a yaml true (default) or false (off) as the switch
    it was. Anything else is off, as _on reads a switch: a typo in a way that decodes every file
    or sends its audio away has to leave it off, and Settings then shows it off."""
    if value is None:
        return default
    if value is True:
        return "default"
    if isinstance(value, str) and value in METHOD_MODES:
        return value
    return "off"


@dataclass
class VerifySpec:
    """Episode verification: a series' files checked, when the Episode verification page asks,
    against what TVDB says each episode is. See docs/verification.md. Off: switched on, the
    reefarr-episodemgr container answers the page, fetches TVDB's stills, and with stt_url set sends
    episodes' audio to the speech-to-text service. A check never changes the library or Sonarr; a
    reimport the operator asks for does, through Sonarr."""

    enabled: bool = False
    # the speech-to-text service (stt/ in this repo), as http://host:port. None
    # is none: the dialogue then comes from subtitle files alone
    stt_url: str | None = None
    # the season's files compared with each other for one video filed under two numbers
    # (verify/same.py). Off: switched on, it decodes a file whose stills don't need it (a season
    # with no stills, a file checked before it was on) and keeps each file's print
    same_video: bool = False
    # the episode's title read off its title cards, against TVDB's titles (verify/cards.py). Off:
    # switched on, a check reads some frames of each file (a few files right through, to learn
    # where a season's cards are, then the rest at those places only) with Tesseract
    title_cards: bool = False
    # seconds between two calls to one OpenRouter model reading title cards (verify/vision.py).
    # 0 asks as fast as it answers; a free model is never asked sooner than its per-minute
    # limit allows, whatever this says
    openrouter_gap: float = 0.0
    # {method: mode} for each of METHOD_KEYS: what Check Series offers, and ticks
    methods: dict = field(default_factory=lambda: dict(METHOD_DEFAULTS))


def stt_address(value) -> tuple[str, str]:
    """verify.stt_url as an address, or a refusal: (url, reason), as web_url gives. Public, so
    the Settings form saves only what the loader takes."""
    return _address(value, "verify.stt_url")


def _verify_block(raw) -> VerifySpec:
    """config.yml's `verify:` as a VerifySpec, or a SystemExit naming what's wrong. stt_url is
    held to web_url's rules: it is shown on the Settings page, so it may not carry a login."""
    verify_raw = _block(raw, "verify:", "enabled:, stt_url:, same_video:, title_cards:, "
                        "openrouter_gap:, still:, subtitles:, audio:")
    _unread(verify_raw, BLOCK_KEYS["verify"], "verify:")
    url, reason = stt_address(verify_raw.get("stt_url"))
    if reason:
        raise SystemExit(f"config.yml: {reason}")
    methods = {m: _mode(verify_raw.get(key), METHOD_DEFAULTS[m])
               for m, key in METHOD_KEYS.items()}
    return VerifySpec(enabled=_on(verify_raw.get("enabled")), stt_url=url or None,
                      same_video=methods["same"] != "off",
                      title_cards=methods["card"] != "off", methods=methods,
                      openrouter_gap=_counted(verify_raw.get("openrouter_gap"),
                                              "verify.openrouter_gap", VerifySpec.openrouter_gap,
                                              "openrouter_gap"))


def _manual_grab_block(raw) -> ManualGrabSpec:
    """config.yml's `manual_grab:` as a ManualGrabSpec, or a SystemExit naming what's wrong.

    tenplay_login is true, false or absent (off), and anything else is refused by name
    rather than read as off the way _on reads a typo. Read as off, `tenplay_login: "true"`
    would leave the operator thinking it was on, and the page would then say 10 refused
    the paste for want of a login, which points at the Settings page and not at this
    file. Refused, the loop says which key it is at its first load, and mid-run keeps the
    config it had."""
    grab_raw = _block(raw, "manual_grab:", "tenplay_login:")
    _unread(grab_raw, BLOCK_KEYS["manual_grab"], "manual_grab:")
    return ManualGrabSpec(tenplay_login=_yes_no(grab_raw.get("tenplay_login"),
                                                "manual_grab.tenplay_login", False))


@dataclass
class Config:
    sonarr_url: str
    sonarr_api_key: str

    # the same directory seen from two places: our mount, and sonarr's mount.
    # they differ because the arr stack mounts /media/downloads twice under different names.
    staging_dir: Path
    sonarr_staging_dir: str

    series: list[SeriesSpec]

    # The address the operator's own browser opens Sonarr at, and why it was
    # refused if it was. Optional, unset by default, and the only Sonarr
    # address anything renders — see web_url. It would read better beside
    # sonarr_url above, but a dataclass field with a default can't come before
    # one without, so it leads the defaulted block instead.
    sonarr_web_url: str = ""
    sonarr_web_url_refused: str = ""

    dry_run: bool = False
    # the run's total, across every provider. A provider can be given a tighter
    # one of its own — see ProviderSpec.max_per_run. With the download queue on
    # it counts what one scan adds to the queue rather than what it downloads.
    max_per_run: int = 5
    catalogue_limit: int = 40  # how deep into a source listing to bother looking
    fuzzy_threshold: float = 0.82
    # two or more different videos dated an episode's day in one listing: off takes
    # the first, as the date pass always has; on takes none. A tie that looks like one
    # video listed twice takes the first either way. See matcher.date_match. Off,
    # because it changes what matches: a recommendation measured and then switched on
    refuse_date_ties: bool = False
    # titles Sonarr's episodes carry that name nothing, on top of the ones matcher
    # always knows ("Episode 3", TBA, TBD, Untitled): TVDB's "Unknown" is the one
    # seen. A placeholder can't veto a date match, and is never a title to match on.
    # Empty: it changes what matches. See naming.use_placeholders.
    placeholder_titles: list = field(default_factory=list)
    # a video held to the clip floor its own source's listing justified, not the
    # highest any of the series' sources justified. Off: it changes what matches.
    # See runner._duration_floor.
    floor_per_source: bool = False
    # the fuzzy pass refuses a title whose words differ from the episode's in a word
    # that isn't one word spelt two ways ("Pups Save the Bears" / "Pups Save The
    # Pier"). Off: it changes what matches. See matcher.words_differ.
    fuzzy_words_veto: bool = False
    # how many times the running time Sonarr lists a video may run before it is refused
    # as a compilation; None is no limit. Off: it changes what is grabbed. 3 is the one
    # to set: docs/matching.md "Clips vs episodes" says why. See runner._too_long.
    max_runtime_ratio: float | None = None

    # how far a YouTube upload date may sit from Sonarr's air date when the match
    # was made on an exact title. TVDB dates a web series by whatever convention
    # its volunteers picked — Tom Scott's entries run exactly 7 days ahead of the
    # uploads — and an exact title is far better evidence than either date.
    title_match_drift_days: int = 14
    ytdl_format: str = "bv*+ba/b"
    ytdl_merge_format: str = "mkv"
    ytdl_extra_opts: dict = field(default_factory=dict)

    # probe results are near-permanent metadata (codecs and air dates don't change),
    # so this survives container restarts instead of re-learning "private video"
    # every hour forever. /config is the same mounted volume config.yml lives on.
    probe_cache: Path = Path("/config/.probe-cache.json")
    probe_retry_days: int = 7  # a failed probe might un-fail later (unlisted video); recheck, just not hourly
    max_probes_per_run: int = 25  # caps pass 2's sweep so one hopeless episode can't cost dozens of extractions
    # whether the web UI's check before a save also probes one or two listed
    # videos to see that they play (playability.py). Off: it adds seconds to a
    # save and requests to somebody else's servers. Read per request, like the
    # rest of this file, so turning it on needs no restart.
    validate_playability: bool = False

    # a source's *listing* (not a probe) survives here across runs once a source
    # opts in with catalogue_ttl_hours — 0 means always re-list, i.e. today's
    # behaviour. lets a deep backfill listing cost one walk a day instead of one an hour.
    catalogue_cache: Path = Path("/config/.catalogue-cache.json")
    catalogue_ttl_hours: float = 0

    # last-run outcome per series, keyed by tvdb_id — what the web UI's tracked-
    # series list reads to show status/errors without re-running anything.
    status_cache: Path = Path("/config/.status.json")

    # how many episodes of each series are below their quality cutoff, written
    # by the fetch loop because asking Sonarr costs half a minute. The web UI
    # only reads it. See cutoffcache.py.
    cutoff_cache: Path = Path("/config/.cutoff.json")

    # a live snapshot of what's downloading right now. the web UI is a separate
    # container, so this file is the only way it can know. see progress.py.
    # it's the Run's own: the download queue's downloads report beside
    # downloads_file instead.
    progress_file: Path = Path("/config/.progress.json")

    # when the fetch loop last ran and when it goes next, so the web UI can say
    # so without guessing at the --interval it was started with. see schedule.py.
    schedule_file: Path = Path("/config/.schedule.json")

    # the other direction: "run this series now", left by the web UI for the
    # fetch loop to find between cycles. see runrequest.py.
    request_file: Path = Path("/config/.requests.json")

    # the same direction and for the same reason — the web container has no
    # staging mount — but carrying a whole grab rather than a series id: one
    # pasted URL, pointed at one episode by hand, plus the few outcomes worth
    # showing afterwards. see manualgrab.py.
    manual_file: Path = Path("/config/.manual.json")

    # the download queue: what's waiting, what's downloading, when each
    # provider last started one, the videos being skipped (killed twice, or
    # cancelled by hand from the page), and the last thirty results. Written
    # by the fetch loop alone; the web UI only reads it. See
    # downloads.py. Two more sit beside it, named from it rather than set on
    # their own: .downloads.d/, where each running download's process writes
    # its report, and .downloads-asks.json, the web UI's cancels and "Try it
    # again"s for the loop to pick up. Move this and they move with it.
    downloads_file: Path = Path("/config/.downloads.json")

    # the quality fallback's own file: what it is doing, its last run, its grabs, and a short
    # log, for the Quality fallback page. Written by the fallback process alone. Beside it is
    # .fallback-asks.json, the page's "Run now", named from it. See fallback.py.
    fallback_file: Path = Path("/config/.fallback.json")

    # the episode splitter's own file: its heartbeat, each series' state and proposal, the file
    # in flight and the stopped ones, for the Episode splitter page. Written by the splitter
    # process alone. Named from it: .split-history.json (every file it has finished),
    # .split-asks.json (the page's approvals and the like), .split-measure.json (the raw
    # measurement) and .split.d/ (the pictures). See reefarr/split/.
    split_file: Path = Path("/config/.split.json")

    # episode verification's own file: its heartbeat, the check it is on and the ones asked
    # for, each series' last result in counts, and a short log, for the Episode verification
    # page. Written by the verify process alone. Named from it: .verify-asks.json (the page's
    # "check this"), .verify-cache.json (what a file scored, kept by its size) and .verify.d/
    # (each series' results, the pictures and the transcripts). See reefarr/verify/.
    verify_file: Path = Path("/config/.verify.json")

    # logins for sources that need one, kept out of this yaml on purpose —
    # same reasoning as the Sonarr API key above. See credentials.py.
    credentials_file: Path = Path("/config/.credentials.json")
    # names this box's DNS won't answer, looked up over DNS-over-HTTPS instead,
    # lowercased. Empty is off. See dnsfallback.py.
    dns_fallback: list = field(default_factory=list)
    # one POST when a file gets stuck in staging, and one when it leaves. Off
    # unless both halves are set — see NotifySpec.
    notify: NotifySpec = field(default_factory=NotifySpec)
    # Not config: the fetch loop's memory of the stuck messages it has sent and
    # .notified.json couldn't keep, for the life of the process. It is on the
    # Config only because the Config is what every Runner, and the download
    # queue's Notifier, is handed, and a Config is read afresh every cycle:
    # cmd_run puts a dict here and _reload carries it to each new one. None
    # anywhere else, which remembers nothing. See notify.Notified.
    notify_unsaved: dict | None = field(default=None, init=False, repr=False, compare=False)

    # per-source-type settings, keyed by type name. Absent means defaults.
    providers: dict = field(default_factory=dict)

    # the weekly catalogue scan. See manage.py.
    manage: ManageSpec = field(default_factory=ManageSpec)

    # the download queue, off unless config.yml turns it on. See QueueSpec.
    queue: QueueSpec = field(default_factory=QueueSpec)

    # the quality fallback, off unless config.yml turns it on. See FallbackSpec.
    fallback: FallbackSpec = field(default_factory=FallbackSpec)
    # torrents left behind in one qBittorrent category, off unless config.yml turns it on
    leftovers: LeftoverSpec = field(default_factory=LeftoverSpec)

    # the episode splitter, off unless config.yml turns it on. See SplitSpec.
    split: SplitSpec = field(default_factory=SplitSpec)

    # episode verification, off unless config.yml turns it on. See VerifySpec.
    verify: VerifySpec = field(default_factory=VerifySpec)

    # the Manual grab page's 10 login, off unless config.yml turns it on. See ManualGrabSpec.
    manual_grab: ManualGrabSpec = field(default_factory=ManualGrabSpec)

    def provider(self, spec_type: str) -> ProviderSpec:
        """This provider's settings, or the defaults. Never None, so callers
        don't each have to decide what a missing block means."""
        return self.providers.get(spec_type) or ProviderSpec()

    @classmethod
    def load(cls, path: str | Path) -> "Config":
        # a FIFO named config.yml is refused, not waited on for good: the first
        # load of the loop, the web UI and every CLI command comes through here
        text = statefile.read_text(path)
        try:
            raw = yaml.safe_load(text)
        except RecursionError:
            # "[[[[..." thousands deep: PyYAML recurses once a level. Not one
            # of its own errors, and nothing on it says where
            raise NotYaml("config.yml is nested too deep to read as YAML") from None
        except Exception as exc:
            # PyYAML's message quotes the line it stopped on, and a half-edited
            # line is as likely as any to be the api key's. This goes into the
            # loop's log every cycle it can't re-read the file, the web UI's on
            # every request, and a traceback at start-up — so it says where,
            # never what. `from None`, or the traceback quotes the original.
            if getattr(exc, "problem_mark", None) is not None:
                raise NotYaml(f"config.yml isn't valid YAML: {_where(exc)}") from None
            # ...and one with no mark is still config.yml not parsing. As it
            # was, it went past every page's refusal to a bare 500
            if isinstance(exc, yaml.YAMLError):
                raise NotYaml(f"config.yml isn't valid YAML: {_unmarked(exc, text)}") from None
            raise
        if raw is None:
            # Nothing in it: zero bytes, blank lines, or only comments, which
            # PyYAML reads the same way. It is not loaded as an empty document
            # (`or {}`), because an empty document is every default at once: no
            # series, no staging, no notify, platforms [iview], and a stack that
            # comes up looking healthy and does nothing. It is also what a
            # config.yml cut short by a full disk or a killed editor looks like,
            # and the fetch loop re-reads the file every cycle, so that lands
            # here at the worst moment. Refused like every other shape this
            # can't use. There is no first run that needs it to load: the
            # quickstart copies config.example.yml over it, an absent file is
            # its own error (FileNotFoundError), and the web UI's
            # writers start from a file that already has something in it
            # (configwriter._load_for_writing).
            raise SystemExit("config.yml is empty (or has nothing in it but comments), so every "
                             "setting would fall back to its default: no series, no staging "
                             "directory. A file cut short by a failed write reads the same. Copy "
                             "config.example.yml over it and edit, or restore the last good copy")
        if not isinstance(raw, dict):
            # the whole file one scalar or one list, which _block can't name a
            # key for. Falsy ones too: `false`, `0`, `[]` and "" went through
            # the `or {}` above as an empty document
            raise SystemExit("config.yml has to be a block of settings (sonarr:, staging_dir:, "
                             "series:, ...) as in config.example.yml")

        # Said before anything else in the file is read, which is deliberately
        # against this module's habit of keeping each refusal beside the block
        # it is about. This one is not about a setting's value, it is about
        # which version of config.yml this is, and every message below it
        # assumes a current one — including the api key check on the next line.
        # Last, an operator with a stale recon: block and one other typo fixes
        # the typo, restarts, and only then hears about the rename: two round
        # trips on a live box, mid-deploy.
        #
        # No fallback, on purpose. ManageSpec's defaults are enabled, with
        # platforms: [iview] and every ceiling at its default, so reading a
        # config that still says recon: as one with no manage: block would not
        # turn the scan off — it would start it on settings nobody wrote,
        # dropping whatever platforms and budgets were under the old key
        # without a word. This costs one edit; that costs a catalogue walk
        # against the wrong platforms.
        #
        # Both keys present is not refused: manage: wins and recon: is inert.
        # The migration can't produce that state anyway — the script that does
        # the rename refuses a document that already has a manage: — so the
        # only way to reach it is a hand edit, where a leftover block is a
        # tidying job rather than a thing that breaks.
        if "recon" in raw and "manage" not in raw:
            raise SystemExit(
                "config.yml: recon: is now manage:. Rename the block — everything under it "
                "is unchanged — and if it pins state_file:, that file is .manage.json now "
                "(/config/.recon.json -> /config/.manage.json; move the file to match). "
                "There is no fallback on purpose: ignoring recon: would start the scan on "
                "the defaults and quietly drop your platforms and budgets."
            )

        if not raw.keys() & TOP_LEVEL_KEYS:
            # A mapping, and nothing in it Config.load reads: `{}`, or a file
            # whose every key is misspelled (`seriess:`, `sonar:`) or belongs to
            # some other tool. Every one is ignored without a word, so it loads
            # as the same empty document as above, and for the same reason it
            # is refused. After the recon: check, so that a file holding only
            # the old block is told to rename it, which says more. Any one
            # recognised key is enough: `sonarr:` alone is a real config (the
            # rest are defaults, and the web UI adds the series), and so is
            # `series: []`, which is a key with nothing in it, not a missing one.
            raise SystemExit("config.yml has none of the settings it reads (sonarr:, staging_dir:, "
                             "series:, ...), so every one would fall back to its default: no "
                             "series, no staging directory. Check the keys are spelled as in "
                             "config.example.yml")

        sonarr = _block(raw.get("sonarr"), "sonarr:", "url:")
        _unread(sonarr, BLOCK_KEYS["sonarr"], "sonarr:")
        # The key belongs in the environment (SONARR_API_KEY, from the .env beside the
        # compose file), not in the file people paste into issues and copy between boxes.
        # One written here anyway is still read where the environment has none (a CLI run
        # with no .env), so moving it never stops anything, and said, so it gets moved.
        env_key = os.environ.get("SONARR_API_KEY")
        api_key = env_key or sonarr.get("api_key") or ""
        if sonarr.get("api_key") is not None:
            _warn_once("config.yml: sonarr.api_key is in the file, and the key belongs in "
                       "SONARR_API_KEY, in the .env beside docker-compose.yml. "
                       + ("SONARR_API_KEY is set, so the one in the file isn't used: delete "
                          "the line." if env_key else
                          "SONARR_API_KEY isn't set, so the one in the file is being used: "
                          "move it there and delete the line."))
        if not api_key:
            raise SystemExit("no sonarr api key: set SONARR_API_KEY")

        # Warned about rather than exited over. config.py's exits are for
        # values that corrupt what happens next — `seasons: 2026` made the
        # fetch loop fetch nothing at all — and a browser-facing display
        # address that won't do costs exactly one link. Taking the fetch loop
        # and every page down over it is out of proportion; the same call
        # manage.auto_add gets below. The pages say it too, because the reader
        # who can fix it is the one looking at the link that isn't there — and
        # because Settings, where they fix it, is one of them.
        sonarr_web_url, sonarr_web_url_refused = web_url(sonarr.get("web_url"))
        if sonarr_web_url_refused:
            log.warning("config.yml: %s. No Sonarr links are shown.", sonarr_web_url_refused)

        # same deal as the api key: the webhook address is a secret, so it's read
        # from the environment and never from here — a `url:` in the yaml is not
        # looked at. A switch that must never turn itself on — see _on.
        notify_raw = raw.get("notify")
        if isinstance(notify_raw, dict):
            # a url: here among them, which is said as changing nothing: it doesn't
            _unread(notify_raw, BLOCK_KEYS["notify"], "notify:")
        notify = NotifySpec(
            enabled=isinstance(notify_raw, dict) and _on(notify_raw.get("enabled")),
            url=(os.environ.get("NOTIFY_WEBHOOK_URL") or "").strip(),
        )

        series = []
        for n, entry in enumerate(_entries(raw.get("series"), "series:", "tvdb_id:"), 1):
            # An entry isn't a block of settings with defaults: there's no
            # default series. So nothing in one (a bare "-", which PyYAML reads
            # as None) is refused where it is, rather than read as {} and
            # refused later for having no sources, under a name it hasn't got.
            _filled(entry, f"series: entry {n}", "tvdb_id: and sources:")
            entry = _block(entry, f"series: entry {n}", "tvdb_id:, sources:, ...")
            # by its tvdb_id, which is how anybody finds it in the file, and by
            # where it is when it hasn't got one: "series None" named nothing
            where = (f"series {entry['tvdb_id']}" if entry.get("tvdb_id") is not None
                     else f"series: entry {n}")
            _unread(entry, BLOCK_KEYS["series"], where)
            sources = []
            for i, s in enumerate(_entries(entry.get("sources"), f"{where}: sources:", "type:"), 1):
                _filled(s, f"{where}, source {i}", "type:")
                s = _block(s, f"{where}, source {i}", "type:, and what that type takes")
                _unread(s, BLOCK_KEYS["source"], f"{where}, source {i}")
                # settings and no type: got as far as s["type"], a KeyError the
                # CLI printed as a traceback and every page as "an entry with no
                # type:", naming none of them. An empty one got further, to a
                # SystemExit from sources.build in the middle of a run
                _needs(s, "type", f"{where}, source {i}", "iview, youtube, ...")
                _season(s.get("season"), f"{where}, source {i}")
                for option, value in s.items():
                    _option(value, option, f"{where}, source {i} ({_called(s)})")
                sources.append(SourceSpec(type=s["type"],
                                          options={k: v for k, v in s.items() if k != "type"}))
            # validate the per-source yt-dlp block here rather than at the point
            # of use. A typo in it otherwise surfaces as one source quietly
            # listing nothing, hours later, on one series — which is the failure
            # mode this whole file exists to avoid.
            for source in sources:
                try:
                    ytdlopts.clean(source.options.get(ytdlopts.SOURCE_KEY))
                except ytdlopts.BadOption as exc:
                    raise SystemExit(f"{where}, source {source.label}: {exc}")
            if not sources:
                raise SystemExit(f"{where} has no sources")
            # after the sources, so an entry with neither is told the one that
            # says more about what it was meant to be
            _needs(entry, "tvdb_id", where, "the series' TVDB id")
            series.append(
                SeriesSpec(
                    # by its place in the list, as `where` is when there's no id: the id
                    # is what's wrong, so it can't name the entry. 0 is let through, as
                    # config.example.yml's placeholder: Sonarr has no series 0, so the loop
                    # skips that entry as not in Sonarr
                    tvdb_id=_counting(entry["tvdb_id"], 0,
                                      f"config.yml: series: entry {n}: tvdb_id: has to be the "
                                      f"series' TVDB id, a whole number"),
                    sources=sources,
                    note=entry.get("note", ""),
                    seasons=_seasons(entry.get("seasons"), where),
                    seasons_from=_counting(entry.get("seasons_from"), 0,
                                           f"config.yml: {where}: seasons_from: has to be a "
                                           f"season number, e.g. 2019"),
                    min_duration=_counting(entry.get("min_duration"), 0,
                                           f"config.yml: {where}: min_duration: has to be a "
                                           f"whole number of seconds, e.g. 600"),
                    # absent means off, for every entry already in the file as
                    # well as every new one — see SeriesSpec.check_air_date
                    check_air_date=bool(entry.get("check_air_date", False)),
                    # and the same for this — see SeriesSpec.ignore_air_date
                    ignore_air_date=bool(entry.get("ignore_air_date", False)),
                    fuzzy_threshold=_series_threshold(entry.get("fuzzy_threshold"), where),
                    # these two: a yaml true or false, and anything else refused by name.
                    # Not _on, which reads a typo as off, and off is the wrong video let
                    # back in with nothing said, over a top-level true too
                    fuzzy_words_veto=_yes_no(entry.get("fuzzy_words_veto"),
                                             f"{where}: fuzzy_words_veto", None),
                    placeholder_numbering_veto=_yes_no(entry.get("placeholder_numbering_veto"),
                                                       f"{where}: placeholder_numbering_veto", False),
                )
            )

        providers = {}
        for name, block in _block(raw.get("providers"), "providers:",
                                  "curiositystream:, youtube:, ...").items():
            block = _block(block, f"providers.{name}:",
                           "max_per_run:, gap_minutes:, max_concurrent:, yt_dlp:")
            _unread(block, BLOCK_KEYS["providers"], f"providers.{name}:")
            limit = block.get("max_per_run")
            try:
                provider_ytdl = ytdlopts.clean(block.get(ytdlopts.SOURCE_KEY))
            except ytdlopts.BadOption as exc:
                raise SystemExit(f"providers.{name}: {exc}")
            providers[name] = ProviderSpec(
                max_per_run=_counted(limit, f"providers.{name}.max_per_run", None, "max_per_run"),
                ytdl=provider_ytdl,
                # absent stays None rather than taking the built-in value here,
                # so the built-ins live in one place (downloads.py) and a block
                # without these keys still equals ProviderSpec()
                gap_minutes=_counted(block.get("gap_minutes"),
                                     f"providers.{name}.gap_minutes", None, "gap_minutes"),
                max_concurrent=_counted(block.get("max_concurrent"),
                                        f"providers.{name}.max_concurrent", None,
                                        "max_concurrent"),
            )

        manage_raw = raw.get("manage")
        if manage_raw is None:
            manage_raw = {}  # `manage:` with nothing under it, or no manage: at all
        elif not isinstance(manage_raw, dict):
            # `manage: true` reads like "turn it on", a list like the platforms,
            # and `manage: false` (or `no`, or `off`, which YAML reads as false)
            # like "turn it off". The first two used to surface as a TypeError
            # or an AttributeError from the lines below, and the falsy ones as
            # an empty block, which is the scan on with every default. Refused
            # by name, like any other value this can't use, rather than read as
            # a switch. notify: reads any scalar as off, which is safe because
            # off is its default; this block's is on, so reading a scalar here
            # is a guess, and a guess wrong about `false` is a weekly catalogue
            # walk nobody wanted
            said = ("config.yml: manage: has to be a block of settings, each indented under it "
                    "(enabled:, platforms:, ...) as in config.example.yml")
            if not manage_raw:
                said += ". To turn the scan off, write enabled: false under manage:"
            raise SystemExit(said)
        _unread(manage_raw, BLOCK_KEYS["manage"], "manage:")
        if "auto_add" in manage_raw:
            # Deliberately not honoured as auto_source. They are different
            # actions — one adds series to Sonarr, the other only says where to
            # fetch what Sonarr has — and inferring consent for the second from
            # a setting written for the first is how the first one got switched
            # on in the first place.
            log.warning(
                "config.yml: manage.auto_add no longer exists and is being ignored. "
                "Nothing is added to Sonarr automatically any more; manage.auto_source "
                "writes sources: entries for series Sonarr already has. Remove the line."
            )
        platforms = manage_raw.get("platforms")
        if platforms is not None and (
                not isinstance(platforms, list)
                or not all(isinstance(p, str) and p.strip() for p in platforms)):
            # list() of a string is its characters, so `platforms: iview` was
            # five platforms with no catalogue between them: the scan walked
            # nothing, logged five "no catalogue for 'i'" warnings and wrote an
            # empty report that /manage renders as nothing to do. A list is
            # not enough on its own: a bare `-` is None, `- 2` is a number and
            # `- iview: true` is a mapping, and manage.scan looks each one up
            # in a dict of catalogues — a warning and a scan of nothing for the
            # first two, a TypeError in the middle of the weekly scan for the
            # mapping, which can't be a dict key. An empty list is left alone
            # on purpose: it reads as the default below, and enabled: false is
            # how the scan is turned off
            raise SystemExit("config.yml: manage.platforms: has to be a list of platform names, "
                             "e.g. [iview, curiositystream], as in config.example.yml")
        manage = ManageSpec(
            enabled=bool(manage_raw.get("enabled", True)),
            interval_days=_counted(manage_raw.get("interval_days"), "manage.interval_days",
                                   ManageSpec.interval_days, "interval_days"),
            # Stripped, because the check above strips to decide a name isn't
            # blank and then the value went through untouched: `[' iview']`
            # (quotes, or an odd paste) is a platform the catalogues have never
            # heard of, and the scan logged "no catalogue for ' iview'" and
            # walked nothing. Reading it as the name it plainly is beats
            # refusing it; there is no reading of the padding that means
            # something else
            platforms=[p.strip() for p in platforms] if platforms else ["iview"],
            auto_source=_on(manage_raw.get("auto_source")),
            read_seasons=_on(manage_raw.get("read_seasons")),
            quality_profile=manage_raw.get("quality_profile") or "",
            root_folder=manage_raw.get("root_folder") or "",
            monitor=manage_raw.get("monitor") or "none",
            resolve_budget=_counted(manage_raw.get("resolve_budget"), "manage.resolve_budget",
                                    ManageSpec.resolve_budget, "resolve_budget"),
            resolve_seconds=_counted(manage_raw.get("resolve_seconds"), "manage.resolve_seconds",
                                     ManageSpec.resolve_seconds, "resolve_seconds"),
            state_file=Path(manage_raw.get("state_file") or "/config/.manage.json"),
        )

        # Through _block, which manage: above deliberately isn't: a scalar here
        # is refused by name, but `queue: false` and an empty block are read as
        # the defaults. That is no guess, because the default is off — manage:
        # refuses its falsy scalars only because its default is on. `queue:
        # true` reads like "turn it on" and is refused rather than obeyed: a
        # switch that starts downloads on its own is turned on by enabled: true
        # and nothing else (see _on).
        queue_raw = _block(raw.get("queue"), "queue:", "enabled:, limit:, max_hours:")
        _unread(queue_raw, BLOCK_KEYS["queue"], "queue:")
        queue = QueueSpec(
            enabled=_on(queue_raw.get("enabled")),
            limit=_counted(queue_raw.get("limit"), "queue.limit", QueueSpec.limit, "limit"),
            max_hours=_counted(queue_raw.get("max_hours"), "queue.max_hours",
                               QueueSpec.max_hours, "max_hours"),
        )

        fallback_raw = _block(raw.get("fallback"), "fallback:",
                              "enabled:, grace_days:, window_days:, run_at:, max_grabs:, "
                              "skip_profiles:, clear_metadata_stalls:, metadata_minutes:, "
                              "clear_stalled_downloads:, stalled_hours:")
        _unread(fallback_raw, BLOCK_KEYS["fallback"], "fallback:")
        run_at, refused = time_of_day(fallback_raw.get("run_at"), "fallback.run_at")
        if refused:
            raise SystemExit(f"config.yml: {refused}")
        fallback = FallbackSpec(
            enabled=_on(fallback_raw.get("enabled")),
            grace_days=_counted(fallback_raw.get("grace_days"), "fallback.grace_days",
                                FallbackSpec.grace_days, "grace_days"),
            window_days=_counted(fallback_raw.get("window_days"), "fallback.window_days",
                                 FallbackSpec.window_days, "window_days"),
            run_at=run_at or FallbackSpec.run_at,
            max_grabs=_counted(fallback_raw.get("max_grabs"), "fallback.max_grabs",
                               FallbackSpec.max_grabs, "max_grabs"),
            skip_profiles=(FallbackSpec().skip_profiles if fallback_raw.get("skip_profiles") is None
                           else _profile_names(fallback_raw.get("skip_profiles"),
                                               "fallback.skip_profiles")),
            clear_metadata_stalls=_on(fallback_raw.get("clear_metadata_stalls")),
            metadata_minutes=_counted(fallback_raw.get("metadata_minutes"),
                                      "fallback.metadata_minutes", FallbackSpec.metadata_minutes,
                                      "metadata_minutes"),
            clear_stalled_downloads=_on(fallback_raw.get("clear_stalled_downloads")),
            stalled_hours=_counted(fallback_raw.get("stalled_hours"), "fallback.stalled_hours",
                                   FallbackSpec.stalled_hours, "stalled_hours"),
        )
        if fallback.window_days <= fallback.grace_days:
            # nothing would ever be in the window, and the fallback would run every night and
            # do nothing without a word
            raise SystemExit("config.yml: fallback.window_days has to be more than "
                             "fallback.grace_days")

        leftover_spec = _leftover_block(raw.get("leftover_torrents"))

        split = _split_block(raw.get("split"))
        verify = _verify_block(raw.get("verify"))
        manual_grab = _manual_grab_block(raw.get("manual_grab"))

        ytdl = _block(raw.get("yt_dlp"), "yt_dlp:", "format:, extra_opts:, ...")
        _unread(ytdl, BLOCK_KEYS["yt_dlp"], "yt_dlp:")
        dns_fallback = _hostnames(raw.get("dns_fallback"))
        return cls(
            sonarr_url=(sonarr.get("url") or "http://sonarr:8989").rstrip("/"),
            sonarr_api_key=api_key,
            sonarr_web_url=sonarr_web_url,
            sonarr_web_url_refused=sonarr_web_url_refused,
            staging_dir=Path(raw.get("staging_dir") or "/staging"),
            sonarr_staging_dir=(raw.get("sonarr_staging_dir") or "/downloads/reefarr").rstrip("/"),
            series=series,
            dry_run=bool(raw.get("dry_run", False)),
            max_per_run=_counted(raw.get("max_per_run"), "max_per_run", cls.max_per_run,
                                 "max_per_run"),
            catalogue_limit=_counted(raw.get("catalogue_limit"), "catalogue_limit",
                                     cls.catalogue_limit, "catalogue_limit"),
            fuzzy_threshold=_counted(raw.get("fuzzy_threshold"), "fuzzy_threshold",
                                     cls.fuzzy_threshold, "fuzzy_threshold"),
            refuse_date_ties=_on(raw.get("refuse_date_ties")),
            placeholder_titles=_titles(raw.get("placeholder_titles"), "placeholder_titles"),
            floor_per_source=_on(raw.get("floor_per_source")),
            fuzzy_words_veto=_on(raw.get("fuzzy_words_veto")),
            max_runtime_ratio=_counted(raw.get("max_runtime_ratio"), "max_runtime_ratio",
                                       cls.max_runtime_ratio, "max_runtime_ratio"),
            title_match_drift_days=_counted(raw.get("title_match_drift_days"),
                                            "title_match_drift_days", cls.title_match_drift_days,
                                            "title_match_drift_days"),
            ytdl_format=ytdl.get("format", "bv*+ba/b"),
            ytdl_merge_format=ytdl.get("merge_output_format", "mkv"),
            ytdl_extra_opts=dict(_block(ytdl.get("extra_opts"), "yt_dlp.extra_opts:",
                                        "yt-dlp's own option names")),
            probe_cache=Path(raw.get("probe_cache") or "/config/.probe-cache.json"),
            probe_retry_days=_counted(raw.get("probe_retry_days"), "probe_retry_days",
                                      cls.probe_retry_days, "probe_retry_days"),
            max_probes_per_run=_counted(raw.get("max_probes_per_run"), "max_probes_per_run",
                                        cls.max_probes_per_run, "max_probes_per_run"),
            validate_playability=_on(raw.get("validate_playability")),
            catalogue_cache=Path(raw.get("catalogue_cache") or "/config/.catalogue-cache.json"),
            catalogue_ttl_hours=_counted(raw.get("catalogue_ttl_hours"), "catalogue_ttl_hours",
                                         cls.catalogue_ttl_hours, "catalogue_ttl_hours"),
            status_cache=Path(raw.get("status_cache") or "/config/.status.json"),
            cutoff_cache=Path(raw.get("cutoff_cache") or "/config/.cutoff.json"),
            progress_file=Path(raw.get("progress_file") or "/config/.progress.json"),
            schedule_file=Path(raw.get("schedule_file") or "/config/.schedule.json"),
            request_file=Path(raw.get("request_file") or "/config/.requests.json"),
            manual_file=Path(raw.get("manual_file") or "/config/.manual.json"),
            downloads_file=Path(raw.get("downloads_file") or "/config/.downloads.json"),
            credentials_file=Path(raw.get("credentials_file") or "/config/.credentials.json"),
            fallback_file=Path(raw.get("fallback_file") or "/config/.fallback.json"),
            split_file=Path(raw.get("split_file") or "/config/.split.json"),
            verify_file=Path(raw.get("verify_file") or "/config/.verify.json"),
            dns_fallback=dns_fallback,
            notify=notify,
            providers=providers,
            manage=manage,
            queue=queue,
            fallback=fallback,
            leftovers=leftover_spec,
            split=split,
            verify=verify,
            manual_grab=manual_grab,
        )
