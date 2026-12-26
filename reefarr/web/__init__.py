"""The tracked-series web UI.

`/` lists what's already in config.yml — one row per series, with its status
from the last `run` (statuscache.py) and how many episodes Sonarr currently
has outstanding for it. `/discover` is the secondary flow: Sonarr-monitored
series that have no config.yml entry yet (discover.py's missing_series()),
each with a form to add a `sources:` entry — the only two things a human
still has to do by hand: point at the right YouTube playlist/channel or
iview slug (this project deliberately never guesses, see README's "Things
it will not do"), and hit save.

Trust boundary: same as Sonarr's own UI. This is meant to live on the arr
docker network, bound to the LAN, with no auth in front of it — it writes
config.yml directly, same as Sonarr's UI writes its own database. Don't
bolt auth onto this; it's out of scope on purpose, see the reefarr-web
service in docker-compose.yml. What it does refuse is a form another web site
had a browser send here (sameorigin.py), which no person on the LAN pressed.

Config.yml is re-read on every request instead of once at startup, because
this process is the thing editing it — serving a cached list after a save
would just show the series it was asked to add.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import math
import mimetypes
import os
import re
import time
from collections import Counter
from typing import NamedTuple

from flask import Flask, abort, jsonify, redirect, render_template, request, send_file, url_for
from markupsafe import Markup

from .. import bazarr as bazarr_mod
from ..verify import vision as vision_mod
from .. import catalogues
from .. import credentials
from .. import cutoffcache
from .. import dnsfallback
from .. import downloads
from .. import fallback
from .. import history
from .. import plex
from .. import plexauth
from ..split import state as split_state
from ..verify import state as verify_state
from . import activitypage
from . import banners as banners_mod
from . import sameorigin
from . import splitpage
from . import verifypage
from .. import progress as progress_file
from .. import manage as manage_module
from .. import manualgrab
from .. import runrequest
from .. import schedule as schedule_file
from .. import statefile
from .. import validate
from .. import ytdlopts
from ..config import (BOUNDS, SOURCE_OPTIONS, Config, FallbackSpec, LeftoverSpec, ManageSpec,
                      NotifySpec, NotYaml, QueueSpec, SplitSpec, VerifySpec, web_url)
# verify.stt_url off the Settings form goes through the loader's own check of it
from ..config import METHOD_KEYS, METHOD_MODES
from ..config import stt_address as config_stt_address
from ..config import time_of_day as config_time_of_day
# The loader's own check for the download queue's numbers, under a name that
# says whose it is: the Settings form refuses exactly what config.yml's loader
# refuses, in its words, because it is the same function (see _typed_number).
from ..config import number as config_number
# a series' rule off the Episode splitter page goes through the loader's own reading of one
from ..config import _split_block as config_split_block
from ..configwriter import (
    MAX_SOURCES,
    NotWritable,
    add_series_entry,
    check_editable,
    check_settings,
    get_series_entry,
    update_provider,
    update_series_entry,
    update_settings,
    update_sonarr_web_url,
    update_split_series,
)
from ..discover import missing_series
# Moved to manualgrab, beside the file they guard, so the fetch loop can hold
# what it reads back to the same two rules without importing Flask. Imported
# under the names this module has always used, so nothing here changes.
from ..manualgrab import HANDLE as _HANDLE
from ..manualgrab import check_url as grab_url
from ..playability import PER_SAVE
from ..sonarr import Sonarr, has_ended
from ..sources import REGISTRY
from ..sources import login_wanted, manual_login_file
from ..statuscache import StatusStore
# The series form's check runs in a child process this one can kill, and that
# is what this module calls check_source: check_source's own call, with the
# save's deadline added. See validate.CHECK_BUDGET.
from ..validate import check_within as check_source

# MAX_SOURCES, imported above, is how many source rows this form renders, and
# it is configwriter's because the form is not the only thing that decides a
# series' source count. Nothing stops a hand-written config.yml having more,
# and the form can't grow them — so a series that already has more is refused
# outright rather than saved short, on the way in and on the way out both. See
# _unshowable_sources: raising that number moves a refusal, not just a row
# count.

# What one form can make a config.yml save cost. The save holds configwriter's lock
# from the load to the rename, and what waits behind it is every page that goes
# through configwriter: the series add and edit forms, Manage shows' Add and every
# save. A POST with no upper bound is a way for anybody who can reach the page to
# stall those: 400 KB of seasons held the lock for seven seconds. The pages that read
# through Config.load (the index, Settings, Manage shows, Discover, Grab) never touch
# the lock and don't wait for a save. What reaches them is the file it leaves: an
# entry that heavy makes every later read slow.
# A hundred seasons is more than nearly any series has (calendar years since 1950 are
# 76; "2019+" says the rest), and it adds next to nothing to a save. It caps growth and
# not the list: a stored one already longer (a hand-written 1907 to 2026) saves
# unchanged, it just can't get longer (_entry_from_form).
# The body as a whole is capped at MAX_FORM_BYTES (create_app): no page here posts more
# than a few KB, and a note or an address that fills the rest is what the seasons cap
# alone would leave. Both bound what ONE form adds to config.yml and not the file, which
# a run of forms can still make heavy: a save costs what the whole file weighs.
MAX_SEASONS = 100
MAX_FORM_BYTES = 128 * 1024

# One page of Manage shows' add-from-sources table. Nothing is held back any
# more — every row is on some page and the pager reaches it — so this is a page
# size rather than a cap. Each row carries a POST form with a button and three
# hidden inputs, and that DOM cost is what the old per-source render cap was
# really about: 100 rows is a quarter of what one region used to draw, so the
# page got lighter rather than heavier. On the live catalogue (574 resolvable
# rows) that is six pages, which First/Previous/Next/Last reaches without a
# numbered pager running to double figures.
ADDABLE_PAGE_SIZE = 100

# What config.yml says when it says nothing, for each setting the Settings page
# writes that isn't a provider's. They decide whether a save writes a line at
# all: a `false` added to a hand-annotated file by a form nobody changed would
# be a line saying what the absence of the line already said (see
# configwriter.update_settings). Read off the dataclasses, at import, rather
# than written out again — a second copy of a default is a copy that drifts, and
# at import because the tests replace the name `Config` in this module with a
# stand-in config of their own.
_SCAN_DEFAULTS = {"enabled": ManageSpec.enabled, "interval_days": ManageSpec.interval_days,
                  "auto_source": ManageSpec.auto_source,
                  "read_seasons": ManageSpec.read_seasons}
_PLAYABILITY_DEFAULT = {"validate_playability": Config.validate_playability}
_NOTIFY_DEFAULT = {"enabled": NotifySpec.enabled}
# ...and the download queue's block, the same way. With these, a queue form
# nobody changed writes nothing, and never writes `enabled: false` into a
# config.yml that didn't say it.
_QUEUE_DEFAULTS = {"enabled": QueueSpec.enabled, "limit": QueueSpec.limit,
                   "max_hours": QueueSpec.max_hours}
# ...and the quality fallback's, for the same reason
_FALLBACK_DEFAULTS = {"enabled": FallbackSpec.enabled, "grace_days": FallbackSpec.grace_days,
                      "window_days": FallbackSpec.window_days, "run_at": FallbackSpec.run_at,
                      "max_grabs": FallbackSpec.max_grabs}
# ...and the episode splitter's: hold_original is on by default, so an unticked box is the one
# value of the four a save that changed nothing could still write, and doesn't
_SPLIT_DEFAULTS = {"enabled": SplitSpec.enabled, "lead_seconds": SplitSpec.lead_seconds,
                   "hold_original": SplitSpec.hold_original, "smart_cut": SplitSpec.smart_cut}
# ...and episode verification's. An address left empty is no address, so the empty one is the
# default, and a form nobody filled in writes no empty stt_url
_VERIFY_DEFAULTS = {"enabled": False, "stt_url": "", "same_video": "off", "title_cards": "off",
                    "still": "default", "subtitles": "default", "audio": "default",
                    "openrouter_gap": 0}

# Where a TVDB id goes on thetvdb.com. Here rather than in catalogues.py: that
# file holds *platform* URL constants, TVDB is not a platform, and this exists
# only for rendering. See tvdb_url for why the dereferrer and not ?tab=series.
TVDB_SERIES_URL = "https://thetvdb.com/dereferrer/series/{tvdb_id}"

# results in these statuses are the point of running at all
_OK_STATUSES = {"grabbed", "dry-run"}

# ...and these are the ones nothing is wrong with either. An episode nobody has
# uploaded is the steady state of a backfill, not a fault, and a run that hit
# max_per_run before reaching an episode has already found it and will grab it
# next time. Calling three hundred of those "problems" buries the handful of
# rows that genuinely want a human — which is the only reason that list exists.
#
# The download queue's three belong here for the same reason. "queued" and
# "downloading" are a match found and handed over, on its way; "queue-full" is
# budget's twin, a match found that the next scan offers again once a place
# frees up. `killed` is not one of these: a video that went over the cap is
# something a person may want to look at, so it falls into problems.
_WAITING_STATUSES = {"no-match", "budget", "queued", "downloading", "queue-full"}

log = logging.getLogger(__name__)

# Source types that need a login, as {type name: service}. Derived from the
# registry rather than listed by hand, so a new paid source gets a settings
# block and its gating in the add form without this file being touched.
def _paid_types() -> dict[str, str]:
    return {
        name: cls.NETRC_SERVICE
        for name, cls in sorted(REGISTRY.items())
        if getattr(cls, "NETRC_SERVICE", None)
    }


# how late a scheduled run has to be before the page stops assuming it's fine.
# the loop rewrites the schedule the moment a cycle starts, so "still sleeping,
# two minutes past due" means nobody is home rather than a slow start.
_OVERDUE_GRACE_SECONDS = 120


class SonarrDown(Exception):
    """Sonarr didn't answer, or answered with an error. `cause` is what the
    client raised. str() is its message, which quotes a URL, so a page says how
    Sonarr failed from `cause` instead: _sonarr_failed here, and
    manage._sonarr_failed for a failure manage.add_to_sonarr catches itself."""

    def __init__(self, cause: Exception):
        super().__init__(str(cause))
        self.cause = cause


class _Guarded:
    """The Sonarr client, with whatever a call raises turned into SonarrDown.

    Every page but Manage shows used to ask Sonarr unguarded, so all of them were a
    500 while it was down, stopped for an upgrade, or answering 401 to a key
    that had changed. One exception type means one handler can say so (see
    create_app), and a page that can do without Sonarr catches just that,
    rather than every route deciding for itself what counts as Sonarr's fault.
    """

    def __init__(self, sonarr):
        self._sonarr = sonarr

    def __getattr__(self, name):
        attr = getattr(self._sonarr, name)
        if not callable(attr):
            return attr

        def call(*args, **kwargs):
            try:
                return attr(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001 — whatever Sonarr's failure looks like
                raise SonarrDown(exc) from exc

        return call


def _sonarr_status(exc: Exception) -> int | None:
    """The HTTP status Sonarr answered with, or None where it didn't answer.

    The two want different things checked. No answer is Sonarr stopped, or
    sonarr.url pointing somewhere it isn't; an answer means it's running, and
    a 401 is the API key it was given. So the pages that say Sonarr failed
    choose their heading and their advice by this, not only the error line.
    """
    status = getattr(getattr(exc, "response", None), "status_code", None)
    return status if isinstance(status, int) else None


class SonarrFailed(NamedTuple):
    """How Sonarr failed, in the words of each page that says so. Markup, so
    it's written the way the templates write an apostrophe."""

    said: Markup     # the error line. Never the message, which quotes a URL
    heading: Markup  # sonarr_down.html's title and heading
    check: Markup    # what to check, which every page follows with ", then reload."


_CHECK_THE_KEY = Markup(
    "Check that <code>SONARR_API_KEY</code> in the <code>.env</code> is its API key and that "
    "<code>sonarr.url</code> in <code>config.yml</code> points at it")


def _sonarr_failed(exc: Exception) -> SonarrFailed:
    """What went wrong with Sonarr, and what to check, chosen by how it failed.

    Answered or not was the whole of it, which sent a 500 to the API key. A
    status says which of the things between here and Sonarr's database said
    no. A 401 or 403 is the key. A 404 is an address that reaches a web server
    but not Sonarr's API, which is sonarr.url, most often missing the URL Base
    Sonarr was given behind a proxy. A redirect, which the client doesn't follow,
    is the same. A 5xx has got past the key: it's Sonarr
    falling over (a locked database), or a proxy in front of it that can't
    reach it, and their logs are what say which.

    And an answer that isn't JSON came from something, so it isn't "didn't
    answer", though requests hands it over with no status: a proxy's login
    page, or another service on Sonarr's port, both answering 200. requests
    raises its JSONDecodeError for that, a json.JSONDecodeError unless
    simplejson is installed, and nothing here installs it.

    manage._sonarr_failed is the same choice in plain text, for what the Add to
    Sonarr button, `check` and the fetch loop's log say. Keep the two in step.
    """
    status = _sonarr_status(exc)
    if status is not None:
        if status == 404 or 300 <= status < 400:
            check = Markup("Check that <code>sonarr.url</code> in <code>config.yml</code> is "
                           "Sonarr&rsquo;s own address, with its URL Base on the end if it has one")
        elif status >= 500:
            check = Markup("Check Sonarr&rsquo;s own log, and the log of any proxy in front of it")
        else:
            check = _CHECK_THE_KEY
        return SonarrFailed(Markup("Sonarr answered HTTP {}").format(status),
                            Markup("Sonarr Answered with an Error"), check)
    if isinstance(exc, json.JSONDecodeError):
        return SonarrFailed(
            Markup("Something answered at <code>sonarr.url</code>, and it was not "
                   "Sonarr&rsquo;s API"),
            Markup("Something Else Answered at Sonarr&rsquo;s Address"),
            Markup("Check that <code>sonarr.url</code> in <code>config.yml</code> is "
                   "Sonarr&rsquo;s own address, not a proxy&rsquo;s login page or another "
                   "service on that port"))
    return SonarrFailed(
        Markup("Sonarr did not answer ({})").format(type(exc).__name__),
        Markup("Sonarr Did Not Answer"),
        Markup("Check that Sonarr is running, that <code>sonarr.url</code> in "
               "<code>config.yml</code> points at it, and that <code>SONARR_API_KEY</code> in "
               "the <code>.env</code> is its API key"))


class ConfigRefused(Exception):
    """config.yml can't be used as it stands, and why. See _read_config."""


class ConfigUnwritable(ConfigRefused):
    """config.yml reads, and can't be edited: Config.load takes it and ruamel,
    which every write goes through, won't. A key written twice is the one that
    does that (configwriter._load), and so is a layout ruamel can't write back
    as YAML (configwriter._reads_back). Its own class because the page says
    something different: every page that only reads still works."""


class ConfigNotAddable(ConfigUnwritable):
    """config.yml reads and writes back as it is, and a series can't be added to
    it (configwriter.NotWritable.only_adding). The page says that, and that
    every edit still saves: "the config can't be edited" is false for it."""


def _refusal(exc: NotYaml, undone: str, then: str) -> str:
    """A write configwriter refused, as the problem, what that left undone and the
    way out. It says where, never what.

    `undone` is a clause that starts lowercase, with `{it}` where it names
    config.yml. A refusal about the layout (NotWritable) is said as sentences,
    with what was left undone before the layout and the way out, so that the way out
    is what the message ends on, and "then <what to do next>" hangs off that. A
    refusal that has no way out to say ends on "Fix that", which has the problem
    just before it for its antecedent.
    """
    if isinstance(exc, NotWritable):
        undone = undone.format(it="config.yml")
        return (f"{exc.problem}. {undone[0].upper()}{undone[1:]}. {exc.layout}. "
                f"{exc.way_out}, then {then}.")
    return f"{exc}, so {undone.format(it='it')}. Fix that, then {then}."


def _unwritable(exc: NotYaml) -> str:
    """A save that configwriter refused because ruamel won't load config.yml, or
    can't write it back as YAML, as the problem and the way out."""
    return _refusal(exc, "nothing was written to {it}", "save again")


def _refused_address(reason: str) -> str:
    """A Sonarr address the Settings form won't save, as the problem and the way
    out.

    The problem is config.web_url's own word for it — the loader's word and
    Manage shows' word as well, so the three can't drift — and the recovery is
    the same whichever check refused it, which is why it isn't written once per
    reason. The reason names the key; the field's hint on the page is what gives
    that name an antecedent.
    """
    return (f"{reason}. Not saved. Type the address that opens Sonarr in a browser: "
            f"http:// or https:// only, with no login in it.")


def _typed_back(typed: str) -> str:
    """What a refused address field is filled in with again — nothing, when what
    was typed carries a login.

    Everything else goes back, so a typo is corrected rather than retyped.
    Decided on the value rather than on which check refused it: an @ is what a
    login in a URL needs and what config.web_url refuses on, so no later
    rewording of a reason can quietly turn the echo back on. There is nothing to
    fix by hand in a value whose problem *is* the credential in it, and this page
    has no auth in front of it, so a password has no business going back into a
    value= attribute on it.

    The page says so where it happens, because the empty field it leaves is the
    one thing on this form that doesn't explain itself: a refusal, a blank field
    and the "no Sonarr links" placeholder read together as the address that was
    working having just been wiped. Nothing is written on a refusal. Its caller
    reports the withholding rather than testing the value a second time, so the
    note and the field cannot disagree about whether it happened.
    """
    return "" if "@" in typed else typed


def _read_config(config_path: str) -> Config:
    """Config.load, for a request.

    Config.load refuses a config.yml it can't use with SystemExit: a series
    with no sources, a yt-dlp option it doesn't take, a manage: that isn't a
    block. That's right for the CLI, which should stop and say so, and wrong
    here. Flask handles Exception and SystemExit isn't one, so it went past
    Flask to werkzeug, which closed the connection without an answer at all.
    As ConfigRefused it's a page that says what's wrong (see create_app).
    Config.load's messages are its own, and name no secret.

    The rest are the commoner ways the file breaks while this container is
    running, and none of them is a SystemExit: moved away, halfway through a
    hand edit, a word where a number goes. Each was a bare 500 on every page,
    and a traceback in the log every time an open tab polled /progress.json.
    NotYaml already says where and never what. The conversions quote a value
    at most, and nothing Config.load converts is where a secret lives.
    """
    try:
        cfg = Config.load(config_path)
    except SystemExit as exc:
        raise ConfigRefused(str(exc)) from None
    except FileNotFoundError:
        raise ConfigRefused(f"config.yml is not there: {config_path}") from None
    except OSError as exc:
        raise ConfigRefused(f"config.yml cannot be read ({exc.strerror or type(exc).__name__}): "
                            f"{config_path}") from None
    except NotYaml as exc:
        raise ConfigRefused(str(exc)) from None
    except UnicodeDecodeError as exc:
        # a ValueError as well, and nothing to do with any one value in it
        raise ConfigRefused(f"config.yml is not saved as UTF-8: byte {exc.start + 1} of it "
                            "cannot be read") from None
    except (ValueError, TypeError, AttributeError, ArithmeticError) as exc:
        # a number where an address or a path goes: .rstrip() on sonarr.url: 5,
        # Path() of staging_dir: 5. ArithmeticError for the number YAML spells
        # but Python won't convert (`.inf` through int(), an integer past a
        # float's range through float(), each an OverflowError and none of the
        # other three), which Config.load refuses by name wherever it reads an
        # amount (config.number) and this is the net under. A scalar where a
        # block of settings goes is Config.load's to refuse by name too
        # (config._block)
        raise ConfigRefused(f"config.yml has a value of the wrong kind ({exc})") from None
    # for the checks this request may start, in this process and its children
    dnsfallback.use(cfg.dns_fallback)
    return cfg


def _load(config_path: str) -> tuple[Config, Sonarr]:
    cfg = _read_config(config_path)
    sonarr = _Guarded(Sonarr(cfg.sonarr_url, cfg.sonarr_api_key))
    return cfg, sonarr


# ── time, as a human reads it ────────────────────────────────────────────
#
# "2h ago" beats an ISO timestamp for the question actually being asked, which
# is always "is that recent?" and never "what was the date". The absolute time
# stays on the element as a `datetime` attribute and a hover title, so nothing
# is lost — and index.html's tick re-renders these from that attribute, because
# a relative time goes wrong just by being looked at for long enough. Keep the
# thresholds below and that script's in step; they're deliberately trivial.


def _parse(iso: str | None) -> dt.datetime | None:
    try:
        when = dt.datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return None
    # everything written by this project is UTC and says so; be forgiving about
    # a hand-edited file that doesn't
    return when if when.tzinfo else when.replace(tzinfo=dt.timezone.utc)


def _magnitude(seconds: float) -> str:
    """How long, with no opinion about which way: '43m', '2h', '3d'.

    Floored, not rounded — 2h59m reads as "2h ago" the way people say it.
    Empty means "not even a minute", which each caller words for itself.
    """
    seconds = abs(seconds)
    if seconds < 60:
        return ""
    if seconds < 3600:
        return f"{int(seconds // 60)}m"
    if seconds < 172800:  # under two days, hours still read better than "1d"
        return f"{int(seconds // 3600)}h"
    return f"{int(seconds // 86400)}d"


def ago(iso: str | None, now: dt.datetime | None = None) -> str:
    """'2h ago'. Empty string for anything unparseable, so a corrupt timestamp
    shows as nothing rather than as a wrong number."""
    when = _parse(iso)
    if when is None:
        return ""
    magnitude = _magnitude(((now or dt.datetime.now(dt.timezone.utc)) - when).total_seconds())
    return f"{magnitude} ago" if magnitude else "just now"


def until(iso: str | None, now: dt.datetime | None = None) -> str:
    """'in 43m', or 'due now' once the moment has arrived or gone."""
    when = _parse(iso)
    if when is None:
        return ""
    seconds = (when - (now or dt.datetime.now(dt.timezone.utc))).total_seconds()
    magnitude = _magnitude(seconds)
    return f"in {magnitude}" if seconds > 0 and magnitude else "due now"


def standing(iso: str | None, now: dt.datetime | None = None) -> str:
    """How long a status has stood, as '26h' or '3d', once it is a day or more,
    and empty before that. A refusal's first hours are every refusal's, and say
    nothing its reason doesn't; a day of the same refusal every hour is what
    says the next upload isn't going to clear it."""
    when = _parse(iso)
    if when is None:
        return ""
    seconds = ((now or dt.datetime.now(dt.timezone.utc)) - when).total_seconds()
    return _magnitude(seconds) if seconds >= 86400 else ""


def took(seconds: float | None) -> str:
    """A run's length, as the strip says it: '14m', '2h', or 'under a minute'.
    Empty for none."""
    if not isinstance(seconds, (int, float)) or seconds < 0:
        return ""
    return _magnitude(seconds) or "under a minute"


def local(iso: str | None) -> str:
    """The full timestamp in this container's timezone, for a hover title."""
    when = _parse(iso)
    if when is None:
        return ""
    try:
        return when.astimezone().strftime("%a %d %b %Y, %H:%M")
    except (OverflowError, OSError, ValueError):
        # fromisoformat takes dates no zone conversion can carry:
        # 9999-12-31T23:59:59-23:00 is past year 9999 in UTC (OverflowError),
        # and 0001-01-01T00:00:00+05:00 is before year 1 in UTC. Naive edge
        # dates are a host matter: year 1 raises OSError on Windows, and on
        # Linux whether either end overflows depends on the container's zone.
        # A hand-edited stored time is meant to draw as nothing, not take the
        # page down with it.
        # ago() and until() only subtract two aware datetimes, which cannot
        # overflow a timedelta, so they need no such guard.
        return ""


def _by_season(rows: list[dict]) -> list[dict]:
    """Newest season first, each as its own group — the template hangs one
    <details> off each, so a show with three hundred outstanding episodes
    doesn't dump three hundred lines into the page.
    """
    grouped: dict[int, list[dict]] = {}
    for r in rows:
        grouped.setdefault(r["season"], []).append(r)
    return [{"season": season, "rows": rows} for season, rows in sorted(grouped.items(), reverse=True)]


def _summarize(state: dict | None, live=None, grabbed=None) -> dict | None:
    """state is whatever StatusStore.get() returned for one series — None means
    it's never been run. Turns the raw per-episode result list into what the
    tracked-series table wants: counts by status, and the rows behind them split
    into the two piles that mean different things.

    "Problems" is only ever rejected / parse-mismatch / unimported / failed /
    killed: something went wrong at our end and a person could do something
    about it. Episodes nobody has uploaded live in their own pile and are not
    called problems, because they aren't one — see _WAITING_STATUSES.

    `live` is _queue_overlay's answer for this series, or None for no queue.
    A Run that handed an episode to the download queue recorded it as queued
    or downloading, and .status.json keeps saying so until the next Run, which
    can be an hour after the file landed. So a row in either of those two is
    shown as the queue says it is now. So is a failure the Run queued again
    (`requeued`, see runner._enqueue), once its retry has ended: it stays a
    failure while the retry waits or runs, which is the Runner's point, but a
    retry that was grabbed is no longer a problem, whatever the Run wrote an
    hour ago. Everything else is the Run's record as it stands. Read-side
    only: nothing here writes .status.json, which stays the Run's.
    """
    if state is None:
        return None
    counts: dict[str, int] = {}
    problems: list[dict] = []
    waiting: list[dict] = []
    last_run = state.get("last_run")
    for r in state.get("results", []):
        if live is not None and (r.get("status") in _QUEUE_STATUSES or r.get("requeued") is True):
            r = live(r, last_run) or r
        # any row not already fine, which a manual grab newer than the Run has
        # since imported the episode of (_manual_overlay)
        if grabbed is not None and r.get("status") not in _OK_STATUSES:
            r = grabbed(r, last_run) or r
        counts[r["status"]] = counts.get(r["status"], 0) + 1
        if r["status"] in _OK_STATUSES:
            continue
        (waiting if r["status"] in _WAITING_STATUSES else problems).append(r)
    seasons = _by_season(problems)
    # the problem the tracked-series page says in full on the row: the newest
    # season's first, as the pile below it would list first. The rest go in
    # the pile, grouped again, so a pile of one season left has no season header
    first = seasons[0]["rows"][0] if seasons else None
    return {
        "last_run": state.get("last_run"),
        "skip_reason": state.get("skip_reason"),
        "counts": counts,
        "problem_seasons": seasons,
        "problem_count": len(problems),
        "first_problem": first,
        "other_problem_seasons": _by_season([r for r in problems if r is not first]),
        "waiting_seasons": _by_season(waiting),
        "waiting_count": len(waiting),
    }


# What the tracked-series page counts as standing now, from each series' latest
# run: a refusal is met again every hour, so a count over a day would count one
# episode twenty-four times (see _overview).
_REFUSED_NOW = ("rejected", "parse-mismatch")
_WAITING_NOW = ("budget", "queued", "downloading", "queue-full")
# what a download that didn't land came to, in the page's words
_NOT_LANDED_WORDS = {"unimported": "Sonarr will not import", "failed": "failed",
                     "killed": "over the cap", "refused": "refused before starting"}


def _overview(series: list[dict], held: dict, now: dt.datetime) -> dict:
    """The figure row at the top of the tracked-series page: what landed in the
    last 24 hours, and what stands now.

    The two halves come from two places on purpose. Landing is an event, and the
    status cache can't say it: an episode that landed has no row in the next run.
    So imported and didn't-land are counted from the download history
    (history.py), by episode and not by event, since a download retried after a
    failure is one episode. An episode whose latest event in the window is an
    import landed; one whose latest isn't, didn't, whatever came before it.
    Refused and waiting are standing states, read from each row's latest run,
    queue overlay and all (_summarize). Still missing is Sonarr's own count, and
    unknown when Sonarr didn't answer for any row.

    `counted` says what the 24 hours are counted from: "day" for a history older
    than the window, "since" for one begun inside it (a new install, or a file
    that couldn't be read and started again), and "none" for no history at all.
    The page draws "none" as no history yet, and a figure it can't back then as
    a dash, never as zero: didn't-land always, imported unless the rows' own
    grabs make it more than nothing.
    """
    started = _parse(held.get("started"))
    window = now - dt.timedelta(hours=24)
    latest: dict[tuple, dict] = {}
    for event in history.within(held, now):
        latest[(event["tvdb_id"], event["season"], event["number"])] = event
    landed = Counter(e["tvdb_id"] for e in latest.values() if e["outcome"] == "imported")
    missed = Counter(e["outcome"] for e in latest.values() if e["outcome"] != "imported")
    # The latest run's own grabbed rows are the same imports seen from the other
    # side (an inline grab, or a queued one the queue says has landed since:
    # _queue_overlay, _manual_overlay), there before the history has them (the
    # day it is deployed) or where writing it failed. So a series counts the
    # larger of the two, never the sum, and only a run inside the window: a
    # grabbed row stays until the series runs again, which with the loop
    # stopped is days. `imported` is what the rows say, plus any series the
    # history has and the rows don't (one taken out of config.yml since).
    for s in series:
        grabbed = _grabbed_since(s.get("state"), window)
        if grabbed > landed[s["tvdb_id"]]:
            landed[s["tvdb_id"]] = grabbed
    counts = [s["state"]["counts"] for s in series if s.get("state")]
    missing = [s["missing"] for s in series if s.get("missing") is not None]
    return {
        "counted": "none" if started is None else "since" if started > window else "day",
        "started": held.get("started"),
        "imported": sum(landed.values()),
        "imported_series": sum(1 for n in landed.values() if n),
        "imported_by_series": {t: n for t, n in landed.items() if n},
        "stale": sum(1 for s in series if s.get("stale")),
        "not_landed": sum(missed.values()),
        "not_landed_said": ", ".join(f"{n} {_NOT_LANDED_WORDS[k]}" for k, n in
                                     sorted(missed.items(), key=lambda kv: -kv[1])),
        "refused": sum(c.get(k, 0) for c in counts for k in _REFUSED_NOW),
        "misread": sum(c.get("parse-mismatch", 0) for c in counts),
        "waiting": sum(c.get(k, 0) for c in counts for k in _WAITING_NOW),
        "held": sum(c.get("budget", 0) for c in counts),
        "missing": sum(missing) if missing or not series else None,
    }


# How many days each tracked-series row's strip draws: the history's whole fortnight
# (history.KEEP_DAYS), a bar a day.
STRIP_DAYS = history.KEEP_DAYS

_DAY_SECONDS = 86400


def _ago_words(day: int) -> str:
    """A bar's day as its title says it: the last is the figure row's window, and each before
    it is a day further back."""
    back = STRIP_DAYS - 1 - day
    return "Last 24 hours" if back == 0 else "1 day ago" if back == 1 else f"{back} days ago"


def _days(held: dict, now: dt.datetime) -> dict:
    """Each series' last STRIP_DAYS days of downloads, from the download history, for the strip
    on its row (mock A's fortnight): {"known": the first day the history covers, or None for no
    history, "series": {tvdb id: [{"imported", "missed"}, ...] oldest day first}}.

    Downloads only, because they are all the history holds. Sonarr's refusals aren't in it and
    aren't drawn: a refusal is met again every run, so it would be an event an hour per standing
    refusal (twenty-four a day each, against the history's cap of 2,000 that its imports have to
    fit under) or a day's worth kept by some rule of its own on the write path, and the reason
    line already says how long one has stood (`first seen 3d ago`). The page says the strip is
    downloads.

    A day is 24 hours counted back from now, as the figure row's window is, so the last bar is
    what the figure row counts for the series. Within a day an episode counts by its latest event
    there, as the figure row counts it in its window: a failure retried and imported is an
    import. An event dated ahead of now (a clock put right, a hand edit) is in the last day, as
    the figure row counts it too; one older than the fortnight is in none. A day before the
    history began is not known, which the strip draws as no bar at all rather than as a day
    nothing happened."""
    started = _parse(held.get("started"))
    known = None
    if started is not None:
        back = int(max((now - started).total_seconds(), 0) // _DAY_SECONDS)
        known = max(STRIP_DAYS - 1 - back, 0)
    latest: dict[tuple, dict] = {}
    for event in held["events"]:
        back = int(max((now - _parse(event["at"])).total_seconds(), 0) // _DAY_SECONDS)
        if back < STRIP_DAYS:
            latest[(event["tvdb_id"], STRIP_DAYS - 1 - back, event["season"], event["number"])] = event
    series: dict[int, list[dict]] = {}
    for (tvdb_id, day, _, _), event in latest.items():
        days = series.setdefault(tvdb_id, [{"imported": 0, "missed": 0} for _ in range(STRIP_DAYS)])
        days[day]["imported" if event["outcome"] == "imported" else "missed"] += 1
    return {"known": known, "series": series}


def _strip_of(days: dict, tvdb_id: int) -> dict | None:
    """One row's strip as the template draws it: a bar a day, each with its kind and its words,
    and the fortnight in a sentence for a screen reader. None with no history at all.

    A bar's kind is what its height and colour say: `imported` (tall) for a day an episode
    landed, `missed` (half) for one with downloads that didn't land and none that did, `none`
    (a tick) for a day the history covers with nothing in it, `unknown` (no bar) before it
    began. A day with both is `imported`, and its title says both."""
    if days["known"] is None:
        return None
    counts = days["series"].get(tvdb_id) or [{"imported": 0, "missed": 0}] * STRIP_DAYS
    bars = []
    for day, c in enumerate(counts):
        if day < days["known"]:
            kind, said = "unknown", "before the download history began"
        elif c["imported"]:
            kind = "imported"
            said = f"{c['imported']} imported" + (f", {c['missed']} did not land" if c["missed"] else "")
        elif c["missed"]:
            kind, said = "missed", f"{c['missed']} did not land"
        else:
            kind, said = "none", "no downloads"
        bars.append({"kind": kind, "said": f"{_ago_words(day)}: {said}"})
    imported = sum(c["imported"] for c in counts)
    missed = sum(c["missed"] for c in counts)
    landed_on = sum(1 for c in counts if c["imported"])
    words = [f"{imported} imported on {landed_on} day{'s' if landed_on != 1 else ''}" if imported
             else "nothing imported"]
    if missed:
        words.append(f"{missed} did not land")
    span = STRIP_DAYS - days["known"]
    return {"bars": bars,
            "said": f"Downloads, last {span} day{'s' if span != 1 else ''}: " + ", ".join(words)}


def _grabbed_since(state: dict | None, window: dt.datetime) -> int:
    """How many of a series' latest-run rows say grabbed, when that run is inside
    the window, and 0 for one that isn't, wasn't searched or never ran."""
    if not state or state["skip_reason"]:
        return 0
    ran = _parse(state.get("last_run"))
    return state["counts"].get("grabbed", 0) if ran is not None and ran > window else 0


def _stale(state: dict | None, interval: int | None, now: dt.datetime) -> bool:
    """Whether a series' latest run is older than the loop's cycle says it should
    be, so its row is a cycle (or more) behind the rest.

    A cycle doesn't always reach every series: a Sonarr failure ends it at once
    (Runner.run), and the series after that keep the cycle before's rows. Each
    series runs once a cycle and a cycle starts `interval` after the last one
    finished, so a row that is current is at most an interval and a cycle's
    length old. Half an interval more is the margin for a long cycle. With no
    interval (a one-shot run, or nothing has checked in) there is no cycle to
    be behind, and nothing is."""
    if not state or not interval:
        return False
    ran = _parse(state.get("last_run"))
    return ran is not None and (now - ran).total_seconds() > interval * 1.5


def _attention(row: dict) -> int:
    """Where a series sorts on the tracked-series page: the rows that want
    somebody first. A problem (a refusal, a download that failed or was stopped,
    a file Sonarr won't take), a series that wasn't searched (skip_reason), or one
    Sonarr no longer has; then a series with episodes waiting to download; then
    one that has never run; then the rest, which is a series with nothing missing
    or whose missing episodes nobody has uploaded. Alphabetical within each."""
    state = row.get("state")
    if row.get("in_sonarr") is False or (state and (state["skip_reason"] or state["problem_count"])):
        return 0
    if state and any(state["counts"].get(k) for k in _WAITING_NOW):
        return 1
    if state is None:
        return 2
    return 3


# The tracked-series table's sortable heads, {key: (label, natural direction, what it sorts
# by)}. Status is the server's own order, the rows that want somebody first (_attention), and
# is the default: a page with no ?sort= is the page it was before the heads sorted.
_TRACKED_SORTS = {
    "series": ("Series", "asc", lambda s: s["title"].casefold()),
    "have": ("Have", "asc", lambda s: s["complete"]),
    "missing": ("Missing", "desc", lambda s: s["missing"]),
    "status": ("Status", "asc", _attention),
}
_TRACKED_DEFAULT = "status"


def _tracked_sorted(rows: list[dict], sort, direction) -> tuple[list[dict], str, str]:
    """The tracked-series rows in the asked-for order, and the order actually used, so the
    heads and their aria-sort say the sort that happened (_sorted does the same for Manage
    Shows). A sort or a direction nobody offers is the default, not an error: these are query
    parameters, and anybody can type one.

    Ties keep the server's order, the rows that want somebody first and then by title,
    whichever way the column goes. A row with no value to sort by (Have and Missing with
    Sonarr not answering for it) goes last either way: "unknown" isn't the most or the least
    of anything."""
    # text first: a value that isn't (a caller's list) is unhashable to `in`
    sort = sort if isinstance(sort, str) and sort in _TRACKED_SORTS else _TRACKED_DEFAULT
    natural = _TRACKED_SORTS[sort][1]
    direction = direction if direction in ("asc", "desc") else natural
    value = _TRACKED_SORTS[sort][2]
    in_order = sorted(rows, key=lambda s: (_attention(s), s["title"].casefold()))
    known = [s for s in in_order if value(s) is not None]
    unknown = [s for s in in_order if value(s) is None]
    return sorted(known, key=value, reverse=direction == "desc") + unknown, sort, direction


def _tracked_heads(sort: str, direction: str) -> dict[str, dict]:
    """Each sortable head of the tracked-series table: its label, where pressing it goes, and
    its aria-sort when it is the sorted one. Pressing the sorted head reverses it; any other
    starts at its own natural direction. The default sort in its natural direction is no
    parameter at all, so it is the page's own address."""
    heads = {}
    for key, (label, natural, _) in _TRACKED_SORTS.items():
        active = key == sort
        nxt = ("asc" if direction == "desc" else "desc") if active else natural
        plain = key == _TRACKED_DEFAULT and nxt == natural
        heads[key] = {
            "label": label,
            "aria": {"asc": "ascending", "desc": "descending"}[direction] if active else "",
            "href": url_for("index", sort=None if plain else key,
                            dir=None if nxt == natural else nxt),
        }
    return heads


def _live_progress(cfg) -> dict | None:
    """What the fetch loop is downloading right now, or None if nothing is.

    A snapshot that stopped being updated is treated as nothing rather than
    trusted — the loop can be killed mid-download and leave a file still
    claiming to be busy. See progress.py.
    """
    snapshot = progress_file.read(cfg.progress_file)
    if not snapshot or progress_file.is_stale(snapshot):
        return None
    return snapshot


def _schedule(cfg) -> dict | None:
    """The fetch loop's own clock: what it's doing, and when it goes again.

    Deliberately not staleness-gated the way the download snapshot is. A
    next_run that slid into the past is the most useful thing this file can
    say — it's the only way the page can tell that the loop isn't running at
    all — so it gets reported rather than quietly dropped. See schedule.py.
    """
    snapshot = schedule_file.read(cfg.schedule_file)
    if not snapshot:
        return None
    next_run = _parse(snapshot.get("next_run"))
    overdue = (
        snapshot.get("state") != "running"
        and next_run is not None
        and (dt.datetime.now(dt.timezone.utc) - next_run).total_seconds() > _OVERDUE_GRACE_SECONDS
    )
    # How long the last run took, for the strip's idle line: from its start to
    # its finish, both of which the loop writes. Only when both are there and
    # the finish comes after the start. A run going now has this run's start and
    # the last run's finish, which comes before it, so it has no duration until
    # it ends; and a hand-edited pair the wrong way round is no duration either.
    started, finished = _parse(snapshot.get("started")), _parse(snapshot.get("last_run"))
    took = None
    if started and finished and finished >= started:
        took = (finished - started).total_seconds()
    return {**snapshot, "overdue": overdue, "took": took}


def _cycle_running(schedule: dict | None) -> bool:
    """Whether the schedule says a whole cycle is going: running, with no scope.
    A Run now of one series, or a manual grab, runs in the wait with the
    series' name as its scope (Schedule.starting), and isn't one."""
    return bool(schedule) and schedule.get("state") == "running" and not schedule.get("scope")


def _finished(cfg) -> dict | None:
    """The strip's idle line for the tick (progress_json): when the last run
    finished and how long it took, already worded, or None while the schedule
    says a run is going or has no finish. The tick draws it when it clears a
    running state the page loaded with, so a run that ends while the page is
    open says what the server's idle line would, not a bare "Idle"."""
    snapshot = _schedule(cfg)
    if not snapshot or snapshot.get("state") == "running" or not snapshot.get("last_run"):
        return None
    at = snapshot["last_run"]
    return {"at": at, "ago": ago(at), "local": local(at), "took": took(snapshot.get("took"))}


# ── the download queue, as the pages read it ─────────────────────────────
#
# Everything below reads .downloads.json and the children's reports through
# downloads.read_view, which never raises and holds every field to the rules
# the fetch loop holds it to, and writes nothing: the pump is that file's one
# writer (downloads.py). The web's only way to change anything is to ask,
# through the inbox, which is what grab_cancel and grab_forgive do.
#
# With no queue there is no queue UI anywhere. A config with no downloads_file
# at all (test_web.py's stand-in) reads as exactly that, so every page renders
# as it did before the queue existed; a real Config always has one, and with
# the queue never used the file isn't there, the view is empty and nothing
# renders either.

# The queue file when config.yml won't load, so the pages that say what's wrong
# with it can still say what the fetch loop is downloading: it carries on with
# the last config it could read, and its children with it. Captured here, at
# import, rather than read off Config when it's wanted, because the tests
# replace the name `Config` in this module with a stand-in of their own — the
# reason _SCAN_DEFAULTS is read at import too.
_DOWNLOADS_FILE = Config.downloads_file

# How long a download may go without a new byte before the page says so. The
# child rewrites its report every few seconds whether or not bytes move (that
# is its heartbeat), so a report can be fresh while the download it describes
# has stalled, which is the Mr Uppity case the queue exists for: 180 KB and
# then nothing. Two minutes is long enough that a slow stream between
# fragments doesn't trip it.
_NO_DATA_AFTER_SECONDS = 120

# The two statuses a Run records for an episode it handed to the queue, and so
# the two the tracked-series page reads the queue again for (_summarize). The
# third way a Run hands one over, a failure queued again, is a `failed` row
# marked `requeued`, and only its ending is read.
_QUEUE_STATUSES = ("queued", "downloading")
# What a finished entry can show as on that page, from `recent`. The other two
# endings aren't in the Run's vocabulary: refused is the child finding the
# episode no longer wanted, and cancelled is a person pressing a button on the
# grab page, and for both the Run's own next word is the right one.
_OVERLAY_EVENTS = ("grabbed", "unimported", "failed", "killed")

# Who asked for an entry, in the page's words
_ASKED_BY = {"cycle": "a scan", "run-now": "Run now", "manual": "you"}

# The mark each way an entry can end is drawn with, beside its word: every
# state has both. Cancelled has no
# semantic weight, so it takes the mark no-match does.
_EVENT_ICON = {"grabbed": "check", "unimported": "x", "failed": "x", "refused": "x",
               "killed": "x", "cancelled": "minus"}


def _queue_path(cfg):
    """The queue file a page reads, or None for no queue UI at all.

    `cfg` None is config.yml not loading, which is _DOWNLOADS_FILE. Otherwise
    it's the config's own, and a config without the attribute has no queue:
    getattr rather than the attribute, because that is what makes the
    stand-in configs the tests use read as the queue never having existed."""
    if cfg is None:
        return _DOWNLOADS_FILE
    return getattr(cfg, "downloads_file", None)


def _retry_days(cfg) -> int:
    """How long a skipped video stays skipped: the config's probe_retry_days
    through downloads.retry_window, which is the pump's window too.

    Through it rather than read raw because the page does date arithmetic
    with it (the Skipped videos dates, the cap hint), and retry_window is what
    holds a stand-in's 0 or None to the default and a huge one to a century.
    Raw, a hundred million days overflowed a datetime, and read_view, which
    never raises, turned that into "the list couldn't be read" for as long as
    the file held one skipped video, while a download ran on unseen."""
    return downloads.retry_window(getattr(cfg, "probe_retry_days", None))


def _cap_hours(cfg):
    """The kill cap as the page writes it (24, not 24.0), or None where there's
    no config to say."""
    hours = getattr(getattr(cfg, "queue", None), "max_hours", None)
    return None if hours is None else _whole(hours)


def _read_queue(cfg, now: dt.datetime):
    """downloads.read_view for this config, or None for no queue."""
    path = _queue_path(cfg)
    if path is None:
        return None
    return downloads.read_view(path, now, retry_days=_retry_days(cfg))


def _fresh(report, now: dt.datetime) -> bool:
    """Whether a child's report is recent enough to believe it is alive.

    progress.STALE_AFTER_SECONDS, the line the Run's own snapshot is held to,
    because it's the same question: a child writes its report every few
    seconds while it lives, so one that stopped means it didn't. No report at
    all isn't fresh either. A stamp ahead of now is fresh: the web and the loop
    are two containers whose clocks needn't agree to the second, and calling a
    live download dead is the worse error (progress.py says the same)."""
    if report is None or report.updated is None:
        return False
    return (now - report.updated).total_seconds() <= progress_file.STALE_AFTER_SECONDS


def _phase(view_entry) -> str:
    """What an entry is doing: waiting, downloading, importing or finished.

    The entry's own state says the first and the third; for a running one, its
    child's report says whether it has moved on, since the pump only notices
    at its next look. A child that has reported importing has stopped talking
    to the provider, and one that has reported finished has exited and is
    waiting to be reaped."""
    entry, report = view_entry.entry, view_entry.report
    if entry.state in ("waiting", "importing"):
        return entry.state
    if report is not None and report.phase in ("importing", "finished"):
        return report.phase
    return "downloading"


def _percent_out(value) -> float | None:
    """A child's percentage as the page uses it: 0 to 100 to one place, or None.

    read_report has already held it to statefile.percent, and this holds it to
    that again where it's used, because this is the value that goes into a style
    attribute on every page and into the JSON the strip's tick paints from. Then
    to one place, which is all the strip and the Downloads table draw."""
    held = statefile.percent(value)
    return None if held is None else round(held, 1)


def _quiet_for(report, now: dt.datetime) -> str:
    """"4m" when a download's last new byte is over _NO_DATA_AFTER_SECONDS old,
    else "". A download that hasn't had a byte yet has nothing to be quiet
    since; "no size yet" is what the page says of that."""
    if report is None or report.last_bytes_at is None:
        return ""
    seconds = (now - report.last_bytes_at).total_seconds()
    return _magnitude(seconds) if seconds > _NO_DATA_AFTER_SECONDS else ""


def _held(holding: str) -> str:
    """Why nothing starts, in the Starts column's words. The pump's reasons
    are its own short strings (downloads.Snapshot.holding): the yt-dlp one
    reads better as a sentence, and the rest read fine after "held:"."""
    return "held for the yt-dlp update" if holding == "yt-dlp update" else f"held: {holding}"


def _start_words(view, cfg, now: dt.datetime) -> dict:
    """{key: (words, when)} for each waiting entry: what the Next up table says
    about when it starts, and when that is, or None for a hold with no time.
    The words are "next" for one that can start at the loop's next look, and
    empty for one that can start later, which the page says with the time.

    The pump's own rules (pump.next_starts, spec §E.3), walked in the same
    start order and read off the same numbers — downloads.gap_minutes and
    max_concurrent, and the file's last_start — so the page and the loop agree
    about what's holding a download, and differ only about when the loop next
    looks. Every entry the walk picks counts as the pump's picks do: it moves
    its provider's next start on by one gap, it takes one of the provider's
    max_concurrent slots, and its temp stem is taken. So with curiositystream's
    one slot, the second episode waits for a slot rather than being promised a
    start one gap after the first, which it can't have while the first (hours
    long) is still downloading. A prediction, all the same: nothing here can
    know when a running download will finish and give its slot back, so what
    waits for a slot or for its video says so with no time. None of this is
    known without config.yml, which is where the gaps and the off switches
    are, so without one the column says nothing rather than a guess.
    """
    if cfg is None:
        return {}
    waiting = [ev for ev in view.entries if ev.entry.state == "waiting"]
    if view.holding:
        held = _held(view.holding)
        return {ev.entry.key: (held, None) for ev in waiting}
    # what the pump counts against max_concurrent: children still talking to
    # the provider, stale ones included, since the pump holds their handles
    # until it reaps them
    busy = Counter(ev.provider for ev in view.entries
                   if ev.entry.state == "running" and _phase(ev) == "downloading")
    # the .part files being written: two episodes queued from one video must
    # never write the same one at once, so the second waits for the first
    stems = {ev.entry.temp_stem for ev in view.entries if ev.entry.state == "running"}
    free_at: dict[str, dt.datetime] = {}
    out = {}
    for ev in waiting:
        entry, provider = ev.entry, ev.provider
        # the off switch holds what a scan queued before it was flipped, and
        # not what a person pasted (docs/sources/README.md's max_per_run: 0)
        if entry.origin != "manual" and cfg.provider(provider).max_per_run == 0:
            out[entry.key] = (f"held: {provider} is off (max_per_run: 0)", None)
            continue
        cap = downloads.max_concurrent(cfg, provider)
        if cap is not None and busy[provider] >= cap:
            out[entry.key] = (f"waiting for a {provider} slot", None)
            continue
        if entry.temp_stem in stems:
            out[entry.key] = ("waiting for the same video's download", None)
            continue
        busy[provider] += 1
        stems.add(entry.temp_stem)
        gap = dt.timedelta(minutes=downloads.gap_minutes(cfg, provider))
        at = free_at.get(provider)
        if at is None:
            last = view.last_start.get(provider)
            at = now if last is None else last + gap
        if entry.not_before is not None and entry.not_before > at:
            at = entry.not_before
        at = max(at, now)
        # a time still to come is the words' whole content: the page draws it
        # as "in 7m", and the tick redraws that as "due now" once it passes
        out[entry.key] = ("next", at) if at <= now else ("", at)
        free_at[provider] = at + gap
    return out


def _strip_downloads(view, cfg, now: dt.datetime) -> dict | None:
    """What the status strip and /progress.json say about the queue, or None
    when there's no queue or nothing in it.

    {running, importing, waiting, one, next_start, holding}. `running` counts
    children with a fresh report that are still downloading: one whose report
    has gone quiet past _fresh isn't counted, because a strip claiming a
    download that died with the loop is the one thing the strip mustn't do.
    `one` is set only when exactly one is running, because the strip's meter
    is only honest over exactly one download (a meter over two
    unrelated downloads measures nothing). `next_start` is the earliest start
    _start_words predicts, as a stamp.
    """
    if view is None or not view.active:
        return None
    live = [ev for ev in view.entries if _fresh(ev.report, now)]
    running = [ev for ev in live if _phase(ev) == "downloading"]
    one = None
    if len(running) == 1:
        entry, report = running[0].entry, running[0].report
        quiet = _quiet_for(report, now)
        one = {"series": entry.series_title, "ident": entry.ident,
               "percent": _percent_out(report.percent),
               "no_data_for": quiet, "stale": bool(quiet)}
    waiting = sum(1 for ev in view.entries if ev.entry.state == "waiting")
    times = [at for _, at in _start_words(view, cfg, now).values() if at is not None]
    return {
        "running": len(running),
        "importing": sum(1 for ev in live if _phase(ev) == "importing"),
        "waiting": waiting,
        "one": one,
        "next_start": downloads.iso(min(times)) if times else None,
        "holding": _held(view.holding) if view.holding else "",
    }


def _shell_downloads(cfg) -> dict | None:
    """_strip_downloads for the strip and the tick, guarded on its own.

    read_view never raises, so what this guards is the reading of it: a bug
    here must cost the strip its queue half, never the Run's half that was
    there before the queue was (see _shell_state)."""
    try:
        now = downloads.utcnow()
        return _strip_downloads(_read_queue(cfg, now), cfg, now)
    except Exception:
        log.exception("could not read the download queue for the status strip")
        return None


def _in_queue_detail(entry) -> str:
    """A tracked-series row's words for an entry the queue has now, for when
    it has moved on since the Run wrote the row. runner._held's, without its
    times: how long it's been at it is on Manual grab, read fresh."""
    if entry.state == "waiting":
        # said, as runner._held says it: this one has stalled once already,
        # and the next thing that can happen to it is the skip
        return ("in the download queue, its second try after the cap stopped the first"
                if entry.kills == 1 else "in the download queue, waiting for its turn")
    if entry.state == "importing":
        return "downloaded; Sonarr is importing it"
    return "downloading now; Manual grab shows how far along it is"


def _queue_overlay(view, tvdb_id: int):
    """For _summarize: a function from one result row (and the Run's
    last_run) to the row as the queue now says it is, or None to leave it.

    Still in the queue: the live state, queued or downloading, with words for
    that state in place of the Run's, which were written for the other one
    ("in the download queue (1 waiting, 0 downloading)" beside a downloading
    row). A failure the Run queued again keeps its row while the retry is
    still in the queue (see _summarize). Gone from it: the newest `recent`
    event for the episode, if it's newer than the Run that wrote the row and
    is one of _OVERLAY_EVENTS, with its detail. Anything else leaves the row
    alone. None when there's no queue."""
    if view is None:
        return None
    active = {ev.entry.key: ev.entry for ev in view.entries}

    def overlay(row: dict, last_run) -> dict | None:
        season, number = row.get("season"), row.get("number")
        # .status.json is hand-editable, and key_for() int()s what it's given
        if type(season) is not int or type(number) is not int:
            return None
        key = manualgrab.key_for(tvdb_id, season, number)
        entry = active.get(key)
        if entry is not None:
            if row.get("status") not in _QUEUE_STATUSES:
                return None
            now_says = "queued" if entry.state == "waiting" else "downloading"
            if now_says == row.get("status"):
                return None
            return {**row, "status": now_says, "detail": _in_queue_detail(entry)}
        ran = _parse(last_run)
        # recent is newest first, so the first event for the key is its newest
        event = next((e for e in view.recent if e.key == key), None)
        if event is None or event.at is None or (ran is not None and event.at <= ran):
            return None
        if event.state not in _OVERLAY_EVENTS:
            return None
        # `since` is when the queue said so, not the row's: that is when the
        # Run first wrote it queued, and a download stopped at the cap a minute
        # ago is not a problem that has stood for the days it waited
        return {**row, "status": event.state, "detail": event.detail,
                "since": downloads.iso(event.at)}

    return overlay


def _manual_overlay(outcomes: list[dict], tvdb_id: int):
    """What a row says once a manual grab has imported its episode, or None for no such
    grab: a function of (row, the Run that wrote it), as _queue_overlay's is.

    The outstanding list is read from the status cache, and a manual grab deliberately
    writes nothing there: an entry there is a claim about what a source found, and
    nothing did. So after a grab imported, the row went on saying "no source has it"
    until the next run, when the episode was no longer wanted. The grab's own outcome
    (manualgrab.outcomes, newest first) says it, keyed as these rows are: a "grabbed"
    one newer than the Run says the row is grabbed, by hand, in its own words.
    """
    newest: dict[str, dict] = {}
    for outcome in outcomes:
        key = outcome.get("key")
        if isinstance(key, str) and key not in newest:
            newest[key] = outcome

    def overlay(row: dict, last_run) -> dict | None:
        season, number = row.get("season"), row.get("number")
        if type(season) is not int or type(number) is not int:
            return None
        outcome = newest.get(manualgrab.key_for(tvdb_id, season, number))
        if outcome is None or outcome.get("state") != "grabbed":
            return None
        at, ran = _parse(outcome.get("at")), _parse(last_run)
        if at is None or (ran is not None and at <= ran):
            return None
        return {**row, "status": "grabbed", "detail": f"grabbed by hand: {outcome.get('detail') or ''}".rstrip(": ")}

    return overlay


def _day(when: dt.datetime) -> str:
    """"4 Oct": a skip's end as a person says it, in this container's zone."""
    local_when = when.astimezone()
    return f"{local_when.day} {local_when:%b}"


def _pumped(view, cfg) -> bool:
    """Whether the fetch loop has a pump reading this queue: switched on, or
    switched off with entries still to drain. The loop's own condition for
    making one (spec §H.1, downloads.enabled or downloads.has_active), read off
    the view the page already has rather than a second load of the file.

    Everything on the grab page that promises the loop will do something —
    the section, and the cancel and forgive that write to its inbox — is
    behind this, because with no pump nothing will ever do it. An unreadable
    file has no entries, as has_active reads it too: with the queue off,
    there's no pump to rewrite it, so the page says nothing of it, which is
    what it said before the queue existed."""
    return view is not None and (downloads.enabled(cfg) or view.active)


def _downloads_page(view, cfg, now: dt.datetime) -> dict | None:
    """The Downloads section of the grab page, ready to render, or None to
    render no section.

    It renders while there is a pump (_pumped): the queue switched on, or the
    file still has entries in it (the queue switched off and draining).
    Otherwise the grab page is exactly what it was before the queue existed.
    """
    enabled = downloads.enabled(cfg)
    if not _pumped(view, cfg):
        return None
    cap = _cap_hours(cfg)
    starts = _start_words(view, cfg, now)
    downloading, next_up = [], []
    for ev in view.entries:
        entry = ev.entry
        row = {"id": entry.id, "series": entry.series_title, "ident": entry.ident,
               "episode_title": entry.episode_title, "provider": ev.provider,
               "video_id": entry.video_id, "url": entry.url}
        if entry.state == "waiting":
            words, at = starts.get(entry.key, ("", None))
            next_up.append({
                **row,
                "asked_by": _ASKED_BY[entry.origin],
                "queued": downloads.iso(entry.enqueued_at),
                "starts": words,
                # only a time still to come goes on the page as one
                "starts_at": downloads.iso(at) if at is not None and at > now else None,
                # a scan's or Run now's, which Cancel skips for retry_days,
                # rather than a pasted one, which it simply drops
                "scheduled": entry.origin != "manual",
            })
        else:
            downloading.append({**row, **_progress_cells(ev, now, cap)})
    return {
        "downloading": downloading,
        "next_up": next_up,
        "finished": [{"series": e.series_title, "ident": e.ident,
                      "episode_title": e.episode_title, "state": e.state,
                      "icon": _EVENT_ICON[e.state], "detail": e.detail,
                      "at": downloads.iso(e.at) if e.at is not None else None}
                     for e in view.recent],
        "skipped": [{"video": r.video, "series": r.series_title, "ident": r.ident,
                     "why": (("killed at the cap twice" if cap is None
                              else f"killed at {cap}h twice")
                             if r.reason == "killed" else "skipped by hand"),
                     "until": downloads.iso(r.until), "until_day": _day(r.until)}
                    for r in view.dead],
        "unreadable": view.unreadable,
        "held": _held(view.holding) if view.holding else "",
        # config.yml's word, not the file's `admitting`: the switch is what a
        # person flipped, and the pump catches up with it at its next cycle
        "off_with_entries": cfg is not None and not enabled and view.active,
        "updated": downloads.iso(view.updated) if view.updated is not None else None,
        "limit": getattr(getattr(cfg, "queue", None), "limit", None),
        "retry_days": _retry_days(cfg),
    }


# what each outcome of a search is called on the page, the pill it wears and its mark: every
# state colour here comes with a drawn mark (see index.html), so none is told by colour alone
_FALLBACK_OUTCOMES = {"nothing": ("nothing usable", "pill-failed", "x"),
                      "queued": ("already downloading", "", "down"),
                      "deferred": ("held for the next run", "pill-budget", "clock"),
                      "error": ("search failed", "pill-failed", "x")}


def _grab_status(grab: dict, now: dt.datetime) -> tuple[str, str, str]:
    """Where one grab has got to: its words, its pill class and its mark."""
    # short, because a pill doesn't wrap and this column sits beside a release name
    if grab["dry_run"]:
        return "dry run", "", "minus"
    if grab["x265"]:
        return "x265 arrived", "pill-x265", "check"
    if grab["imported"]:
        if grab["kind"] == "x264":
            return "waiting for x265", "pill-x264", "clock"
        return "imported", "pill-grabbed", "check"
    at = _parse(grab["at"])
    if at is not None and now - at > dt.timedelta(days=fallback.FOLLOW_DAYS):
        return "never imported", "pill-failed", "x"
    return "downloading", "", "down"


def _past_grace(cfg) -> int:
    """How many episodes Quality fallback's page lists past their grace period and still
    missing: its file, and the rule its table is drawn by (_fallback_page's `stuck`)."""
    return sum(1 for e in fallback.read(cfg.fallback_file)["episodes"]
               if e["outcome"] in _FALLBACK_OUTCOMES)


# how long since the last look before the tracked-series page says so. Past a good long run of
# the quality fallback, during which nothing is looked at
_LEFTOVERS_STALE = dt.timedelta(hours=2)


def _leftovers(cfg, state: dict, now: dt.datetime) -> dict:
    """The left-behind torrents as both pages that mention them draw them: config.yml's switch
    and category, and what .fallback.json holds for that category. A list made for another
    category is not shown as this one's.

    `note` is what the tracked-series page says while the check is on (_leftover_note), None for
    nothing: that it is not happening (the container has never written, or has gone quiet, or its last look failed), or
    that it found something."""
    spec = getattr(cfg, "leftovers", None) or LeftoverSpec()
    ours = state["leftovers_category"] == spec.category
    rows = state["leftovers"] if ours else []
    finished = [r for r in rows if r["kind"] == "finished"]
    unfinished = [r for r in rows if r["kind"] == "unfinished"]
    # the file keeps the longest left and says how many there were; a hand edit can make the
    # two disagree, and the rows that are there are counted whatever the figures say
    total = max(state["leftovers_total"], len(rows)) if ours else 0
    finished_n = min(max(state["leftovers_finished"], len(finished)), total - len(unfinished))
    failed = state["leftovers_failed"] if ours else None
    unread = state["leftovers_unread"] if ours else 0
    checked = state["leftovers_checked"] if ours else None
    at = _parse(checked) if checked else None
    # the container writing and not looking, which a run going for hours is: its own page dates
    # the last look, and there is nothing to do about it
    stale = at is None or now - at > _LEFTOVERS_STALE
    if state["updated"] is None:
        note = "never"
    elif fallback.quiet(state, now):
        note = "quiet"
    elif failed:
        note = "failed"
    elif total or unread:
        note = "found"
    else:
        note = None
    return {"on": spec.enabled, "category": spec.category,
            "hours": _whole(spec.hours), "one_hour": spec.hours == 1,
            "checked": checked, "stale": stale,
            "failed": failed, "unread": unread, "total": total,
            "finished": finished, "unfinished": unfinished,
            "finished_n": finished_n, "unfinished_n": total - finished_n,
            "more": total - len(rows), "updated": state["updated"], "note": note}


def _leftover_note(cfg, now: dt.datetime) -> dict | None:
    """_leftovers for the tracked-series page, and None, with no file read, while the check is
    off. getattr as for the fallback's block on the Settings page: a config with no block at
    all is one with it off."""
    spec = getattr(cfg, "leftovers", None)
    if spec is None or not spec.enabled:
        return None
    return _leftovers(cfg, fallback.read(cfg.fallback_file), now)


def _fallback_page(cfg, now: dt.datetime) -> dict:
    """Everything the Quality fallback page draws, from config.yml and .fallback.json.

    Whether it is on is config.yml's to say, not the file's: the file says what the container
    last did, and a switch flipped on the Settings page a moment ago hasn't reached it yet. The
    file's own word is used for what it is doing within that (waiting, or running), and its age
    decides whether anybody is there to do it."""
    state = fallback.read(cfg.fallback_file)
    spec = cfg.fallback
    # a file older than fallback.QUIET is a container that has stopped: the rule Docker's
    # health check uses too (health.py)
    quiet = fallback.quiet(state, now)
    if state["updated"] is None:
        status = "never"
    elif quiet:
        status = "quiet"
    elif not spec.enabled:
        status = "off"
    else:
        status = state["state"] or "idle"
    episodes = state["episodes"]
    # what the rail counts too (_past_grace): the same file and the same rule
    stuck = sorted((e for e in episodes if e["outcome"] in _FALLBACK_OUTCOMES),
                   key=lambda e: e["aired"] or "", reverse=True)
    waiting = sorted((e for e in episodes if e["outcome"] == "grace"),
                     key=lambda e: e["allowed"] or "")
    return {
        "status": status,
        "spec": spec,
        "grace": _whole(spec.grace_days),
        "window": _whole(spec.window_days),
        "progress": state["progress"],
        "next_run": state["next_run"] if status == "idle" else None,
        "updated": state["updated"],
        "asked": fallback.asked(cfg.fallback_file),
        "run": state["run"],
        "grabs": [{**g, "status": _grab_status(g, now)} for g in state["grabs"][:60]],
        "stuck": [{**e, "said": _FALLBACK_OUTCOMES[e["outcome"]]} for e in stuck],
        "waiting": waiting,
        "log": list(reversed(state["log"]))[:60],
        "leftovers": _leftovers(cfg, state, now),
        "stalls": {"on": spec.clear_metadata_stalls, "minutes": _whole(spec.metadata_minutes),
                   "stalled_on": spec.clear_stalled_downloads,
                   "hours": _whole(spec.stalled_hours),
                   "near_done": fallback.NEAR_DONE, "replacements": fallback.REPLACEMENTS,
                   "checked": state["stalls_checked"],
                   "cleared": [{**c, "said": _cleared_why(c)} for c in state["cleared"][:60]]},
    }


def _waited(cleared: dict) -> str:
    """How long a cleared download sat at "downloading metadata": from its grab to its removal."""
    added, at = _parse(cleared["added"]), _parse(cleared["at"])
    if added is None or at is None or at < added:
        return ""
    return fallback.how_long(at - added)


def _cleared_why(cleared: dict) -> str:
    """Why one download was cleared, in the words its check wrote, or for a magnet that never got
    its metadata, how long it waited for it."""
    if cleared["kind"] == "stalled":
        return cleared["why"] or "stalled with no progress"
    waited = _waited(cleared)
    return f"no metadata for {waited}" if waited else "no metadata"


def _gigabytes(size) -> str:
    return f"{size / 1e9:.2f} GB" if isinstance(size, int) and size > 0 else ""


def _progress_cells(view_entry, now: dt.datetime, cap) -> dict:
    """The Progress and Running cells of one Downloading row."""
    entry, report = view_entry.entry, view_entry.report
    phase = _phase(view_entry)
    percent = None
    if phase == "importing":
        progress = "Sonarr is importing it"
    elif phase == "finished":
        progress = "finished; the fetch loop records it at its next look"
    else:
        percent = _percent_out(report.percent if report is not None else None)
        progress = "no size yet" if percent is None else f"{percent:.0f}%"
    note = ""
    if not _fresh(report, now):
        if report is None or report.updated is None:
            note = "has not reported yet"
        else:
            quiet = _magnitude((now - report.updated).total_seconds()) or "a minute"
            note = f"has not reported for {quiet}"
    elif phase == "downloading":
        quiet = _quiet_for(report, now)
        note = f"no data for {quiet}" if quiet else ""
    # started_at is always set on a running entry (downloads._entry makes it
    # now rather than leave it unset), and the guard is for the type checker
    elapsed = ""
    if entry.started_at is not None:
        elapsed = _magnitude((now - entry.started_at).total_seconds()) or "under a minute"
    notes = []
    if entry.kills:
        notes.append("second try")
    if entry.interrupted:
        notes.append("resumed after a restart")
    return {"phase": phase, "percent": percent, "progress": progress, "progress_note": note,
            "running": f"{elapsed} of {cap}h" if cap is not None and elapsed else elapsed,
            "running_notes": notes}


def _ask_banner(view, asks_path, kind: str, ident: str, cfg) -> tuple[str, str] | None:
    """What the grab page says after a cancel or a forgive, checked against the
    files rather than taken from the query string, or None for nothing.

    The index's ?queued= banner is the precedent: a parameter survives every
    reload of its URL, so a banner that only echoed it would go on saying a
    cancel is on its way long after the loop dealt with it — or, for a
    download that had already started, say it was cancelled when nothing
    could be. (class, words), the class being the banner's kind.

    The two "Asked to" promises need a pump to keep them (_pumped): an ask
    left in the inbox of a queue that's switched off and empty is never taken,
    and saying on every reload that it's about to be would be the echo this
    exists not to be. What the files say already happened is said whether or
    not there's a pump now. An unreadable file says nothing at all: nothing in
    it can be checked. Nor does no file, for a forgive: see below.
    """
    if view is None or view.unreadable or not downloads.ask_ok(kind, ident):
        return None
    pumped = _pumped(view, cfg)
    pending = downloads.pending_asks(asks_path)
    if kind == "cancel":
        if pumped and ident in pending.cancel:
            return ("banner", "Cancel requested; applies within a few seconds.")
        event = next((e for e in view.recent if e.id == ident and e.state == "cancelled"), None)
        if event is not None:
            if event.origin == "manual":
                return ("banner", "Removed. Nothing was fetched.")
            return ("banner", _skipped(view, event))
        entry = next((ev.entry for ev in view.entries if ev.entry.id == ident), None)
        if entry is not None and entry.state in ("running", "importing"):
            cap = _cap_hours(cfg)
            return ("note", "Already started, so it cannot be stopped from here. Killed at "
                            + ("its cap" if cap is None else f"{cap}h")
                            + " if unfinished.")
        return None
    if pumped and ident in pending.forgive:
        return ("banner", "Retry requested; applies within a few seconds.")
    # Once the loop has taken the ask, neither file carries the key any more,
    # so "no live record has it" is all there is to check: which is also
    # exactly what "can match it again" means. But only of a file a pump has
    # written (`updated` is its stamp; a pump stores once as it opens): with
    # the queue never used there's no file, nothing can have been forgiven,
    # and a URL carried over would get "Done" on a page that's otherwise the
    # one from before the queue.
    if view.updated is None:
        return None
    if all(record.video != ident for record in view.dead):
        return ("banner", "Retry cleared; the next scan can match that video.")
    return None


def _skipped(view, event) -> str:
    """The banner for a cancelled scheduled entry. It gives the date the skip
    ends only while the dead record that holds it is live and says so. With
    no record, because it expired, or was forgiven with Try it again, or was
    edited out, any date worked out here would be a promise the files don't
    keep: `recent` is capped by count, not age, so the cancel can be weeks
    old, and a forgiven video can be matched again today. So it says only
    what happened. view.dead is live records only (read_view)."""
    key = downloads.dead_key(event.provider, event.video_id) if event.provider else None
    for record in view.dead:
        if record.video == key:
            return f"Skipped. Not matched to this episode again until {_day(record.until)}."
    return "Skipped."


def _title_of(series: dict | None, tvdb_id: int) -> str:
    """Sonarr's title for a row, or "tvdb <id>" when there is no usable one.

    The index sorts its rows on the title's casefold() and this runs outside
    the except SonarrDown that keeps the page up, so a record whose title is
    null, a number or missing was a bare 500 for the whole page. Sonarr's
    answers are treated as hostile; one bad record costs its own row's title."""
    title = (series or {}).get("title") if isinstance(series, dict) else None
    return title if isinstance(title, str) and title.strip() else f"tvdb {tvdb_id}"


def _series_row(spec, sonarr: Sonarr | None, status: StatusStore,
                queued: dict | None = None, counts_by_id: dict | None = None,
                view=None, grabbed: list[dict] | None = None) -> dict:
    """One tracked series' row. `sonarr` None means Sonarr didn't answer: the
    row is the tracked list's and the status cache's, and in_sonarr is None,
    which is unknown rather than gone.

    `counts_by_id` is progress() already asked for every row at once, keyed by
    Sonarr's series id — see the index route. A row whose id isn't in it asks
    for itself, which is what the one caller that has no batch to hand does.

    `view` is the download queue as the index route read it, once for every
    row, or None for no queue; see _summarize for what it changes.
    """
    series = sonarr.series_by_tvdb(spec.tvdb_id) if sonarr is not None else None
    counts = None
    if series:
        counts = (counts_by_id or {}).get(series["id"])
        if counts is None:
            counts = sonarr.progress(series["id"], spec.seasons, spec.seasons_from,
                                     spec.ignore_air_date, has_ended(series))
    return {
        "tvdb_id": spec.tvdb_id,
        "title": _title_of(series, spec.tvdb_id),
        "note": spec.note,
        # each source type once, in config.yml's order, for the chips beside the
        # title: named as the series form names it (_type_name)
        "platforms": list(dict.fromkeys(_type_name(src.type) for src in spec.sources)),
        "in_sonarr": series is not None if sonarr is not None else None,
        "monitored": series.get("monitored", True) if series else None,
        "missing": counts["missing"] if counts else None,
        "present": counts["present"] if counts else None,
        "total": counts["total"] if counts else None,
        # percent of the show actually on disk — the backfill bar
        "complete": round(counts["present"] / counts["total"] * 100) if counts and counts["total"] else None,
        "state": _summarize(status.get(spec.tvdb_id), _queue_overlay(view, spec.tvdb_id),
                            _manual_overlay(grabbed, spec.tvdb_id) if grabbed else None),
        # set while this series has a "run now" the fetch loop hasn't picked up
        # yet. it stays on the row until the loop claims it, which is the only
        # acknowledgement the web container honestly has to give — it cannot run
        # anything itself, so "queued" is the whole truth. see runrequest.py.
        "queued": queued,
    }


def _with_sonarr_load(rows: list[dict], library: dict, sonarr: Sonarr,
                      cutoff: dict) -> list[dict]:
    """Annotate each unsourced row with what's actually outstanding on it in
    Sonarr.

    Both counts are columns on Manage shows and the table sorts by Missing
    descending out of the box, which subsumes the partition this used to do
    here: a show with no `sources:` entry and nothing missing or below its
    quality cutoff is technically on the worklist but isn't costing anything,
    and the reader's attention belongs on the rows above it.

    Either key being absent from a row is the flaky-Sonarr case — the caller
    only rebinds on success, so rows are never half-annotated — and both the
    sort keys and the cells are written to survive it. See _SORTS.

    Missing is asked of Sonarr here, one request per row, overlapped (see
    Sonarr.progress_many). Cutoff Unmet is not asked at all: the only way to
    ask is a library-wide query that took Sonarr 29 seconds on an
    instance of a few hundred series, which was the whole of this page's 31-second load. The
    fetch loop asks it once a cycle and leaves the answer in a cache — see
    cutoffcache.py — and `cutoff` here is that file, already read.
    """
    if not rows:
        return rows
    jobs = []
    for row in rows:
        sid = (library.get(row["for_tvdb_id"]) or {}).get("id")
        if sid is not None:
            jobs.append((sid, None, None))
    counts = sonarr.progress_many(jobs)
    # No cache yet — the loop hasn't finished a cycle since this was added, or
    # its container is stopped. Then the key is left off every row, which is the
    # same em dash the cells and the sort already draw for the flaky-Sonarr
    # case: not asked. A cache that *is* there and doesn't mention a series is
    # a real zero — Sonarr lists only what is below its cutoff.
    unmet = cutoff.get("counts") or {}
    known = bool(cutoff.get("at"))
    out = []
    for row in rows:
        series = library.get(row["for_tvdb_id"]) or {}
        sid = series.get("id")
        missing = counts.get(sid, {}).get("missing", 0) if sid is not None else 0
        annotated = {**row, "missing": missing}
        if known:
            annotated["cutoff_unmet"] = unmet.get(sid, 0)
        out.append(annotated)
    return out


def _worklist(report: dict, library: dict) -> list[dict]:
    """Every row on Manage shows' add-from-sources list, in the order it is
    drawn, each marked `is_new` or not.

    Shared by /manage and the rows fragment behind the live filter, which is
    the whole reason it is a function: two routes drawing the same list off
    four different filters is two lists that drift.

    Cheap, and deliberately so — the report is a file read and the rest is
    arithmetic. The one thing it needs from Sonarr is `library`, which the
    caller has fetched once.
    """
    absent = manage_module.rows_in(report, "absent")

    # Only the rows Sonarr could take. The rest of the diff is films, which
    # this app has nothing to do with, and shows that resolve to no single
    # TVDB series, which no button here could act on — both used to get a
    # <details> of their own, and between them they were two thirds of the
    # page. They stay in the stored report, so `scan --all` and the resolve
    # cache still see them; they just aren't shown.
    #
    # Also not the ones Sonarr has, and one Add per series: two collections of
    # one show are one series. That is manage.addable's to say and not this
    # page's, because the scan's own tally asks it too. The figure `reefarr
    # scan` and the scan's log line print is this list's length as of the scan,
    # and it stays that way by there being only the one function; only what
    # follows is the page's own. With Sonarr down `library` is empty and none
    # of the Sonarr part comes off, which is what the note at the top of the
    # page is for. The collections are worked out before anything below is
    # taken off the list, so an added collection doesn't hand its place to the
    # next one while the stored scan catches up.
    rows = manage_module.addable(absent, library)

    # ...minus what has already been added. The scan that rebuilds `absent`
    # runs weekly, so without this a show stayed on the worklist for six more
    # days with a live Add button under it, and pressing it again got "already
    # in Sonarr under a different name" — which is true, unhelpful, and
    # describes what the last press did.
    #
    # Only adds made *since* the last scan, which is what makes this
    # self-healing rather than permanent. `added` is never pruned, so matching
    # on it alone hid a row for good — including after somebody removed the
    # series from Sonarr again, when the honest answer is that it is addable
    # once more. A scan newer than the add has already had its say: if it still
    # lists the row as absent, Sonarr really doesn't have it.
    done = _added_since(report)
    rows = [r for r in rows if (r["platform"], r["key"]) not in done]

    # In the catalogue now, absent at the previous scan. These had a
    # collapsible region of their own above the table and were taken out of it,
    # which meant the heading's count and the list under it disagreed by
    # however many had arrived, and a sentence per section explaining the gap.
    # One list now, and a pill on the row (manage.html). Marked from `arrivals`
    # rather than filtered against it, so nothing can fall between the two
    # lists: the pill is a fact about a row that is on this one either way.
    # .get, not [...], as defence in depth: .manage.json is hand-editable and
    # rows_in already refuses a row with no usable `key` or `platform`, so
    # nothing here should be missing either. A row that was would be
    # (None, None), which matches no row below: it marks nothing and takes
    # nothing off the list, where indexing it would be a 500 on the whole page.
    arrived = {(r.get("platform"), r.get("key"))
               for r in manage_module.rows_in(report, "arrivals")}
    for row in rows:
        row["is_new"] = (row["platform"], row["key"]) in arrived

    # New first, then source, then name. The operator's order: what turned up
    # since the last scan is the reason to be on this page, and the Source
    # column carries the grouping the per-platform regions used to — so each
    # platform is a contiguous block rather than iview with strays threaded
    # through it.
    rows.sort(key=lambda r: (
        not r["is_new"],
        catalogues.platform_name(r.get("platform") or "").casefold(),
        (r.get("real_title") or r.get("title") or "").casefold()))
    return rows


def _new_shows(cfg) -> int:
    """How many shows Manage shows marks new: its worklist's rows that arrived at the last
    scan (_worklist), from the stored scan as the page reads it, less what has been added
    from the page since.

    Without Sonarr's library, which the page asks for and this can't (it is worked out for
    the rail on every page). So a show added to Sonarr some other way since the scan stays
    counted here until the next scan, where the page, asking Sonarr, has already taken it
    off. The scan itself left out everything Sonarr had when it ran."""
    report = manage_module.believed(manage_module.read_state(cfg.manage.state_file),
                                    cfg.manage.read_seasons)
    return sum(1 for row in _worklist(report, {}) if row["is_new"])


# The most a rail count says as a number. The rail is measured to hold "Episode verification"
# beside the alert mark and "99+" (base.html's --rail), and a wider figure would push the label
# onto a second line; past this many, "99+" says there are plenty, which is all the link has
# to say before the page says the rest.
RAIL_COUNT_MAX = 99


class _WhenLooked:
    """A template's mapping worked out the first time the template looks in it, and kept.

    The shell's context goes to every template rendered, the fragments included: Manage shows'
    rows behind the live filter are rendered on each pause in typing, and draw no rail. A name
    looked up that it hasn't got is None, which a template takes for nothing."""

    def __init__(self, make):
        self._make = make
        self._made = None

    def __getattr__(self, name):
        if self._made is None:
            self._made = self._make()
        return self._made.get(name)


def _rail_counts(cfg) -> dict[str, int]:
    """What waits on three pages, for their rail links: the shows Manage shows marks new
    (_new_shows), the episodes Quality fallback lists past their grace period (_past_grace),
    and the files Episode verification says are another episode, or carry another's
    subtitles (verifypage.problems). Each from the state file its page reads, through that
    page's reader and by that page's rule, so a link and its page say the same thing.

    On every page, so none of them asks Sonarr or anything else across the network. The
    stored scan is the one with any weight: about 11 ms to read and count on the workstation
    for 1,600 shows, the read /manage itself makes on every load. The other two files are
    small and capped.

    A count that can't be worked out is no count, and the rail draws nothing for it: the
    readers don't raise on anything a file holds (docs/state-files.md), and this is for
    anything else, which must not cost every page its rail."""
    counts = {}
    for name, count in (("manage", _new_shows), ("fallback", _past_grace),
                        ("verify", verifypage.problems)):
        try:
            counts[name] = count(cfg)
        except Exception as exc:
            log.debug("the rail's %s count could not be worked out: %s", name, exc)
    return counts


def _matching(rows: list[dict], q: str) -> list[dict]:
    """`rows` whose name matches the filter, over the whole list.

    Filtering server-side rather than in the browser is the point: the list is
    paged, so on a real catalogue most of it is not in the response being
    looked at, and a filter over the rendered rows would only ever search the
    hundred on screen. The live filter fetches this same list back rather than
    hiding rows it already has, for exactly that reason.
    """
    if not q:
        return rows
    needle = q.casefold()
    return [r for r in rows
            if needle in (r.get("real_title") or r.get("title") or "").casefold()
            or needle in (r.get("tvdb_title") or "").casefold()]


# The collapsible region on Manage shows, by the id a control inside it carries
# to say it is the one being used. A whitelist: the value arrives from a query
# string or a form field, and a region id the page never drew has no business
# steering what it renders. "arrivals" was the other one, until its rows joined
# the list at the foot of the page — a stale link carrying it opens nothing,
# which is what a whitelist is for.
_REGIONS = ("tracked",)


def _region_arg(value) -> str | None:
    """`?open=` as a region id, or None for anything else — which url_for then
    drops, so nothing the page didn't draw survives a round trip."""
    return value if value in _REGIONS else None


def _text(value) -> str:
    """A sort key that can't be compared against a different type."""
    return str(value if value is not None else "").casefold()


def _number(value) -> int:
    """The same, for a count or a year. 0 for anything that isn't one.

    OverflowError too: int() of a float infinity, which json.loads reads from a
    bare `Infinity` in a hand-edited file, is one, and is neither of the other two.
    """
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return 0


def _id_text(text) -> int | None:
    """A Sonarr id off a form or a query string, as str() spells one, or None: not "007", not
    " 7", not Arabic-Indic digits, and not one longer than an id can be."""
    if isinstance(text, str) and statefile.id_key(text):
        return int(text)
    return None


def _whole(value):
    """A number without the `.0` a float renders, and anything else as it is.

    For a field that is usually a whole number of days and is allowed not to be.
    Rendered through int() it would show 0 for half a day, and the next save of
    anything else on that form would write the 0 back.
    """
    try:
        number = float(value)
    except (TypeError, ValueError):
        return value
    return int(number) if number.is_integer() else number


def _typed_number(text, name: str, key: str) -> tuple[int | float | None, str]:
    """One of the download queue's numbers as the Settings form posted it:
    (value, "") or (None, reason), and (None, "") for a blank field.

    The loader's own check, config.number with config.BOUNDS, and not a copy:
    a form that saved what the loader then refused would stop the fetch loop's
    next reload, and a copy of the bounds is how that happens. The form's text
    is turned into a number first, because number() refuses a string on
    purpose (in config.yml, a quoted "24" is a mistake worth naming).

    int() before float(), so whole-number text is the int the loader would
    have read from the same digits in config.yml, at its exact value. float()
    alone turns 400 typed digits into inf, and number() would then say
    "infinity and NaN aren't", which isn't what anybody typed; as an int it
    gets the loader's plain range sentence, as it would from config.yml.
    float() is still what reads "2.5", and "nan" and "inf", which number()
    then refuses as the loader does. Text neither can read is handed to
    number() as a value that isn't a number, so the reason is the loader's
    plain sentence for that (it names the key and the range) rather than one
    written here.
    """
    text = (text or "").strip()
    if not text:
        return None, ""
    for read in (int, float):
        try:
            value = read(text)
        except ValueError:
            continue
        return config_number(value, name, **BOUNDS[key])
    return config_number(object(), name, **BOUNDS[key])


def _written(value):
    """A number as config.yml should say it: 30, not 30.0, and a fraction as
    it is. number() hands back a float for anything not required whole."""
    return int(value) if isinstance(value, float) and value.is_integer() else value


# The column order and the sort whitelist are one object, so a header can never
# offer a sort the route would fall back out of. Each entry is
# (header, the direction it sorts on its first press, the key): a count starts
# at its largest, a name at its first.
#
# Every key reads with .get(...) and never row["missing"], because those two
# keys are absent whenever _with_sonarr_load raised — which is the flaky-Sonarr
# case this whole section was written to survive. A KeyError there would be a
# 500 on the one page that must not have one.
#
# And every key goes through _text or _number rather than `or ""`/`or 0`, which
# guard against a missing value but not against a surprising one. .manage.json
# is hand-editable and nothing on the way in asks year, tvdb_title or for_title
# to be of any particular type — tvdb_url is int()-or-None one function up for
# exactly that reason. A sort compares rows against each other, so a single row
# carrying "year": "2020" beside one carrying 2019 is a TypeError and the same
# 500. platform_name is left alone: it already answers anything at all with a
# str.
_SORTS = {
    "source": ("Source", "asc",
               lambda r: catalogues.platform_name(r.get("platform") or "").casefold()),
    "series": ("Series", "asc", lambda r: _text(r.get("for_title"))),
    "tvdb": ("TVDB", "asc", lambda r: (_text(r.get("tvdb_title")), _number(r.get("year")))),
    "missing": ("Missing", "desc", lambda r: _number(r.get("missing"))),
    "cutoff": ("Cutoff Unmet", "desc", lambda r: _number(r.get("cutoff_unmet"))),
}
_DEFAULT_SORT = "missing"


def _sorted(rows: list[dict], sort: str, direction: str) -> tuple[list[dict], str, str]:
    """`rows` in the asked-for order, plus the order actually used.

    Both are handed back so the headers and their aria-sort render the sort
    that happened rather than the one the query string asked for. A sort nobody
    offers falls back rather than 400-ing: the page is read-only and a mistyped
    query param is not an error worth a page of its own — the same instinct as
    platform_name, which never raises and never blanks.

    Python's sort is stable and sourceable() already handed these over
    alphabetically, so a sort by Missing on a library where nothing has a count
    degrades to alphabetical rather than to noise.
    """
    sort = sort if sort in _SORTS else _DEFAULT_SORT
    natural = _SORTS[sort][1]
    direction = direction if direction in ("asc", "desc") else natural
    return sorted(rows, key=_SORTS[sort][2], reverse=direction == "desc"), sort, direction


def _page_of(rows: list, page: int, size: int) -> tuple[list, int, int]:
    """One page of `rows`, the page actually served, and how many there are.

    Clamped rather than refused. A ?page= past the end is a stale link or a
    typed URL, not a fault worth its own page, and an empty table under a
    heading saying "Add from sources · 574" would read as the list having lost
    its rows. Flask's type=int already hands back None for ?page=abc, so
    garbage lands on page 1 the same way.
    """
    pages = max(1, -(-len(rows) // size))
    page = min(max(page, 1), pages)
    start = (page - 1) * size
    return rows[start:start + size], page, pages


def _page_state(form) -> dict:
    """What Manage shows was holding when one of its row buttons was pressed.

    Both POSTs answer with a redirect, and both used to rebuild it out of the
    banner arguments alone — so pressing Add on page 6 of the worklist came
    back to page 1 with the search cleared, and every row after the first cost
    five presses of Next to reach again. The forms carry these the same way
    they already carry the platform and the key.

    `open` is which collapsible region the button was sitting in, which is what
    lets that region come back open; see manage.html. Blank is None so url_for
    drops it and the canonical /manage never accumulates a default.
    """
    return {
        "q": (form.get("q") or "").strip() or None,
        "sort": (form.get("sort") or "").strip() or None,
        "dir": (form.get("dir") or "").strip() or None,
        "page": form.get("page", type=int) or None,
        "open": _region_arg(form.get("open")),
    }


def _parse_source(form, prefix: str, stored=None) -> dict | None:
    """One source row from the form (prefix is "s1", "s2", ...). None means the
    row was left blank — fine for every row but the first.

    `stored` is the source config.yml has on the same row, or None (an add, or
    a row past the stored ones). Only its title_regex is read, and only from
    there: see _unshowable_keys for why the form never takes one.
    """
    number = prefix[1:]
    stype = (form.get(f"{prefix}_type") or "").strip()
    value = (form.get(f"{prefix}_value") or "").strip()
    if not value:
        # a type is preselected by the <select>, so a blank address is the only
        # honest signal that a row was left alone
        return None
    if not stype:
        raise ValueError(f"source {number} needs a type")
    if stype not in REGISTRY:
        raise ValueError(f"source {number}: unknown type {stype!r}")

    source: dict = {"type": stype}

    label = (form.get(f"{prefix}_label") or "").strip()
    if label:
        source["label"] = label

    # where this source points, under the option its own type uses for it.
    # Source.address is the one statement of that mapping — see it for why this
    # isn't three branches here and another three in _form_from_entry.
    source[REGISTRY[stype].address] = value

    # the form draws a Season field on every row, and this is what keeps it out
    # of an entry that would ignore it: iview and YouTube swallow unknown
    # options, so a season there is a line of config.yml that does nothing.
    # Source.takes_season is the one statement of which types take one, and
    # the scan's writers read it too (manage.source_entry).
    if REGISTRY[stype].takes_season:
        season = (form.get(f"{prefix}_season") or "").strip()
        if season:
            try:
                source["season"] = int(season)
            except ValueError:
                raise ValueError(f"source {number}: season must be a whole number")
    if REGISTRY[stype].tidies_titles:
        # a channel listing mixes shows, so this is the one source type with a
        # title to tidy (Source.tidies_titles); iview's titles come off one show.
        # Kept as typed: the runner removes it from a title verbatim, so the
        # space in " | Planet America" is the operator's, and " HD" is not "HD"
        # ("SHD Zoo Vets" loses its H and D to the second). Only a line break
        # is dropped, which no one types into a one-line field and a hostile
        # POST could. A value of nothing but blanks is no strip at all.
        title_strip = (form.get(f"{prefix}_title_strip") or "").rstrip("\r\n")
        if title_strip.strip():
            source["title_strip"] = title_strip
        # carried from the stored row, never from the post. The card shows it
        # read-only, under no field name, so nothing posted is ever read here.
        pattern = stored.get("title_regex") if isinstance(stored, dict) else None
        if isinstance(pattern, str):
            source["title_regex"] = pattern

    # both of these are read generically by the runner, for any source type —
    # iview's enumerate() takes the limit too, and a big iview show benefits
    # from the same listing cache a big channel does
    for key in ("catalogue_limit", "catalogue_ttl_hours"):
        raw = (form.get(f"{prefix}_{key}") or "").strip()
        if raw:
            try:
                source[key] = int(raw)
            except ValueError:
                raise ValueError(f"source {number}: {key.replace('_', ' ')} must be a whole number")
            # ...and held to the loader's own kind for it (config.SOURCE_OPTIONS),
            # not a copy, for _typed_number's reason: a save the loader then
            # refused would make every page the config-refused one, this form
            # included, and the loop's next start a fatal first load. The only
            # int either refuses is one too large for a float: the runner reads
            # catalogue_ttl_hours with float(), and 400 typed digits overflow it.
            if not SOURCE_OPTIONS[key].takes(source[key]):
                raise ValueError(f"source {number}: {key.replace('_', ' ')} is too large a number")

    # the per-source yt-dlp block. Only ytdlopts.KEYS are readable from here,
    # and each one is validated on the way in — this page has no auth in front
    # of it, and yt-dlp options are not all inert data. See ytdlopts.py.
    try:
        ytdl = ytdlopts.clean({key: form.get(f"{prefix}_{key}") for key in ytdlopts.KEYS})
    except ytdlopts.BadOption as exc:
        raise ValueError(f"source {number}: {exc}")
    if ytdl:
        source[ytdlopts.SOURCE_KEY] = ytdl

    return source


# The source keys the form has a field for, whatever the type: what
# _form_from_entry prefills and _parse_source reads back. Season and Title strip
# are drawn on every row and dropped, in _parse_source, from a type that would
# ignore them, so they are owned here for every type: that drop is the form
# regenerating a key it shows, not one it can't. "type", the address (which
# key that is depends on the type: _address_key) and the yt_dlp block
# (ytdlopts.SOURCE_KEY, read key by key through ytdlopts.KEYS) make up the rest of
# what _unshowable_keys treats as the form's own, and so does title_regex, which
# the card shows read-only and a save carries from the stored row
# (_parse_source).
_FORM_SOURCE_KEYS = ("label", "title_strip", "season", "catalogue_limit", "catalogue_ttl_hours")


# Words Title Case leaves in lower case unless they are first or last.
_MINOR_WORDS = frozenset(("a an the and but or nor for to of in on at by as per via vs with "
                          "from into").split())
# Spellings Title Case keeps whatever the case it was handed.
_BRAND_WORDS = {"iview": "iview", "yt-dlp": "yt-dlp", "x264": "x264", "x265": "x265",
                "tvdb": "TVDB"}


def _cap(text):
    """A label in Title Case: every word capitalised except the minor ones (a, the,
    for, to, ...) that are neither first nor last. A word is left as spelled when it
    holds a digit (x265, S01E01), an internal capital (ABC, TVDB, McKay) or is a known
    brand spelling (iview, yt-dlp), and so is a word opening with a bracket, which is a
    unit ("(seconds)"). Capitalize would lower what follows the first letter, which
    loses a name in the middle, so this does its own."""
    words = str(text or "").split(" ")
    filled = [i for i, w in enumerate(words) if w]
    last = filled[-1] if filled else -1
    out = []
    for i, word in enumerate(words):
        bare = word.rstrip(".,;:!?)")
        if bare.lower() in _BRAND_WORDS:
            out.append(_BRAND_WORDS[bare.lower()] + word[len(bare):])
        elif (not word or any(c.isdigit() for c in word) or word[0] == "("
              or any(c.isupper() for c in word[1:])):
            out.append(word)
        elif i not in (0, last) and bare.lower() in _MINOR_WORDS:
            out.append(word.lower())
        else:
            out.append("-".join(part[:1].upper() + part[1:] for part in word.split("-")))
    return " ".join(out)


def _sentence(text):
    """A line's first letter in upper case and the rest as it is: for a sentence or a
    fragment of source data, which Title Case would spoil. A codec stays as it is
    spelled (x264, x265)."""
    text = str(text or "")
    return text if text.startswith("x26") else text[:1].upper() + text[1:]


def _type_name(stype: str) -> str:
    """What the series form calls a source type: its display_name, or for one
    with none (an unknown type in a hand-edited file), the type as written."""
    cls = REGISTRY.get(stype)
    return (cls.display_name if cls else "") or str(stype or "")


# The fields a source card shows only for some types, and which: the rest are
# every type's. Season and Title strip are dropped on save from any other
# (_parse_source), so the card hides what the save would drop. Player client
# is YouTube's own extractor argument (ytdlopts.resolve writes it under
# extractor_args.youtube), and set on anything else it does nothing.
_FIELD_TYPES = {
    "season": " ".join(n for n, cls in REGISTRY.items() if cls.takes_season),
    "title_strip": " ".join(n for n, cls in REGISTRY.items() if cls.tidies_titles),
    "player_client": "youtube",
}


def _address_key(stype: str) -> str:
    """The option a source of this type keeps its address under. Source.address
    is the one statement of it; an unknown type has no class to ask, and is read
    as the url every type but two uses."""
    return REGISTRY[stype].address if stype in REGISTRY else "url"


def _form_from_entry(entry) -> dict:
    """A config.yml entry flattened back into form fields, for prefilling an edit.

    The inverse of _entry_from_form, and it has to stay that way: anything this
    doesn't carry across is a setting the edit form would silently drop on the
    next save. That's why it walks every source rather than the first two.
    """
    form: dict = {}
    if entry.get("note"):
        form["note"] = str(entry["note"])
    if entry.get("seasons"):
        form["seasons"] = ",".join(str(s) for s in entry["seasons"])
    elif entry.get("seasons_from") is not None:
        form["seasons"] = f"{entry['seasons_from']}+"
    if entry.get("min_duration") is not None:
        form["min_duration"] = str(entry["min_duration"])
    if entry.get("check_air_date"):
        # only when true, because that is how the checkbox reads it back — an
        # unchecked box posts nothing at all, so "absent" has to mean off on
        # both sides of the round trip
        form["check_air_date"] = "1"
    if entry.get("ignore_air_date"):
        form["ignore_air_date"] = "1"
    if entry.get("placeholder_numbering_veto"):
        form["placeholder_numbering_veto"] = "1"

    for i, source in enumerate(entry.get("sources") or [], start=1):
        prefix = f"s{i}"
        stype = source.get("type", "")
        form[f"{prefix}_type"] = stype
        form[f"{prefix}_value"] = str(source.get(_address_key(stype)) or "")
        for key in _FORM_SOURCE_KEYS:
            # not a list, which a one-line field can't show and str() would
            # show as Python: _unshowable_keys names a title_strip that is one
            if source.get(key) is not None and not isinstance(source[key], list):
                form[f"{prefix}_{key}"] = str(source[key])
        # only the keys the form has fields for. Anything else in there came
        # from a config.yml that Config.load would refuse to start on anyway
        # (it runs the same ytdlopts.clean), so dropping it on save is a repair.
        for key, value in (source.get(ytdlopts.SOURCE_KEY) or {}).items():
            if key in ytdlopts.KEYS:
                form[f"{prefix}_{key}"] = str(value)
    return form


def _unshowable_sources(entry) -> list[str]:
    """The stored entry's sources past the last row the form renders, named.

    _form_from_entry walks every source, but the form renders MAX_SOURCES rows
    and _entry_from_form reads MAX_SOURCES back, so a source past them is
    prefilled into a dict, never drawn, never posted, and then rewritten out of
    `sources:` by the save. Getting here takes a file hand-edited past the
    ceiling, or one written before configwriter refused to go past it — the scan's
    "Also fetch from X" and auto_source both stop at MAX_SOURCES now, and
    sourceable() drops the offer before either of them sees it.
    """
    sources = (entry or {}).get("sources") or []
    named = []
    for i, source in enumerate(sources[MAX_SOURCES:], start=MAX_SOURCES + 1):
        stype = source.get("type", "")
        what = " ".join(p for p in (stype, str(source.get(_address_key(stype)) or "")) if p)
        named.append(f"source {i} ({what})" if what else f"source {i}")
    return named


def _too_many_sources(entry, hidden: list[str]) -> str:
    """Why the form won't save this series, and what to do instead.

    config.yml is live shared state and this is the web container writing it, so
    a source dropped here stops being fetched on the next cycle. Refused rather
    than carried through in hidden fields: the form's own hint promises that
    every field is submitted, and a row nobody can see is not a field.
    """
    return (f"This form cannot save {len(entry['sources'])} sources, only {MAX_SOURCES}. "
            f"Edit {', '.join(hidden)} in config.yml.")


def _unshowable_keys(entry) -> list[tuple[int, list[str]]]:
    """Each stored source's keys the form has no field for, by source number,
    and a title_strip that is a list, which its field can't show.

    update_series_entry replaces the entry with what the form posted, and the
    form posts what it has fields for, so a key without one goes on the next
    Save without a word. title_regex was the one that mattered: the Mr. Men
    Show's @mrmenofficial source carries one, and without it the channel's
    episodes are numbered wrong again. Config.load hands a source *any* key it
    finds (they become constructor options, and iview's `timeout` is one that no
    field sets either), so this can't ask the loader which keys are real.

    It asks the other question: which keys does the form own? The address for
    the source's type, the ones _form_from_entry carries (_FORM_SOURCE_KEYS),
    title_regex, and the yt_dlp block, whose own contents ytdlopts.clean already
    refuses at load if they aren't ytdlopts.KEYS. Everything else is named. A
    list of the keys that hurt would drop the next one somebody teaches a source
    class without a word, which is the failure this exists for.

    title_regex is the form's to show but not to set: the card draws it
    read-only, and a save copies it from the stored row (_parse_source). No
    field takes one, because this page has no auth in front of it, and a
    pattern typed into it runs over every title in every listing the fetch loop
    reads; a pattern that backtracks hangs it. Nothing the form posts is ever
    written as an unowned key either (_parse_source reads named fields only), so
    a key smuggled in as a form field goes nowhere; the refusal is asked of the
    stored entry, never the post.

    title_strip has a field, but of one line, and the form writes what is typed
    into it as one piece of text (_parse_source reads one value a field). A list
    there is config.yml's alone, for a channel that decorates its titles more
    than one way, and a save would put one literal, or none, where it was. So
    it is named here like a key with no field, by what it is.
    """
    named = []
    for i, source in enumerate((entry or {}).get("sources") or [], start=1):
        owned = {"type", _address_key(source.get("type", "")), ytdlopts.SOURCE_KEY,
                 "title_regex", *_FORM_SOURCE_KEYS}
        extra = [str(key) for key in source if key not in owned]
        if isinstance(source.get("title_strip"), list):
            extra.append("a title_strip that is a list")
        if extra:
            named.append((i, extra))
    return named


# The keys of a series entry the form has a field for, or writes itself: anything
# else on a stored entry (a fuzzy_threshold set by hand) would be dropped by a save,
# so _form_refusal names it and the save is refused.
_FORM_SERIES_KEYS = frozenset({"tvdb_id", "sources", "note", "seasons", "seasons_from",
                               "min_duration", "check_air_date", "ignore_air_date",
                               "placeholder_numbering_veto"})


def _form_refusal(entry) -> str | None:
    """Why the form won't save this stored entry, or None when it can.

    The one place both pages ask: the edit page says it on load so nobody finds
    out by pressing Save, and the save says it again, since a stale tab or a
    hand-built POST never loaded the page. A source past the last row is said
    first, because it is the bigger hole and the keys on it can't be seen to
    be dealt with anyway.
    """
    hidden = _unshowable_sources(entry)
    if hidden:
        return _too_many_sources(entry, hidden)
    keys = _unshowable_keys(entry)
    # the series' own keys the form has no field for (a fuzzy_threshold set by hand),
    # which a save would drop the same way, said ahead of the sources'
    unowned = sorted(k for k in (entry or {}) if isinstance(k, str) and k not in _FORM_SERIES_KEYS)
    if unowned:
        keys = [(None, unowned)] + list(keys)
    if not keys:
        return None
    parts = []
    for number, names in keys:
        listed = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
        parts.append(f"{'this series' if number is None else f'source {number}'} has {listed}, "
                     "which this form cannot save")
    said = "; ".join(parts)
    return f"{said[0].upper()}{said[1:]}. Edit config.yml instead."


def _validate_sources(entry: dict, cfg: Config, series_title: str) -> tuple[list, bool, bool]:
    """Check every source in an entry. Returns (verdicts, blocking, warning).

    `blocking` means an address that doesn't resolve — there is nothing to save
    that would ever match anything, so the save is refused. `warning` means it
    resolves but something still looks off: a show out of its catch-up window,
    or a listing that never mentions the series. Those save on a second press,
    because both are legitimate and neither is detectable any other way. So
    does a paid source with no login, whose listing works and whose downloads
    can't. With validate_playability on, it also covers no probed video
    playing, and a video that's DRM-protected. A paid source with no login is
    never probed (validate._worth_probing): its row has said it already.

    Each source is checked at the catalogue_limit it will actually run with, so
    what this reports is what the runner will see — not a deeper look that finds
    a show the runner would then never reach — up to validate.CHECK_DEPTH. A
    deeper limit is checked to that depth, which fits inside the save's 45
    seconds where the whole listing would not, and a row whose listing reached
    it says it read that much of what the runner reads (Verdict.runs_with).

    Each is checked in a child process, against one deadline for the whole
    save (validate.check_within). A check that ran and gave no verdict is
    blocking, as a check that fell over is (validate.check_source's except
    makes it a verdict that is not ok). One that was never started
    (too little of the save's time was left, or the places ran out, or the
    child could not be started) is a warning: nothing was asked of its address.
    """
    # a save's playback probes, shared by its sources in the order the runner
    # checks them: at most two extra requests a save, not two a source. None
    # means validate_playability is off and nothing is probed at all.
    probes_left = PER_SAVE if cfg.validate_playability else None
    # ...and its seconds, the same way: one clock for every source on the form,
    # so the page answers inside a reverse proxy's minute however many hang
    deadline = time.monotonic() + validate.CHECK_BUDGET
    verdicts = []
    for source in entry.get("sources") or []:
        options = {k: v for k, v in source.items() if k != "type"}
        limit = int(options.get("catalogue_limit", cfg.catalogue_limit))
        verdict = check_source(
            source["type"], options, limit=min(limit, validate.CHECK_DEPTH), expect=series_title,
            credentials_file=cfg.credentials_file,
            # the provider's yt-dlp block as well as the source's own, which is
            # what the runner builds with (runner._plan). A check under other
            # options is a check of a different source.
            ytdl_defaults=cfg.provider(source["type"]).ytdl,
            probes=probes_left,
            min_duration=entry.get("min_duration"),
            deadline=deadline,
        )
        if limit > validate.CHECK_DEPTH:
            verdict.runs_with = limit
        if probes_left is not None and verdict.playability is not None:
            probes_left = max(0, probes_left - verdict.playability.probed)
        verdicts.append(verdict)
    blocking = any(not v.ok for v in verdicts)
    # mentions == 0 and show_matches is False are the same signal read off the
    # two different kinds of source, and only one of them is ever set — see
    # validate.check_source. `is False` rather than `not`, because None means
    # the question wasn't asked and must not read as a failed answer.
    warning = any(
        v.ok and (not v.usable or v.mentions == 0 or v.show_matches is False
                  or (v.playability is not None and v.playability.warns))
        for v in verdicts
    )
    return verdicts, blocking, warning


def _season_count(stored) -> int:
    """How many seasons a stored entry lists. Whatever else `seasons:` holds in a
    hand-edited file (a bare number, text) is not a list and lists none."""
    seasons = (stored or {}).get("seasons")
    return len(seasons) if isinstance(seasons, list) else 0


def _posted_rows(form) -> int:
    """How many source rows the form posted: every rendered row, not the first
    two — Planet America has three sources and a form that only read two would
    drop the third on the next save."""
    try:
        return max(1, min(int(form.get("source_count") or MAX_SOURCES), MAX_SOURCES))
    except ValueError:
        return MAX_SOURCES


def _row_checks(form, verdicts) -> dict:
    """Each save check by the form row it is about, for that row's card.

    _validate_sources checks entry["sources"] in order, and that list holds the
    posted rows with an address, in row order (_entry_from_form skips a blank
    one), so the nth verdict is the nth such row, not row n.
    """
    if not verdicts:
        return {}
    rows = [i for i in range(1, _posted_rows(form) + 1)
            if (form.get(f"s{i}_value") or "").strip()]
    return dict(zip(rows, verdicts))


def _entry_from_form(tvdb_id: int, form, stored=None) -> dict:
    count = _posted_rows(form)

    # row i of the form is source i of the stored entry: _form_from_entry drew
    # them in that order, and a blank row ahead of a filled one doesn't move it
    stored_sources = (stored or {}).get("sources") or []
    sources = []
    for i in range(1, count + 1):
        source = _parse_source(form, f"s{i}",
                               stored_sources[i - 1] if i <= len(stored_sources) else None)
        if source is not None:
            sources.append(source)
    if not sources:
        raise ValueError("source 1 needs a type and a URL/slug")

    entry: dict = {"tvdb_id": tvdb_id}

    note = (form.get("note") or "").strip()
    if note:
        entry["note"] = note

    seasons_raw = (form.get("seasons") or "").strip()
    if seasons_raw:
        # "2019+" means the floor, not the set. A show numbered by calendar year
        # needs that: the list spelling of the same intent stops including new
        # seasons the moment the year ticks over, and nothing says so.
        if seasons_raw.endswith("+"):
            floor = seasons_raw[:-1].strip()
            if not floor.isdigit():
                raise ValueError("seasons: '2019+' means 2019 onwards — the part before the + must be a number")
            entry["seasons_from"] = int(floor)
        elif "+" in seasons_raw:
            raise ValueError("seasons: use either a list (2025,2026) or a floor (2019+), not both")
        else:
            try:
                entry["seasons"] = [int(s.strip()) for s in seasons_raw.split(",") if s.strip()]
            except ValueError:
                raise ValueError("seasons must be a comma-separated list of numbers, e.g. 2025,2026")
            # growth is what's refused, past what the stored entry (None for an add)
            # lists already: an unchanged Save of a list that's past the cap is a
            # no-op, as it is for every other field
            room = max(MAX_SEASONS, _season_count(stored))
            if len(entry["seasons"]) > room:
                raise ValueError(f"seasons: at most {room} numbers — for a show numbered "
                                 f"by year from some year on, '2019+' says all of them")

    min_duration_raw = (form.get("min_duration") or "").strip()
    if min_duration_raw:
        try:
            entry["min_duration"] = int(min_duration_raw)
        except ValueError:
            raise ValueError("min duration must be a whole number of seconds")
        # Config.load refuses a negative one (config._counting), and a form that
        # saved it would leave the fetch loop on the last config that loaded
        if entry["min_duration"] < 0:
            raise ValueError("min duration must be a whole number of seconds")

    # written only when on. Off is the default, so an explicit `false` in every
    # entry would be a line of config.yml saying nothing — and the form posts
    # nothing for an unchecked box, which is the same statement.
    if form.get("check_air_date"):
        entry["check_air_date"] = True
    if form.get("ignore_air_date"):
        entry["ignore_air_date"] = True
    if form.get("placeholder_numbering_veto"):
        entry["placeholder_numbering_veto"] = True

    entry["sources"] = sources
    return entry


# Python's mimetypes doesn't know .woff2, so Flask serves a self-hosted font as
# application/octet-stream. That contradicts the type="font/woff2" on the
# preload hint, and a browser answers a mismatch by discarding the preload and
# fetching the font a second time.
mimetypes.add_type("font/woff2", ".woff2")


# curly and straight quotes are the same character wearing different clothes,
# and the two catalogues disagree about which to use
_QUOTE_FOLD = str.maketrans({"\u2019": "'", "\u2018": "'", "\u201c": '"', "\u201d": '"'})


def _added_since(report: dict) -> set:
    """(platform, key) for the adds this scan can't have known about.

    An add older than the scan has been accounted for: the scan asked Sonarr
    what it had, and if it still put the row in `absent` then Sonarr doesn't
    have it — because somebody removed it again, or because the add named a
    different series. Either way, offering it is the truthful thing.

    An add *newer* than the scan is the one to hide, which is the whole reason
    this exists: the list is rebuilt weekly, so a show added on Monday sat on
    the worklist until the following Monday with a live Add button under it.

    Same second counts as after. A scan stamps its timestamp while building the
    report, so nothing can act on that report any earlier than it.
    """
    scanned = _parse(report.get("last_scan"))
    out = set()
    for row in manage_module.adds(report):
        at = _parse(row.get("at"))
        if scanned is None or at is None or at >= scanned:
            out.add((row.get("platform"), row.get("key")))
    return out


def _shown_season() -> int | None:
    """The season the pressed button's row showed, or None for one showing none.

    Every form on Manage shows that can write a `season:` posts it, empty where there is
    none, so a missing field is a page from before any did — which showed none.
    """
    return request.form.get("season", type=int)


def name_differs(shown: str | None, tvdb_title: str | None) -> bool:
    """Is TVDB's name for this show actually a different name, or just different casing?

    /manage shows the TVDB title only when it disagrees, because that is the one
    cheap check against a wrong match. But on the live catalogue 149 of 574
    addable rows disagree at all, and 123 of those disagree only in case: iview
    title-cases every word ("The Adventures Of Paddington") where TVDB uses
    sentence case ("The Adventures of Paddington"). Highlighting those buries
    the 26 that mean something.

    Case and quote style are folded. Punctuation is deliberately NOT folded: a
    dropped "!" is the one difference that matters, because iview's "Play On"
    (Australian sport) resolves to TVDB's "Play On!" (BBC, classical music)
    precisely because the matcher drops it. Normalising
    punctuation here would hide the row this highlight exists to catch.

    Either name that is not text is no name, and there is nothing to compare: it
    answers False, the answer for a row with no TVDB title. Both come off the
    stored scan (`tvdb_title`, and `looked_up` or the title as `shown`), which is
    hand-editable, and an int, a list, a mapping or a bool has no .translate():
    a bare 500 on /manage. manage.rows_in already takes a name that is not text
    off a row before this is asked; that is the reason it is not left to it
    alone, because a function that folds strings should not be one caller's
    guard away from an AttributeError.
    """
    if not isinstance(shown, str) or not isinstance(tvdb_title, str):
        return False
    if not shown or not tvdb_title:
        return False
    fold = lambda s: " ".join(s.translate(_QUOTE_FOLD).casefold().split())
    return fold(shown) != fold(tvdb_title)


def tvdb_url(tvdb_id) -> str | None:
    """TVDB's page for this series, or None for an id that isn't one.

    The dereferrer rather than `?tab=series&id=`, which is the form Sonarr's
    own UI uses. Both land identically for a live id; they differ on a dead
    one, and a dead one is a real path here rather than a hypothetical —
    resolutions are cached permanently ("a film does not become a series"), so
    a TVDB series a volunteer later merges or deletes leaves that id in
    .manage.json for good. /dereferrer/ 404s on it; the query form answers 200
    with TVDB's homepage, which is a dead link that looks alive. This codebase
    picks the honest failure (see manage.sourceable on offers nobody can take).

    Verified behaving this way on 2026-09-25; it is not documented as a stable
    contract, so a future break should be read as one.

    Refused rather than coerced, because .manage.json is hand-editable and
    addable() only asks that tvdb_id be truthy. Unlinked text for a garbage id
    is what the page showed before this; an href built from one would be a
    link. Falsy first, because int(0) is a perfectly good int and tvdb 0 is not
    a series.

    int() on its own is a parser and not a validator — it takes surrounding
    whitespace, a leading sign and PEP 515 underscores — so it would answer
    "1_23" with 123 and hand back a link to a series the row does not name.
    The id is printed beside that link, and this is the page whose whole point
    is the cheap wrong-match check, so a link and the identifier next to it
    naming two different series is the one failure worth refusing over. An id
    has to be its own text before it becomes an href.
    """
    if not tvdb_id:
        return None
    try:
        number = int(tvdb_id)
    except (TypeError, ValueError, OverflowError):
        # OverflowError is the one int() raises for a float infinity, which
        # .manage.json can hold: json.dumps writes the bare token Infinity and
        # json.loads reads it back. A float hashes, so it passed the reader's
        # check on what a row's tvdb_id may be, and int(nan) is a ValueError
        # where int(inf) is not.
        return None
    if str(tvdb_id) != str(number):
        return None
    return TVDB_SERIES_URL.format(tvdb_id=number)


def sonarr_series_url(base: str, slug: str | None) -> str | None:
    """A series' page in Sonarr, or None when there is no honest one to build.

    `base` is cfg.sonarr_web_url and only ever that — never cfg.sonarr_url,
    which is the container's address and may carry a proxy login (config.web_url
    has the whole argument). Unset it is "", so an install that never set the
    key gets no link anywhere, which is the shipped default.

    Sonarr v3 routes a series page by titleSlug; there is no /series/<id>. No
    slug, no link: the row's name renders as text rather than as a link that
    can only 404. Built here rather than concatenated in the template so there
    is one place that refuses, and so a slug off an external service can only
    ever produce a broken path under an already-validated http(s) prefix.
    """
    if not base or not slug:
        return None
    return f"{base}/series/{slug}"


# Which rail link is the page being drawn, by endpoint — the whole of what the
# nav's aria-current needs, and the one thing it cannot work out for itself.
#
# Here rather than in base.html because a template can only test endpoint names,
# and a name that is not an endpoint tests false forever. The rail carried
# `new_series_form` — a spelling no route in this file has ever had — so
# "Tracked series" went unmarked on every /series/<id> the discover page sends
# anybody to, silently and for as long as nobody looked. test_nav.py asserts
# both directions of this map against app.url_map, which is the only way that
# class of typo is ever caught.
#
# The POST handlers are in here for the reason the bug report was filed: a
# refused save re-renders its own page rather than redirecting (_render_settings,
# _render_form), so a validation error used to take the mark off the page the
# reader was still sitting on. Both error pages extend base.html too —
# config_refused.html and sonarr_down.html draw the rail under whichever
# endpoint raised — so a POST that never renders a page of its own still needs
# an answer here.
#
# None means "this endpoint draws no rail, and that is deliberate". Every
# endpoint has to say one or the other: the test refuses a map that has fallen
# behind app.url_map, so a route added later can't quietly join the ones that
# mark nothing.
_NAV_PAGE: dict[str, str | None] = {
    "index": "index",
    "run_every": "index",
    "run_picked": "index",
    "run_now": "index",
    "fetch_now": "index",
    "add_series_form": "index",
    "save_series": "index",
    "edit_series_form": "index",
    "save_series_edit": "index",
    "manage": "manage",
    "manage_rows": "manage",
    "manage_add": "manage",
    # posted from /discover as well as from /manage (see its `back` field). It
    # redirects either way, so this only decides the rail on the two error
    # pages, and naming the action's own page there is near enough.
    "manage_add_source": "manage",
    "recon_moved": "manage",
    "recon_add_moved": "manage",
    "recon_source_moved": "manage",
    "discover": "discover",
    "activity": "activity",
    "grab": "grab",
    "grab_look": "grab",
    "grab_queue": "grab",
    "grab_forget": "grab",
    # the download queue's two buttons, on the grab page's Downloads section.
    # Each redirects; a refused one re-renders that page, so it's marked there
    "grab_cancel": "grab",
    "grab_forgive": "grab",
    "settings": "settings",
    "save_settings": "settings",
    "save_sonarr_address": "settings",
    "save_scan_settings": "settings",
    "save_check_settings": "settings",
    "save_queue_settings": "settings",
    "save_fallback_settings": "settings",
    "save_split_settings": "settings",
    "split_page": "split",
    "split_series_page": "split",
    "split_approve": "split",
    "split_withdraw": "split",
    "split_propose": "split",
    "split_rule": "split",
    "split_ignore": "split",
    "split_restore": "split",
    "split_put_back": "split",
    "split_carry_on": "split",
    "save_verify_settings": "settings",
    "plex_sign_in": "settings",
    "plex_signed_in": "settings",
    "plex_sign_out": "settings",
    "save_bazarr_settings": "settings",
    "save_vision_settings": "settings",
    "verify_page": "verify",
    "verify_series_page": "verify",
    "verify_open": "verify",
    "verify_check_picked": "verify",
    "verify_check": "verify",
    "verify_stop": "verify",
    "verify_reimport": "verify",
    "verify_dismiss": "verify",
    "verify_unsub": "verify",
    "verify_split": "verify",
    # an image: the one page it can produce is a 404
    "verify_picture": None,
    # an image: the one page it can produce is a 404
    "split_frame": None,
    "fallback_page": "fallback",
    "fallback_run": "fallback",
    # JSON, polled from the index page by the download banner's tick. The one
    # page it can produce is a ConfigRefused from _read_config, which the
    # poller reads and nobody sees.
    "progress_json": None,
    "healthz": None,
    # Flask's own, for reefarr/web/static.
    "static": None,
}


# What a pasted 10 address went without, by sources.login_wanted's word for it.
_TENPLAY_LOGIN = {
    "unset": "10 needs a login: set one on Settings",
    "off": "10 needs a login: set manual_grab.tenplay_login: true in config.yml",
    "both": "10 needs a login: set one on Settings, and manual_grab.tenplay_login: true in config.yml",
    "address": "10's login goes only to an episode's plain https address, with nothing after its id",
}

# grab_url and _HANDLE, what a pasted address has to be and the only shape a
# video id or an extractor name may take, are imported from manualgrab at the
# top of this module — see there for the reasoning behind each.


def _handle(value, fallback: str = "") -> str:
    """One id-or-name off a form, or the fallback if it isn't one."""
    text = str(value if value is not None else "").strip()
    return text if _HANDLE.match(text) else fallback


def _length(seconds) -> str:
    """A duration as a person reads one. Unknown stays unknown rather than 0:00,
    because a video yt-dlp couldn't measure and a zero-length one are not the
    same thing to somebody deciding whether this is the right video."""
    try:
        total = int(seconds)
    except (TypeError, ValueError):
        return "unknown"
    if total <= 0:
        return "unknown"
    return f"{total // 60}m {total % 60:02d}s"


def _posted(compact) -> str:
    """yt-dlp's YYYYMMDD upload date as a date, or "" for anything else."""
    text = str(compact or "")
    if len(text) != 8 or not text.isdigit():
        return ""
    return f"{text[:4]}-{text[4:6]}-{text[6:]}"


def create_app(config_path: str) -> Flask:
    app = Flask(__name__)
    # the verification page's links to Plex, for the account signed in from Settings or in .env;
    # made at the first draw, from the credentials file's place in config.yml
    plex_links = None
    # the whole body, urlencoded or multipart, and a 413 before any field is read.
    # MAX_FORM_MEMORY_SIZE would not do: werkzeug holds a multipart body to it one field
    # at a time, and a urlencoded one only against a Content-Length
    app.config["MAX_CONTENT_LENGTH"] = MAX_FORM_BYTES
    # the names a proxy serves this under; none set, and a request's Host is not checked
    # what a route says to the page it redirects to, which no link can (banners.py)
    banners = app.extensions["reefarr_banners"] = banners_mod.Banners()
    known_as = sameorigin.names(os.environ.get(sameorigin.HOSTS_VAR))

    @app.before_request
    def _refuse_what_another_site_sent():
        # first, so nothing is read of a request that is refused. Every method that isn't a
        # read, so a route added later is covered by being one
        if sameorigin.host_refused(request.host, known_as):
            log.warning("refused a request for a host this isn't known by; %s lists the ones it is",
                        sameorigin.HOSTS_VAR)
            abort(403, f"This server isn't known by that name. Add it to {sameorigin.HOSTS_VAR}.")
        if (request.method not in ("GET", "HEAD", "OPTIONS")
                and sameorigin.sent_from_elsewhere(request.headers, request.host, known_as)):
            log.warning("refused a %s to %s sent from another site", request.method, request.endpoint)
            abort(403, "Not changed: sent from another site. If this is a proxy's address for Reefarr, "
                       f"add its name to {sameorigin.HOSTS_VAR}.")

    @app.before_request
    def _refuse_a_post_that_does_not_say_how_long_it_is():
        # A chunked body has no Content-Length to hold to MAX_CONTENT_LENGTH, so werkzeug
        # cuts it off at 128 KB instead of refusing it, and the form is saved short (4 MB
        # in, a 128 KB note on disk). A browser always sends a length with a form, and the
        # page's own fetch() calls are GETs, so nothing real is refused.
        if request.method == "POST" and request.content_length is None:
            abort(411)

    app.jinja_env.filters.update(ago=ago, until=until, local=local, gigabytes=_gigabytes, cap=_cap, sentence=_sentence,
                                 standing=standing, took=took,
                                 counted=lambda n: n if n <= RAIL_COUNT_MAX else f"{RAIL_COUNT_MAX}+")
    app.jinja_env.globals.update(name_differs=name_differs,
                                 platform_name=catalogues.platform_name,
                                 tvdb_url=tvdb_url, sonarr_series_url=sonarr_series_url)

    @app.context_processor
    def _shell_state() -> dict:
        """Is anything running, and when is the next run — for every page.

        Those two facts answer "is this thing alive", and the shell puts them in
        the same place on every page rather than only on the index, so every
        template needs them. A context processor is the one place to say that
        once; the alternative was five routes each remembering to pass the same
        two values.

        Both are small file reads, and both are allowed to fail: a broken
        config.yml has to render a page that says so, not a 500.

        A config.yml that can't be read is also the one that says where both
        files are, so it isn't known whether the loop has checked in, and the
        strip says that instead. As "hasn't checked in yet" it sat above
        config_refused.html saying a loop that's already running carries on.

        The download queue is the third fact, shell_downloads, None when there
        is no queue or nothing in it (_strip_downloads). Over a config.yml that
        can't be read it comes from _DOWNLOADS_FILE, because the queue's
        children carry on under the loop's last good config and a strip that
        stopped saying so would be wrong about the one thing it's for. Read on
        its own guard, so the queue can never cost the strip what it said
        before the queue existed.

        The rail's counts (_rail_counts) ride along, since they need the same
        config. Over a config.yml that can't be read there are none: the files
        they come from are named in it.
        """
        try:
            cfg = _read_config(config_path)
            return {"shell_progress": _live_progress(cfg),
                    "shell_schedule": _schedule(cfg), "shell_unknown": False,
                    "shell_downloads": _shell_downloads(cfg),
                    # worked out only by a page that draws the rail (_WhenLooked)
                    "rail_counts": _WhenLooked(lambda: _rail_counts(cfg))}
        except ConfigRefused:
            return {"shell_progress": None, "shell_schedule": None, "shell_unknown": True,
                    "shell_downloads": _shell_downloads(None), "rail_counts": {}}
        except Exception:
            return {"shell_progress": None, "shell_schedule": None, "shell_unknown": False,
                    "shell_downloads": None, "rail_counts": {}}

    @app.context_processor
    def _nav_state() -> dict:
        """Which rail link to mark as the page being drawn. See _NAV_PAGE.

        A context processor rather than an argument to every render_template:
        the rail is on every page, including the two error pages no route calls
        render_template for at all.
        """
        return {"nav_page": _NAV_PAGE.get(request.endpoint)}

    @app.errorhandler(404)
    def not_found(exc):
        """An address with nothing behind it, in the app's own page and still a 404:
        a path no route has, or a route that found no such series."""
        return render_template("not_found.html"), 404

    @app.errorhandler(ConfigRefused)
    def config_refused(exc):
        """config.yml as it stands can't be used: what's wrong with it, and
        that the fetch loop goes on with the last one it could. Or, where it
        reads and can't be edited, that everything that only reads goes on. Or
        where only an add is refused, that edits go on too.

        Except to /progress.json, the one JSON endpoint: the banner's poller
        parses whatever comes back, and the page was being handed as its body,
        so the banner stopped moving while the page drew a good explanation.
        It gets JSON in the same 500, with a state the poller reads as not
        running, so a stale "Downloading now" is cleared rather than frozen."""
        if request.endpoint == "progress_json":
            return jsonify({"state": "refused", "said": str(exc)}), 500
        return render_template("config_refused.html", said=str(exc),
                               writes_only=isinstance(exc, ConfigUnwritable),
                               adding_only=isinstance(exc, ConfigNotAddable)), 500

    @app.errorhandler(SonarrDown)
    def sonarr_down(exc):
        """Any page that needs Sonarr, when Sonarr didn't answer: the problem
        and what to check, not a 500. Every route asks Sonarr before it writes
        anything, so a form or a button that lands here has changed nothing,
        and the page says that too."""
        return render_template("sonarr_down.html", failed=_sonarr_failed(exc.cause),
                               posted=request.method == "POST"), 502

    @app.get("/")
    def index():
        cfg, sonarr = _load(config_path)
        status = StatusStore(cfg.status_cache)
        queued = {r["tvdb_id"]: r for r in runrequest.pending(cfg.request_file)}
        # once for the whole page, like the library below: every row asks it
        # the same question about a different episode (_queue_overlay)
        view = _read_queue(cfg, downloads.utcnow())
        # what manual grabs did, once for the page (_manual_overlay)
        grabbed = manualgrab.outcomes(cfg.manual_file)
        try:
            # One library fetch and one round of overlapping episode reads for
            # the whole page. Each row needs Sonarr's record for its series and
            # a count of what is missing from it, and asking per row meant two
            # requests a row — forty of which were the entire library, fetched
            # forty times to answer forty questions about the same copy of it.
            # The page took 5.8 seconds on a real instance. Both halves
            # are in sonarr.py: the library is cached for the process (sonarr._LIBRARIES), and these
            # overlap eight at a time.
            library = {s.get("tvdbId"): s for s in sonarr.all_series()}
            counts = sonarr.progress_many(
                [(library[spec.tvdb_id]["id"], spec.seasons, spec.seasons_from, spec.ignore_air_date,
                  has_ended(library[spec.tvdb_id]))
                 for spec in cfg.series if (library.get(spec.tvdb_id) or {}).get("id")])
            series = [_series_row(spec, sonarr, status, queued.get(spec.tvdb_id), counts,
                                  view=view, grabbed=grabbed)
                      for spec in cfg.series]
            sonarr_down = None
        except SonarrDown as exc:
            # the list is config.yml's and each row's status is the last run's,
            # so the page still answers "did tonight's episodes land" without
            # Sonarr. Only the titles and the counts are missing, and it says so
            series = [_series_row(spec, None, status, queued.get(spec.tvdb_id), view=view,
                                  grabbed=grabbed)
                      for spec in cfg.series]
            sonarr_down = _sonarr_failed(exc.cause)
        now = dt.datetime.now(dt.timezone.utc)
        schedule = _schedule(cfg)
        # a row a cycle never reached says how old it is (_stale), since the
        # page has no column of run times: every series runs in the same
        # minute of a cycle, and this is the one that didn't
        for s in series:
            s["stale"] = _stale(s.get("state"), (schedule or {}).get("interval"), now)
        # the rows that want somebody first, then alphabetical (_attention), or
        # the column a head was pressed for (_tracked_sorted)
        series, sort, direction = _tracked_sorted(series, request.args.get("sort"),
                                                  request.args.get("dir"))
        held = history.load(history.path_for(cfg))
        overview = _overview(series, held, now)
        # each row's fortnight of downloads, for its strip (_days)
        days = _days(held, now)
        for s in series:
            s["days"] = _strip_of(days, s["tvdb_id"])

        # The "queued" banner is driven by a query parameter, which means it
        # survives every reload of that URL and goes on claiming a run is
        # waiting long after the loop picked it up. So it is checked against the
        # file before being shown: still pending, still true. Everything else in
        # that row of banners describes a write that already happened and is
        # true whenever it is read.
        asked = request.args.get("queued")
        if asked and not any(r["title"] == asked for r in queued.values()):
            asked = None

        # Run now on a series Sonarr has no record of, which queued nothing
        # (run_now). Read as a number, so all the address can put on the page
        # is a number, and drawn only while that series' row says the same.
        # Once Sonarr has it, or its tvdb_id is corrected, a reload drops it, the
        # way a request the loop has taken drops the queued banner. With Sonarr
        # down no row knows (in_sonarr is None), and nothing is said.
        absent = request.args.get("absent", type=int)
        if not any(s["tvdb_id"] == absent and s["in_sonarr"] is False for s in series):
            absent = None

        # The strip's Run now for every series (run_every): whether one is
        # waiting for the loop, and whether a cycle is going, which is when the
        # button can't be pressed. Its banners are a query parameter like
        # `queued` above, held to the files the same way: "asked" only while
        # the ask is still waiting, "running" only while the cycle still is.
        every_asked = runrequest.every_asked(cfg.request_file)
        cycle_running = _cycle_running(schedule)
        every = request.args.get("every")
        if not ((every == "asked" and every_asked is not None)
                or (every == "running" and cycle_running)):
            every = None

        # Run now for the ticked rows (run_picked): how many were queued and how
        # many Sonarr had no record of. Numbers, and no more than the page has
        # rows, so all the address can put here is a count that could be true.
        # "Queued" is said while a series' note is still waiting, like `queued`;
        # nothing queued is said as it stands, since it describes no note.
        picked = request.args.get("picked", type=int)
        unknown = request.args.get("unknown", type=int)
        if unknown is not None and not 0 < unknown <= len(series):
            unknown = None
        if picked is not None and not (picked == 0 or (0 < picked <= len(series) and queued)):
            picked = None

        said = banners.read(request.args)
        return render_template(
            "index.html",
            series=series,
            overview=overview,
            # what the last full cycle's staging sweep couldn't get Sonarr to take
            stuck_in_staging=status.staging(),
            # torrents qBittorrent still has long after somebody should have removed them
            leftovers=_leftover_note(cfg, now),
            progress=_live_progress(cfg),
            schedule=schedule,
            sonarr_down=sonarr_down,
            added=said.get("added"),
            edited=said.get("edited"),
            already=said.get("already"),
            queued=asked,
            absent=absent,
            every=every,
            every_asked=every_asked,
            cycle_running=cycle_running,
            picked=picked,
            unknown=unknown,
            heads=_tracked_heads(sort, direction),
        )

    @app.post("/run")
    def run_every():
        """Run now for every series, from the tracked-series page's strip: the
        fetch loop's next cycle, started now (runrequest.request_every, and
        __main__._wait for the loop's side). Asked again before the loop has
        taken it, it is still one ask.

        Nothing is asked while the strip can see a whole cycle going: that cycle
        is the run of every series this would ask for, and an ask left now would
        start a second sweep the moment the first ends. The page says so and
        says what to press instead (a row's Run now, which the cycle takes
        between its series). A run of one series in the wait is not a cycle, and
        the ask is left for the wait to take once it is done.

        Sonarr isn't asked anything: the cycle asks it about every series
        itself, and says what it finds."""
        cfg = _read_config(config_path)
        if not cfg.series:
            return redirect(url_for("index"))
        if _cycle_running(_schedule(cfg)):
            return redirect(url_for("index", every="running"))
        runrequest.request_every(cfg.request_file)
        return redirect(url_for("index", every="asked"))

    @app.post("/run/selected")
    def run_picked():
        """Run now for the rows ticked on the tracked-series page: a note for
        each series, written in one go (runrequest.request_many), which the loop
        runs in its wait one after another, as it would the same rows' buttons
        pressed in turn. A cycle going takes them between its series. Unlike the
        strip's Run now this doesn't move the schedule: it is the rows' button,
        pressed for several rows.

        The ticks are form fields, so each is held to a tvdb id as str() spells
        one (_id_text) of a series in config.yml, once each: nothing else
        reaches the file, and there can be no more of them than config.yml
        has series. Sonarr is asked for its library once, for the titles the
        rows say and to leave out a series it has no record of, which run_now
        refuses for the same reason; how many were left out goes back to the
        page. Sonarr not answering is the Sonarr-down page, before anything is
        written."""
        cfg, sonarr = _load(config_path)
        configured = {spec.tvdb_id for spec in cfg.series}
        ticked = []
        for value in request.form.getlist("tvdb_id"):
            tvdb_id = _id_text(value)
            if tvdb_id in configured and tvdb_id not in ticked:
                ticked.append(tvdb_id)
        if not ticked:
            return redirect(url_for("index", picked=0))
        library = {s.get("tvdbId"): s for s in sonarr.all_series()}
        picked = [(tvdb_id, _title_of(library.get(tvdb_id), tvdb_id))
                  for tvdb_id in ticked if tvdb_id in library]
        runrequest.request_many(cfg.request_file, picked)
        return redirect(url_for("index", picked=len(picked),
                                unknown=(len(ticked) - len(picked)) or None))

    @app.post("/run/<int:tvdb_id>")
    def run_now(tvdb_id):
        """Ask the fetch loop to do this one now.

        All this can do is leave a note — the two run in separate containers and
        this one has no staging mount, deliberately (see docker-compose.yml). So
        there's nothing to wait on and nothing to report back beyond "asked".

        No note for a series Sonarr has no record of. The loop only skips one as
        not in Sonarr, and tvdb_id 0, config.example.yml's placeholder, isn't a
        key the request file keeps at all (statefile.id_key), so the note would
        be a request nothing runs. The index says what is wrong instead
        (`absent` there). Sonarr not answering is SonarrDown, from _Guarded, and
        the Sonarr-down page, before anything is written.
        """
        cfg, sonarr = _load(config_path)
        if not any(spec.tvdb_id == tvdb_id for spec in cfg.series):
            abort(404)  # nothing to run: a run only ever covers what's in config.yml
        series = sonarr.series_by_tvdb(tvdb_id)
        if series is None:
            return redirect(url_for("index", absent=tvdb_id))
        title = series["title"]
        runrequest.request(cfg.request_file, tvdb_id, title)
        return redirect(url_for("index", queued=title))

    @app.post("/run/<int:tvdb_id>/<int:season>/<int:number>")
    def fetch_now(tvdb_id, season, number):
        """Fetch this now: ask the fetch loop to try one episode of one series, now.

        The same note as Run now (runrequest), naming the episode, so the loop plans
        the series with that episode alone wanted and writes over that episode's
        row only. It is the per-episode "Search" the tracked-series page didn't
        have, inside the seam it already has: no Sonarr integration, and nothing
        downloads but what the matching would take on a run of the series (the
        Torznab shim it stands in for was declined, README "Prior art").
        The same refusals as run_now, for the same reasons.
        """
        cfg, sonarr = _load(config_path)
        if not any(spec.tvdb_id == tvdb_id for spec in cfg.series):
            abort(404)
        series = sonarr.series_by_tvdb(tvdb_id)
        if series is None:
            return redirect(url_for("index", absent=tvdb_id))
        title = series["title"]
        runrequest.request(cfg.request_file, tvdb_id, title, episode=(season, number))
        return redirect(url_for("index", queued=f"{title} S{season:02d}E{number:02d}"))

    @app.get("/healthz")
    def healthz():
        """Docker's health check (health.py): that this process answers, and nothing more.
        It reads neither config.yml nor Sonarr, because a broken config or Sonarr down is
        something every page says on screen, not a web container that needs looking at."""
        return "ok", 200, {"Content-Type": "text/plain; charset=utf-8",
                           "Cache-Control": "no-store"}

    @app.get("/progress.json")
    def progress_json():
        """Polled by the page so the download banner can move without a reload,
        which would collapse every open <details> on the way past.

        The download queue rides along as `downloads`, the strip's own
        _strip_downloads, and only when the queue has something in it: with
        the queue off or empty this is exactly the answer it always was. Its
        titles go out as JSON strings and the tick escapes every one of them
        before it draws; its percent has been held to 0..100 or null here, so
        the tick is never handed anything else to put in a style attribute.
        """
        cfg = _read_config(config_path)
        payload = _live_progress(cfg) or {"state": "idle"}
        queue = _shell_downloads(cfg)
        if queue is not None:
            payload = {**payload, "downloads": queue}
        finished = _finished(cfg) if payload.get("state") == "idle" else None
        if finished is not None:
            payload = {**payload, "finished": finished}
        return jsonify(payload)

    @app.get("/recon")
    def recon_moved():
        """/manage was /recon until this build, and bookmarks are the whole
        reason this is here.

        The query string is handed on as it arrived rather than rebuilt through
        url_for(**request.args): a saved link can carry an argument twice, or
        one this build doesn't read, and url_for would keep the first of each
        and drop the rest — which for a bookmarked search *and* sort is the
        half somebody saved it for.

        302, not 301. A permanent redirect is cached by the browser for good,
        and the rollback for this rename puts /recon back and takes /manage
        away — which would leave the bookmark on a 404 no reload could clear.

        The endpoint is recon_moved, not recon: nothing should be able to
        url_for("recon") any more, and a BuildError is the right answer if
        something tries.
        """
        query = request.query_string.decode()
        return redirect(f"{url_for('manage')}?{query}" if query else url_for("manage"))

    @app.get("/manage")
    def manage():
        """What the last catalogue scan found. Read-only, and does not rescan.

        Deliberately shows the stored report rather than running a scan on page
        load: a scan walks a whole catalogue, and a page that did that on every
        refresh would be a way to hammer ABC by holding down F5. The fetch loop
        runs it weekly; `reefarr scan` runs it on demand.
        """
        cfg = _read_config(config_path)
        # a season read off a title is believed only while manage.read_seasons
        # is on, including in a report stored before it was switched off
        report = manage_module.believed(manage_module.read_state(cfg.manage.state_file),
                                        cfg.manage.read_seasons)
        absent = manage_module.rows_in(report, "absent")

        # Somewhere to fetch what Sonarr already has — a second source for a
        # tracked series, or the first for one nothing fetches. Worked out
        # against Sonarr and config.yml as they stand, not stored; see
        # manage.sourceable. Allowed to fail: /manage rendered without Sonarr
        # before this section existed and still has to.
        sonarr = Sonarr(cfg.sonarr_url, cfg.sonarr_api_key)
        try:
            library = {s.get("tvdbId"): s for s in sonarr.all_series() if s.get("tvdbId")}
            sonarr_down = None
        except Exception as exc:
            # the page says so rather than just losing the two sections below.
            # Sonarr went down mid-session once while this was being built, and
            # an empty "Track shows from Sonarr" is indistinguishable from
            # having nothing left to do. How it failed and what to check,
            # the way the page that sends people here says it.
            library, sonarr_down = {}, _sonarr_failed(exc)
        sourceable = manage_module.sourceable(report, library,
                                              manage_module.tracked_sources(cfg))

        # what the fetch loop last worked out about quality cutoffs, and when.
        # Read whatever is there, however old: the page says the age beside the
        # column, and an absent cache is a column of em dashes (cutoffcache.py)
        cutoff = cutoffcache.read(cfg.cutoff_cache)

        unsourced = [r for r in sourceable if not r["tracked"]]
        if not sonarr_down:
            try:
                unsourced = _with_sonarr_load(unsourced, library, sonarr, cutoff)
            except Exception:
                # the counts are a bonus on top of a list that's useful without
                # them — a slow or flaky Sonarr shouldn't take the whole
                # section down over it.
                pass

        # The add-from-sources worklist, in the order it is drawn and marked
        # with what arrived since the last scan (_worklist). Filtered against
        # the library, so it needs Sonarr's answer above — with Sonarr down
        # nothing is taken off, which is what the note at the top of the page is
        # for.
        rows = _worklist(report, library)
        # kept before the query: the headline counts the worklist, and a match
        # count in its place would read as the whole of it
        addable_all = len(rows)
        arrivals_total = sum(1 for r in rows if r["is_new"])

        q = (request.args.get("q") or "").strip()
        sort = request.args.get("sort") or ""            # the Sonarr table
        order = request.args.get("dir") or ""            # ...and its direction
        page = request.args.get("page", type=int) or 1   # the add-from-sources table
        # filter -> slice, and in that order: filtering the whole corpus before
        # anything is sliced off it is what makes a search reach a row that
        # would otherwise be on page six
        listed = _matching(rows, q)
        addable_total = len(listed)
        listed, page, pages = _page_of(listed, page, ADDABLE_PAGE_SIZE)
        unsourced, sort, order = _sorted(unsourced, sort, order)

        unresolved = [r for r in absent if not r.get("tvdb_id")
                      and not r.get("kind") and not r.get("why")]

        # url_for drops a None, so every default stays out of the query string
        # and the canonical /manage never accumulates one. These four are what
        # every control on the page carries forward: sorting one table must not
        # move the other's page or throw away the search, and paging must not
        # throw away the sort.
        q_arg = q or None
        sort_arg = None if sort == _DEFAULT_SORT else sort
        dir_arg = None if order == _SORTS[sort][1] else order
        page_arg = None if page == 1 else page
        sorts = []
        for key, (label, natural, _) in _SORTS.items():
            active = key == sort
            # pressing the sorted column reverses it; pressing any other one
            # starts it at its own natural direction
            nxt = ("asc" if order == "desc" else "desc") if active else natural
            sorts.append({
                "key": key, "label": label,
                "aria": {"asc": "ascending", "desc": "descending"}[order] if active else "",
                # ?open= for the server and #tracked for the browser: the
                # region has to render open, and the reader has to land on the
                # table rather than at the top of the page. Neither does the
                # other's half — a fragment never reaches the server, and an
                # open region below the fold is still off screen — and the
                # sort can't stand in for either, because pressing the sorted
                # column a third time is the table's default again and so
                # carries nothing at all.
                "href": url_for("manage", q=q_arg, page=page_arg,
                                sort=None if key == _DEFAULT_SORT else key,
                                dir=None if nxt == natural else nxt,
                                open="tracked", _anchor="tracked"),
            })

        said = banners.read(request.args)
        return render_template(
            "manage.html",
            report=report,
            # the summary table's cells, each as far as the stored scan can be
            # read: the template draws them and must not be left to trust the
            # file (manage.counts_in, series_in, first_seen_in, scanned_at)
            counts=manage_module.counts_in(report),
            sonarr_series=manage_module.series_in(report),
            first_seen=manage_module.first_seen_in(report),
            last_scan=manage_module.scanned_at(report),
            settings=cfg.manage,
            # ...and its interval as the file states it: the empty state says
            # "runs every N days", and N through int() is 0 for the half-day
            # this app now lets a form set
            scan_interval=_whole(cfg.manage.interval_days),
            # one page of the add-from-sources table, and where in it the
            # reader is. Nothing is held back: every row is on some page.
            listed=listed,
            page=page,
            pages=pages,
            # the Sonarr table's sort as it was actually applied, one entry per
            # column: the header, where pressing it goes, and whether it is the
            # sorted one. The sort itself isn't handed over separately — the
            # template has no use for a key it can't render.
            sorts=sorts,
            q_arg=q_arg,
            sort_arg=sort_arg,
            dir_arg=dir_arg,
            page_arg=page_arg,
            # whether this request is about the collapsible region, and so
            # whether it renders open. Every control inside it carries its id,
            # because they are all whole-page navigations and a <details> with
            # no `open` comes back closed — so the region's own sort headers
            # were hiding the table they had just re-sorted, and its Fetch
            # button hid the list it was meant to be working down.
            open_region=_region_arg(request.args.get("open")),
            # The only Sonarr address anything here renders, and it is never
            # derived from cfg.sonarr_url — which is the container's address,
            # may carry a proxy login, and must never reach a template. See
            # config.web_url; a test asserts the absence.
            sonarr_web_url=cfg.sonarr_web_url,
            sonarr_web_refused=cfg.sonarr_web_url_refused,
            # when the fetch loop last worked out the cutoff counts, or None for
            # never — the Cutoff Unmet column's age, said once above the table
            cutoff_at=cutoff.get("at"),
            # how many of the worklist match the filter, and how many there are
            # altogether — the first for the line under the filter, the second
            # for the heading, which counts the whole of it
            addable_total=addable_total,
            addable_all=addable_all,
            q=q,
            # ...and how many of them arrived since the last scan, for the scan
            # table at the top of the page. The rows themselves are in the one
            # list below, each carrying its own pill.
            arrivals_total=arrivals_total,
            # the two halves read as different sentences, so the page says them
            # separately rather than with a conditional clause per row
            alternates=[r for r in sourceable if r["tracked"]],
            unsourced=unsourced,
            sonarr_down=sonarr_down,
            # What the scan has wired up by itself, when it is allowed to. The
            # one thing in this project that writes with nobody watching, so the
            # page keeps a list of it. The hand-driven adds had a list too and no
            # longer do: a show that is tracked says so by being tracked, and
            # most of what was in that log had been added by mistake and deleted
            # again — a history of undone things, kept where the state is.
            sourced_log=manage_module.sourced_log(report),
            unresolved_total=len(unresolved),
            max_auto_sources=manage_module.MAX_AUTO_SOURCES,
            # what the series form edits, and so the ceiling both the button
            # and auto_source stop at (manage.sourceable)
            max_sources=MAX_SOURCES,
            added=said.get("added"),
            tvdb=said.get("tvdb", type=int),
            wired=said.get("wired"),
            unwired=said.get("unwired"),
            entry=said.get("entry"),
            sourced=said.get("sourced"),
            series_title=said.get("series_title"),
            also=said.get("also"),
            # the season a source button just wrote, read off the collection's title
            season=said.get("season", type=int),
            problem=said.get("problem"),
        )

    @app.get("/manage/rows")
    def manage_rows():
        """The add-from-sources list on its own, for the filter that runs as you
        type. The same fragment the page embeds (_addable.html), not JSON.

        The filter has to be the server's: the list is paged, so most of it is
        not in the page being looked at, and a filter over the rendered rows
        would only ever search the hundred on screen. Which means a request per
        few keystrokes — so this route is the cheap half of /manage and nothing
        else. No cutoff cache, no per-series counts, no sourceable pass: the
        report off disk, one library fetch, and arithmetic.

        Sonarr is asked for the library because the worklist is filtered against
        it, and a failure is survived the same way the page survives it — with
        nothing taken off the list. A filter that 500ed because Sonarr was
        restarting would be a worse answer than a slightly longer list.

        Read-only, like the page. There is no API here and nothing is cached
        between requests: this is the same work /manage does, minus what the
        rest of the page needed.
        """
        cfg = _read_config(config_path)
        report = manage_module.believed(manage_module.read_state(cfg.manage.state_file),
                                        cfg.manage.read_seasons)
        sonarr = Sonarr(cfg.sonarr_url, cfg.sonarr_api_key)
        try:
            library = {s.get("tvdbId"): s for s in sonarr.all_series() if s.get("tvdbId")}
        except Exception:
            library = {}
        q = (request.args.get("q") or "").strip()
        page = request.args.get("page", type=int) or 1
        listed = _matching(_worklist(report, library), q)
        total = len(listed)
        listed, page, pages = _page_of(listed, page, ADDABLE_PAGE_SIZE)
        return render_template(
            "_addable.html",
            listed=listed,
            page=page,
            pages=pages,
            q=q,
            addable_total=total,
            # the pager's links are ordinary navigations to the page, so they
            # carry what the page carries — and this route serves no page, so a
            # link back to itself would answer with a fragment in a bare window
            q_arg=q or None,
            # Checked against the same whitelists the page uses rather than
            # echoed: these go into every pager link this fragment draws, and a
            # route that reflected whatever arrived would turn a 12-byte
            # parameter into one on a hundred hrefs. The page ignores a sort it
            # doesn't offer anyway, so passing it on would also be a lie about
            # where those links lead.
            sort_arg=(request.args.get("sort")
                      if request.args.get("sort") in _SORTS and
                      request.args.get("sort") != _DEFAULT_SORT else None),
            dir_arg=request.args.get("dir") if request.args.get("dir") in ("asc", "desc") else None,
            # ...and every row's Add button carries the page it was pressed on,
            # so the redirect after it comes back to the same hundred rows
            page_arg=None if page == 1 else page,
            # the empty state distinguishes "nothing matches" from "nothing has
            # been looked up yet", and that second one needs the same count the
            # page has
            unresolved_total=sum(1 for r in manage_module.rows_in(report, "absent")
                                 if not r.get("tvdb_id") and not r.get("kind")
                                 and not r.get("why")),
        )

    @app.post("/manage/add")
    def manage_add():
        """Add one show the scan found, by hand.

        The only way a series gets into Sonarr from here. There was a timer that
        did it too (`auto_add`, see manage.auto_source for what became of it), and
        this route sharing its code path was the point — but the timer is gone,
        so what is left is one path with one caller and a person behind it.

        It still refuses everything ambiguous, and says why. The bar didn't drop
        when the timer went away: the page named a specific series next to the
        button, and that is the series that has to come back.
        """
        cfg, sonarr = _load(config_path)
        platform = (request.form.get("platform") or "").strip()
        key = (request.form.get("key") or "").strip()
        # where the reader was standing when they pressed. Handed back by
        # every redirect below, refusals included — a refusal is the case that
        # most wants the row still on screen under the sentence explaining it.
        state = _page_state(request.form)
        report = manage_module.read_state(cfg.manage.state_file)
        row = next(
            (r for r in manage_module.rows_in(report, "absent")
             + manage_module.rows_in(report, "arrivals")
             if r.get("platform") == platform and r.get("key") == key),
            None,
        )
        if row is None:
            abort(404)

        # The button said which season it would write, or that it would write
        # none, and the stored scan can have re-read a renamed collection since
        # the page was drawn. Same refusal as /manage/source's, and against the
        # stored scan for the same reason that route compares against it: the
        # season add_to_sonarr reads off the title is *meant* to be new to a
        # row stored without one (a report written before seasons were read,
        # whose row still shows the collection's "(Season 2)" title on screen),
        # so the title can't tell a rename apart from that. The stored season
        # can. With reading off there is none to compare: manage.believed
        # withdraws every answer a read gave, so the page showed no season on
        # any of these rows and the button posts none.
        stored = manage_module._season_of(row.get("season")) if cfg.manage.read_seasons else None
        if _shown_season() != stored:
            return redirect(url_for("manage", **banners.seal(problem=manage_module._season_moved(
                _shown_season(), stored, cfg.manage.read_seasons)), **state))

        # A config.yml ruamel won't load (a key written twice) reads fine above,
        # and so does one it can't write this series into as YAML, which is the
        # file as it stands or the entry appended to it (check_editable). The
        # write that finds either comes after the add, which can't be taken back:
        # a series in Sonarr fetching from nothing, and the season read off its
        # title gone with the redirect. The series form refuses such a file before
        # it does anything (add_series_form), and so does this.
        try:
            check_editable(config_path, adding=True)
        except NotYaml as exc:
            return redirect(url_for("manage", **banners.seal(problem=_refusal(
                exc, "the series could not be given its sources: entry and was not added",
                "add it again")), **state))

        # with the config path, the add also writes the `sources:` entry for
        # the platform this row came off — choosing the show on this page is
        # choosing the source, so there is nothing left to ask for. See
        # manage.wire_source.
        #
        # The season listed is the one the page showed beside the button. The
        # guard above has already made the stored scan agree with it, so what
        # this substitution still does is withdraw a stored season while
        # reading is off, where the page showed none and there was nothing to
        # compare it against. add_to_sonarr reads the season off the title
        # again and refuses a listed season the title no longer says: the
        # second line of defence now — a hand-edited report whose stored season
        # and title disagree — rather than the first.
        outcome = manage_module.add_to_sonarr(cfg, sonarr, {**row, "season": _shown_season()},
                                              config_path=config_path)
        if not outcome.get("ok"):
            return redirect(url_for("manage", **banners.seal(problem=outcome.get("detail")), **state))

        # remember it, the same way a scan-time add is remembered, so the row
        # stops being offered before the next scan rebuilds the list. Onto the
        # file as it is now, not the report read above (manage.remember_add)
        manage_module.remember_add(cfg.manage.state_file, {
            **outcome, "platform": platform, "key": key, "at": manage_module._now()})
        return redirect(url_for(
            "manage",
            **banners.seal(
                added=outcome.get("title"),
                tvdb=outcome.get("tvdb_id"),
                # a None is left out, so exactly one of these reaches the page
                wired=platform if outcome.get("wired") else None,
                unwired=None if outcome.get("wired") else (outcome.get("wiring") or None),
                # ...with the entry it couldn't write, for the banner to hand back
                entry=None if outcome.get("wired") else outcome.get("unwritten"),
                # and the season the entry was written with, read off the title
                season=outcome.get("season")),
            # ...and back to the page the reader was actually standing on,
            # search, sort and all. No fragment: the banner this redirect
            # exists to draw is at the top of the page, and landing past it
            # would say nothing had happened.
            **state,
        ))

    @app.post("/manage/source")
    def manage_add_source():
        """Point config.yml at this platform for a series Sonarr already has.

        One route for both shapes — a second source for a tracked series, and
        the first for one nothing fetches — because the reader's question is the
        same ("fetch this from here") and which write it becomes is a fact about
        config.yml rather than a choice. `back` says which page to return to.

        The form carries only a platform and a key. Which series that is, and
        whether offering it is defensible at all, is worked out here from the
        stored scan, Sonarr, and the config as they stand right now — so no
        tvdb_id a page once rendered can steer this, and a tab left open since
        before somebody wired it by hand can't write a duplicate.

        Two ways to say no, because they aren't the same thing. A row no scan
        ever saw is a 404, the same as /manage/add. A row that exists but is no
        longer an offer is the likely one — a second tab, or a resubmit — and
        gets a sentence rather than an error page, because from where the reader
        is sitting they pressed a button that was on the screen.
        """
        cfg, sonarr = _load(config_path)
        platform = (request.form.get("platform") or "").strip()
        key = (request.form.get("key") or "").strip()
        # An endpoint name built as a string, which no url_for below can be
        # checked against by anything but a test: both spellings move together
        # or the page state stops being carried, and the `else {}` arm is the
        # one that fails open.
        back = "discover" if request.form.get("back") == "discover" else "manage"
        # where the reader was standing, for every redirect below: /manage's
        # whole page state, or /discover's filter and page number
        state = _page_state(request.form) if back == "manage" else {
            "q": (request.form.get("q") or "").strip() or None,
            "page": request.form.get("page", type=int) or None}
        report = manage_module.believed(manage_module.read_state(cfg.manage.state_file),
                                        cfg.manage.read_seasons)
        if not any(r.get("platform") == platform and r.get("key") == key
                   for r in manage_module.rows_in(report, "candidates")
                   + manage_module.rows_in(report, "absent")):
            abort(404)

        library = {s.get("tvdbId"): s for s in sonarr.all_series() if s.get("tvdbId")}
        row = next(
            (r for r in manage_module.sourceable(report, library,
                                                 manage_module.tracked_sources(cfg))
             if r["platform"] == platform and r["key"] == key),
            None,
        )
        if row is None:
            return redirect(url_for(back, **banners.seal(problem=(
                f"{catalogues.platform_name(platform)} is not on offer for that show any "
                "more — Sonarr or config.yml has moved on since this page was drawn")),
                **state))
        # The button said which season it would write, or that it would write
        # none, and the row here is rebuilt from the stored scan as it is now —
        # which can have re-read a renamed collection since. Same refusal as
        # add_to_sonarr's, before anything is written.
        season = manage_module._season_of(row.get("season"))
        if _shown_season() != season:
            return redirect(url_for(back, **banners.seal(problem=manage_module._season_moved(
                _shown_season(), season, cfg.manage.read_seasons)), **state))

        wired, detail = manage_module.wire(config_path, row, row["tracked"])
        if not wired:
            return redirect(url_for(back, **banners.seal(problem=detail), **state))
        return redirect(url_for(
            back,
            **banners.seal(
                sourced=platform,
                series_title=row.get("for_title") or row.get("tvdb_title") or row.get("title"),
                tvdb=row["for_tvdb_id"],
                # a None is left out, so the banner can tell "another source for
                # this" from "the first thing that fetches it" — and, for a
                # collection whose title named one, which season it was written as
                also=1 if row["tracked"] else None,
                season=row.get("season")),
            # ...and the same page state /manage/add hands back
            **state,
        ))

    # The two POST paths this page used to have. A POST path has no bookmarks
    # and no scripts against it — there is no API here, and every form that
    # posts to one of these is drawn fresh by manage.html on each page load —
    # so the only client that can still reach them is a tab opened before this
    # build went on. That is a real client for exactly the window this rename
    # creates, and the operator is likely holding one of those tabs themselves
    # while they watch the deploy. Dropping the paths answers that click with
    # werkzeug's unbranded 405, the one surface in this app with no "what
    # happened and what to do" story.
    #
    # Safe to forward, because both handlers rebuild everything from the
    # stored report, Sonarr and config.yml as they stand now (see
    # manage_add_source's docstring: no tvdb_id a page once rendered can steer
    # this), so a stale tab's submission is re-validated either way.
    #
    # 307, not 308, for the reason /recon above is a 302: it preserves the
    # method and the body without being cached, so it cannot outlive a
    # rollback that puts these paths back.

    @app.post("/recon/add")
    def recon_add_moved():
        return redirect(url_for("manage_add"), code=307)

    @app.post("/recon/source")
    def recon_source_moved():
        return redirect(url_for("manage_add_source"), code=307)

    @app.get("/discover")
    def discover():
        """Sonarr series with no `sources:` entry — and, where a catalogue
        turns out to carry one, the address instead of a form to type it into.

        This page's whole point used to be that it asks rather than guesses, and
        that still holds: what's offered here isn't a guess, it's a show the scan
        resolved through the platform's own title to exactly this tvdb_id. The
        form is still there for everything else, which is most of it.
        """
        cfg, sonarr = _load(config_path)
        missing = missing_series(cfg, sonarr)
        report = manage_module.believed(manage_module.read_state(cfg.manage.state_file),
                                        cfg.manage.read_seasons)
        library = {s.get("tvdbId"): s for s in sonarr.all_series() if s.get("tvdbId")}
        found: dict = {}
        for row in manage_module.sourceable(report, library, manage_module.tracked_sources(cfg)):
            if not row["tracked"]:
                found.setdefault(row["for_tvdb_id"], []).append(row)
        # one page at a time, narrowed on the server: the list is every monitored
        # series nothing fetches, which is most of a library
        q = (request.args.get("q") or "").strip()
        listed = [s for s in missing if q.casefold() in str(s["title"]).casefold()]
        matched = len(listed)
        listed, page, pages = _page_of(listed, request.args.get("page", type=int) or 1,
                                       ADDABLE_PAGE_SIZE)
        said = banners.read(request.args)
        return render_template(
            "discover.html",
            missing=missing,
            listed=listed,
            matched=matched,
            q=q,
            page=page,
            pages=pages,
            found=found,
            found_total=sum(len(v) for v in found.values()),
            sourced=said.get("sourced"),
            series_title=said.get("series_title"),
            # /manage/source redirects back here with it, and the banner's "the
            # seasons and limits are over here" link is the whole reason: a
            # series that just got its first source is exactly the one somebody
            # wants to set a season on before the next run backfills it
            tvdb=said.get("tvdb", type=int),
            # the season a Fetch button just wrote, as /manage's banner says it
            season=said.get("season", type=int),
            problem=said.get("problem"),
        )

    def _provider_block(cfg, name) -> dict:
        """One provider's row on the settings page: what it is, what it's set to,
        and — only where it needs one — whether a login exists.

        Never the password. credentials.status() is the whole of what this page
        is allowed to know, which is why it's the thing being called and not
        credentials.get().

        Every key the loader reads for a provider is here, the download queue's
        two included, because the form posts the whole block back and the save
        removes whatever it left out (configwriter.update_provider). A
        gap_minutes set by hand and not drawn here would go the next time
        somebody saved a password. Blank is absent, which is the built-in
        value; the built-ins are downloads.py's and are shown as placeholders.
        """
        spec = cfg.provider(name)
        service = getattr(REGISTRY[name], "NETRC_SERVICE", None)
        block = {
            "type": name,
            "name": _type_name(name),
            "service": service,
            "max_per_run": "" if spec.max_per_run is None else str(spec.max_per_run),
            "gap_minutes": "" if spec.gap_minutes is None else str(_whole(spec.gap_minutes)),
            "max_concurrent": "" if spec.max_concurrent is None else str(spec.max_concurrent),
            "gap_default": _whole(downloads.GAP_MINUTES.get(name, downloads.OTHER_GAP_MINUTES)),
            "concurrent_default": downloads.MAX_CONCURRENT.get(name),
            "ytdl": {key: str(spec.ytdl.get(key, "")) for key in ytdlopts.KEYS},
            "scoped": REGISTRY[name].scoped_to_one_show,
        }
        if service:
            block["env"] = credentials.ENV_VARS.get(service, ("", ""))
            block.update(credentials.status(cfg.credentials_file, service))
        return block

    def _settings_tab() -> str:
        """The tab Settings opens on: the one the form just saved or refused is under. ?block=
        and ?saved= are only ever matched against fixed names, never echoed."""
        tabs = {"save_settings": "providers", "save_queue_settings": "downloads",
                "save_fallback_settings": "fallback", "save_split_settings": "split",
                "save_verify_settings": "verify", "save_bazarr_settings": "verify",
                "save_vision_settings": "verify"}
        if request.endpoint in tabs:
            return tabs[request.endpoint]
        if request.args.get("saved"):
            return "providers"
        return {"queue": "downloads", "fallback": "fallback", "split": "split",
                "verify": "verify", "plex": "verify", "bazarr": "verify", "vision": "verify"}.get(request.args.get("block"), "general")

    def _render_settings(error=None, saved=None, status=200, typed=None, sonarr_saved=None,
                         withheld=False, block_saved=None):
        cfg = _read_config(config_path)
        return render_template(
            "settings.html",
            tab=_settings_tab(),
            providers=[_provider_block(cfg, name) for name in sorted(REGISTRY)],
            max_per_run=cfg.max_per_run,
            ytdl_format=cfg.ytdl_format,
            # The stored Sonarr address as the loader validated and normalised
            # it — or, on a refusal, what was just typed, so a typo is fixed
            # rather than retyped (_typed_back). Never the raw string out of
            # config.yml: one hand-edited in there may have been refused *for*
            # the login in it, and this page would be where it got rendered.
            sonarr_web_url=cfg.sonarr_web_url if typed is None else typed,
            sonarr_web_refused=cfg.sonarr_web_url_refused,
            # Whether the field above is empty because _typed_back kept what was
            # typed off the page, rather than because nothing is stored. The note
            # under sonarr_web_refused is about the *stored* value and says
            # nothing about a submitted one.
            sonarr_typed_withheld=withheld,
            sonarr_saved=sonarr_saved,
            # The scan's own settings and the two extras, as the loader reads
            # them — so a box is ticked because config.yml says so, and not
            # because a form was submitted. Whole objects rather than a field
            # each: these are the same two nodes the writers write.
            scan=cfg.manage,
            # ...and the interval as the file states it: a whole number of days
            # without the .0 a float renders, a fraction as the fraction. A
            # field that rounded it would write the rounding back on the next
            # save of anything else on that form.
            scan_interval=_whole(cfg.manage.interval_days),
            validate_playability=cfg.validate_playability,
            notify_enabled=cfg.notify.enabled,
            # The download queue's block as the loader read it, or its defaults
            # for a config that has none (a test's stand-in), and its hours as
            # the file states them, for the reason scan_interval is. queue_on
            # rewords Max per run, which counts additions to the queue once
            # it's on rather than downloads. The bounds are config.BOUNDS, the
            # ones a save is refused by, so a hint can't promise a range the
            # save doesn't keep.
            queue=getattr(cfg, "queue", None) or QueueSpec(),
            queue_hours=_whole((getattr(cfg, "queue", None) or QueueSpec()).max_hours),
            queue_on=downloads.enabled(cfg),
            # the quality fallback's block as the loader read it, its day counts as the file
            # states them (as queue_hours), for the same reason
            fallback=getattr(cfg, "fallback", None) or FallbackSpec(),
            fallback_grace=_whole((getattr(cfg, "fallback", None) or FallbackSpec()).grace_days),
            fallback_window=_whole((getattr(cfg, "fallback", None) or FallbackSpec()).window_days),
            # the episode splitter's, and its lead as the file states it
            split=getattr(cfg, "split", None) or SplitSpec(),
            split_lead=_whole((getattr(cfg, "split", None) or SplitSpec()).lead_seconds),
            # episode verification's
            verify=getattr(cfg, "verify", None) or VerifySpec(),
            verify_gap=_whole((getattr(cfg, "verify", None) or VerifySpec()).openrouter_gap),
            # each way of checking with its label and mode, in Check Series' order
            methods=[(m, verifypage.METHOD_LABELS[m],
                      (getattr(cfg, "verify", None) or VerifySpec()).methods[m])
                     for m in METHOD_KEYS],
            # whether Reefarr is signed in to Plex and to which server, never the token; and
            # ?plex=, only ever matched against the words the Plex routes send back
            plex=plexauth.status(plexauth.path_for(cfg.credentials_file)),
            plex_said=request.args.get("plex"),
            # Bazarr's address and whether a key is set, and which of the two .env sets; never the key
            bazarr=bazarr_mod.status(bazarr_mod.path_for(cfg.credentials_file)),
            vision=vision_mod.status(vision_mod.path_for(cfg.credentials_file)),
            bounds=BOUNDS,
            retry_days=_retry_days(cfg),
            # what each of those two settings costs when it is on, named in its
            # own hint rather than left as "some": the scan's ceiling, and the
            # look-ups a save adds
            max_auto_sources=manage_module.MAX_AUTO_SOURCES,
            probes_per_save=PER_SAVE,
            # the ceiling both the button and the scan stop at, which is the
            # reason a series on /discover stops being offered on Manage shows
            max_sources=MAX_SOURCES,
            # which block was just saved, for its own banner: these take effect
            # at different moments and one sentence can't say when
            block_saved=block_saved,
            error=error, saved=saved,
        ), status

    @app.get("/settings")
    def settings():
        # ?saved= is one of the providers' own names or nothing.
        # ?sonarr= needs no allow-list of its own: the template matches it
        # against the two values save_sonarr_address redirects with, so anything
        # else renders nothing at all.
        # ?block= is matched against the three names the three routes redirect
        # with, so anything else draws no banner at all — the same treatment
        # ?sonarr= gets, and the same reason it needs no allow-list of its own.
        saved = request.args.get("saved")
        return _render_settings(saved=saved if saved in REGISTRY else None,
                                sonarr_saved=request.args.get("sonarr"),
                                block_saved=request.args.get("block"))[0]

    @app.post("/settings")
    def save_settings():
        """Everything that belongs to one provider rather than to one series.

        Two stores behind one form, because they are one thing to the person
        filling it in: the numbers and yt-dlp defaults go to config.yml's
        `providers:` block, and the login goes to the credential file. Neither
        of those is a place the other could live — see credentials.py.

        A blank password means "leave the stored one alone", not "set it to
        nothing". The field is always rendered empty, so blank is what you get
        from anyone who came here to change the budget, and wiping a password
        because somebody edited a number would be indefensible.
        """
        cfg = _read_config(config_path)
        name = (request.form.get("provider") or "").strip()
        if name not in REGISTRY:
            abort(404)
        service = getattr(REGISTRY[name], "NETRC_SERVICE", None)

        if request.form.get("forget"):
            if not service:
                abort(404)
            credentials.clear(cfg.credentials_file, service)
            return redirect(url_for("settings", saved=name))

        settings: dict = {}
        raw_limit = (request.form.get("max_per_run") or "").strip()
        if raw_limit:
            try:
                limit = int(raw_limit)
            except ValueError:
                return _render_settings(error=f"{name}: max per run must be a whole number", status=400)
            if limit < 0:
                return _render_settings(error=f"{name}: max per run cannot be negative", status=400)
            settings["max_per_run"] = limit

        # The download queue's manners for this provider. Posted back every
        # time, like every other field here, so a save keeps what the file
        # said; blank is absent, which is the built-in value. Checked before
        # the login below is written, so a refused number writes nothing at
        # all, and with the loader's own check, so what's saved is what the
        # loader reads (_typed_number).
        for key in ("gap_minutes", "max_concurrent"):
            value, refused = _typed_number(request.form.get(key), f"providers.{name}.{key}", key)
            if refused:
                return _render_settings(error=f"{refused}. Not saved.", status=400)
            if value is not None:
                settings[key] = _written(value)

        try:
            provider_ytdl = ytdlopts.clean({key: request.form.get(key) for key in ytdlopts.KEYS})
        except ytdlopts.BadOption as exc:
            return _render_settings(error=f"{name}: {exc}", status=400)
        if provider_ytdl:
            settings[ytdlopts.SOURCE_KEY] = provider_ytdl

        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        if service and username:
            if not password:
                existing = credentials.get(cfg.credentials_file, service)
                if existing is None:
                    return _render_settings(error=f"{name}: a password is needed", status=400)
                password = existing["password"]
            credentials.save(cfg.credentials_file, service, username, password)
        elif service and password and not username:
            return _render_settings(error=f"{name}: a username is needed too", status=400)

        try:
            update_provider(config_path, name, settings)
        except NotYaml as exc:
            # a login given with it is already saved, in the credential file,
            # so what this says wasn't written is config.yml
            return _render_settings(error=_unwritable(exc), status=400)
        except ValueError as exc:
            return _render_settings(error=str(exc), status=400)
        return redirect(url_for("settings", saved=name))

    @app.post("/settings/sonarr")
    def save_sonarr_address():
        """The address these pages may link to Sonarr at, which is the only
        Sonarr address any of them renders.

        A route of its own rather than a branch in save_settings: that one is
        about one provider and 404s on anything that isn't one, and this isn't a
        provider. It also keeps the two forms out of each other's fields — they
        both post from /settings, and one handler reading `sonarr_web_url` off a
        provider save would clear the address every time somebody edited a
        budget, which is the trap the blank-password rule above reasons about.

        `sonarr.url` is not on this form and is not shown on the page: it is what
        the containers ask — a docker DNS name the browser can't resolve — and it
        may carry a proxy login. See config.web_url.
        """
        # Loaded before anything is written, the way a provider save loads it: a
        # config.yml Config.load won't take is one _render_settings can't draw
        # the form from either, so the answer is the page saying what is wrong
        # with the file, not a write on top of it.
        _read_config(config_path)
        typed = request.form.get("sonarr_web_url")
        if typed is None:
            # No field at all is not somebody asking for the address to be
            # cleared — the field submitted empty is. Same distinction the blank
            # password draws above, and collapsing the two here (`or ""`) would
            # mean a setting cleared by a request that never mentioned it.
            #
            # The page rather than abort(400), which is Werkzeug's own unstyled
            # one: nothing here is unreachable by hand, and a form that lost its
            # action would land an operator on it having just typed a password.
            return _render_settings(error="Not saved: the Sonarr address was missing from the "
                                          "request. Type it below and save again.",
                                    status=400)
        address, refused = web_url(typed)
        if refused:
            # Asked of _typed_back's answer, not of the value again: the helper
            # owns which values it won't hand back, and "did it hand back what it
            # was given?" is the one question that can't come apart from that.
            echo = _typed_back(typed)
            return _render_settings(error=_refused_address(refused), typed=echo,
                                    withheld=echo != typed, status=400)
        try:
            update_sonarr_web_url(config_path, address)
        # Both arms below fill the field with `address`, never the raw string. It
        # has been through the validator by here, which is the whole guarantee —
        # no login, no quote, no control character — and nothing typed was wrong
        # anyway: the file was. _typed_back guards the one arm where the raw value
        # is all there is to hand back, and these two don't need to lean on it.
        except NotYaml as exc:
            return _render_settings(error=_unwritable(exc), typed=address, status=400)
        except ValueError as exc:
            # a `sonarr:` that isn't a block, hand-edited in since the load
            # above: refused by name rather than as a TypeError
            return _render_settings(error=str(exc), typed=address, status=400)
        # ...and empty is a real instruction here, unlike the password: it means
        # remove the key, so the two are separate words on the way back
        return redirect(url_for("settings", sonarr="set" if address else "cleared"))

    def _ticked(name: str) -> bool:
        """One checkbox off a submitted form.

        A browser posts nothing at all for an unticked box, so absence is false
        — which is only safe because every one of these forms carries all of its
        own boxes. A form that posted a subset would read as somebody turning
        the rest off, which is the trap the blank-password rule above reasons
        about, and why the scan settings and the checks are separate forms with
        separate routes rather than one form with a hidden field saying which
        half to believe.
        """
        return request.form.get(name) is not None

    @app.post("/settings/scanning")
    def save_scan_settings():
        """The `manage:` block: whether the catalogue scan runs, how often, and
        the two things it is allowed to work out for itself.

        These used to be reachable only by hand-editing a root-owned config.yml
        through the container, and Manage shows said so in a wall of text at the
        foot of the page. The page is the wrong place for a setting; this is the
        page for settings.

        A route of its own, like the Sonarr address above and for the same
        reason: a handler that read these keys off a provider save would turn
        scanning off every time somebody edited a budget.
        """
        _read_config(config_path)
        days = (request.form.get("interval_days") or "").strip()
        try:
            interval = float(days) if days else _SCAN_DEFAULTS["interval_days"]
        except ValueError:
            return _render_settings(error="Scan Every: must be a number of days.",
                                    status=400)
        # `nan` and `inf` are numbers float() takes and no comparison refuses:
        # `nan <= 0` is False, so both cleared the guard below and were written.
        # A stored `.nan` then made manage.due()'s "has it been N days" False
        # for every timestamp there will ever be — the weekly scan silently
        # never ran again, with the Settings page still showing it ticked and
        # nothing logged anywhere. This page has no auth by design, so the only
        # thing between that and any client on the LAN is this line.
        if not math.isfinite(interval):
            return _render_settings(error="Scan Every: must be a number of days.",
                                    status=400)
        # Written as the whole number it nearly always is, so config.yml says
        # `interval_days: 7` and not `7.0`. A fraction is kept, to two places:
        # half a day is a legal answer and 0.3333333 in a hand-read file is not.
        # Rounded *before* the floor is checked, not after: 0.001 rounds to 0.0,
        # which passed a "more than zero days" guard applied to the typed value
        # and then made manage.due() true on every cycle — an hourly walk of a
        # whole catalogue, which is the exact outcome the guard exists to stop.
        interval = int(interval) if interval.is_integer() else round(interval, 2)
        if interval <= 0:
            return _render_settings(error="Scan Every: must be at least 0.01 days.", status=400)
        values = {"enabled": _ticked("enabled"), "interval_days": interval,
                  "auto_source": _ticked("auto_source"),
                  "read_seasons": _ticked("read_seasons")}
        try:
            update_settings(config_path, "manage", values, _SCAN_DEFAULTS)
        except NotYaml as exc:
            return _render_settings(error=_unwritable(exc), status=400)
        except ValueError as exc:
            return _render_settings(error=str(exc), status=400)
        return redirect(url_for("settings", block="scanning"))

    @app.post("/settings/checks")
    def save_check_settings():
        """The two extras that are off by default and have nowhere else to live:
        the playback spot-check a source save makes, and the stuck-import
        webhook.

        Both are root-level in config.yml rather than under a block of their
        own — `validate_playability` is one flag, and `notify:` holds one
        settable key, its address coming from the environment and never from the
        yaml (NotifySpec). Two writes, because they live in two places, and one
        button, because they are one thing to the person ticking them: what this
        app does on its own account.
        """
        _read_config(config_path)
        try:
            # Both blocks checked before either is written. config.py reads a
            # scalar `notify:` as off rather than refusing it, so `notify: false`
            # is a config.yml every page renders happily — and update_settings
            # refuses it. Written in order, the playability flag landed and then
            # the notify write raised, so the page said the save was refused
            # while half of it had already happened.
            check_settings(config_path, "notify")
            update_settings(config_path, None,
                            {"validate_playability": _ticked("validate_playability")},
                            _PLAYABILITY_DEFAULT)
            update_settings(config_path, "notify", {"enabled": _ticked("notify_enabled")},
                            _NOTIFY_DEFAULT)
        except NotYaml as exc:
            return _render_settings(error=_unwritable(exc), status=400)
        except ValueError as exc:
            return _render_settings(error=str(exc), status=400)
        return redirect(url_for("settings", block="checks"))

    @app.post("/settings/queue")
    def save_queue_settings():
        """The `queue:` block: whether downloads go through the download queue,
        how many places it has, and the cap a download is killed at.

        A route and a form of their own, like the scan's and for its reason: a
        checkbox posts nothing when unticked, so a handler that read `enabled`
        off another form's save would switch the queue off every time somebody
        saved anything else.

        Each number through _typed_number, blank meaning the default, and a
        refusal is the loader's own sentence and writes nothing. Written through
        update_settings against _QUEUE_DEFAULTS, so a save that changes nothing
        writes nothing, and a form nobody changed never adds `enabled: false`.
        Turning it on takes effect at the fetch loop's next cycle, the only
        place a pump is built; turning it off at the next Run of any kind, a
        cycle's, a Run now's or a grab's, since each reads config.yml before
        it offers the queue anything (the banner says both). Off drains what's
        queued rather than dropping it (the checkbox's hint says that).
        """
        _read_config(config_path)
        # posted as queue_enabled: see settings.html
        values: dict = {"enabled": _ticked("queue_enabled")}
        for key in ("limit", "max_hours"):
            value, refused = _typed_number(request.form.get(key), f"queue.{key}", key)
            if refused:
                return _render_settings(error=f"{refused}. Not saved.", status=400)
            values[key] = _written(_QUEUE_DEFAULTS[key] if value is None else value)
        try:
            update_settings(config_path, "queue", values, _QUEUE_DEFAULTS)
        except NotYaml as exc:
            return _render_settings(error=_unwritable(exc), status=400)
        except ValueError as exc:
            return _render_settings(error=str(exc), status=400)
        return redirect(url_for("settings", block="queue"))

    @app.post("/settings/fallback")
    def save_fallback_settings():
        """The `fallback:` block: whether the quality fallback runs, how long it waits for an
        x265, how far back it looks, how many it may grab a run, and when.

        A form of its own, like the queue's and for its reason (an unticked box posts nothing).
        Each number goes through the loader's own check, and the time through the loader's
        time_of_day, so the form can't save what the loader would then refuse. Nothing is written
        if any of it is refused. skip_profiles is a list and stays config.yml's to say."""
        _read_config(config_path)
        values: dict = {"enabled": _ticked("fallback_enabled")}
        for key in ("grace_days", "window_days", "max_grabs"):
            value, refused = _typed_number(request.form.get(key), f"fallback.{key}", key)
            if refused:
                return _render_settings(error=f"{refused}. Not saved.", status=400)
            values[key] = _written(_FALLBACK_DEFAULTS[key] if value is None else value)
        run_at, refused = config_time_of_day((request.form.get("run_at") or "").strip() or None,
                                             "fallback.run_at")
        if refused:
            return _render_settings(error=f"{refused}. Not saved.", status=400)
        values["run_at"] = run_at or FallbackSpec.run_at
        if values["window_days"] <= values["grace_days"]:
            return _render_settings(error="Not saved: fallback.window_days must exceed "
                                          "fallback.grace_days.", status=400)
        try:
            update_settings(config_path, "fallback", values, _FALLBACK_DEFAULTS)
        except NotYaml as exc:
            return _render_settings(error=_unwritable(exc), status=400)
        except ValueError as exc:
            return _render_settings(error=str(exc), status=400)
        return redirect(url_for("settings", block="fallback"))

    @app.post("/settings/split")
    def save_split_settings():
        """The `split:` block's four settings: whether the episode splitter runs, the lead a
        piece may open with, whether the original is held in staging, and whether a file with no
        keyframe near its black is cut smart. Its own form, as the fallback's is. Each series'
        rule is the Episode splitter page's, not this form's, and nothing here touches
        split.series."""
        _read_config(config_path)
        values: dict = {"enabled": _ticked("split_enabled"),
                        "hold_original": _ticked("split_hold_original"),
                        "smart_cut": _ticked("split_smart_cut")}
        value, refused = _typed_number(request.form.get("lead_seconds"), "split.lead_seconds",
                                       "lead_seconds")
        if refused:
            return _render_settings(error=f"{refused}. Not saved.", status=400)
        values["lead_seconds"] = _written(_SPLIT_DEFAULTS["lead_seconds"] if value is None else value)
        try:
            update_settings(config_path, "split", values, _SPLIT_DEFAULTS)
        except NotYaml as exc:
            return _render_settings(error=_unwritable(exc), status=400)
        except ValueError as exc:
            return _render_settings(error=str(exc), status=400)
        return redirect(url_for("settings", block="split"))

    @app.post("/settings/verify")
    def save_verify_settings():
        """The `verify:` block: whether episode verification runs, the speech-to-text service's
        address, held to the loader's own rules (config.stt_address) before anything is written,
        and whether a season's files are compared with each other. An address that is refused
        writes nothing at all."""
        _read_config(config_path)
        url, refused = config_stt_address(request.form.get("stt_url"))
        if refused:
            return _render_settings(error=f"{refused}. Not saved.", status=400)
        gap, refused = _typed_number(request.form.get("openrouter_gap"), "verify.openrouter_gap",
                                     "openrouter_gap")
        if refused:
            return _render_settings(error=f"{refused}. Not saved.", status=400)
        values = {"enabled": _ticked("verify_enabled"), "stt_url": url,
                  "openrouter_gap": _written(_VERIFY_DEFAULTS["openrouter_gap"] if gap is None
                                             else gap)}
        # each way of checking: off, offered on Check Series, or offered ticked. One not posted
        # keeps what config.yml says, so a form drawn before a way was added changes nothing
        cfg = _read_config(config_path)
        for method, key in METHOD_KEYS.items():
            mode = request.form.get(f"method_{method}")
            if mode is None:
                continue
            if mode not in METHOD_MODES:
                return _render_settings(error=f"{verifypage.METHOD_LABELS[method]}: off, available "
                                              "or default. Not saved.", status=400)
            if mode != cfg.verify.methods[method]:
                values[key] = mode
        try:
            update_settings(config_path, "verify", values, _VERIFY_DEFAULTS)
        except NotYaml as exc:
            return _render_settings(error=_unwritable(exc), status=400)
        except ValueError as exc:
            return _render_settings(error=str(exc), status=400)
        return redirect(url_for("settings", block="verify"))

    # ── signing in to Plex, for the verification page's links ────────────────

    # the one sign-in started here and not finished: {id, code, at}. Held in this process, so a
    # restart loses it and the sign-in is started again; one at a time, so a second press wins
    plex_pin: dict = {}

    def _plex_back(said: str):
        return redirect(url_for("settings", block="plex", plex=said, _anchor="plex"), code=303)

    @app.post("/settings/bazarr")
    def save_bazarr_settings():
        """Bazarr's address and API key, for Remove Subtitles on Episode Verification (bazarr.py):
        kept beside the credentials file, never in config.yml. A blank field keeps what is stored,
        but for a key whose address moves to another server: anybody on the LAN can post this
        form, and the key would go to whatever they named. Remove forgets both. .env's values win
        where set, and their fields are not drawn as editable; .env's key is never given an
        address from here that it isn't going to already."""
        cfg = _read_config(config_path)
        path = bazarr_mod.path_for(cfg.credentials_file)
        if request.form.get("forget"):
            bazarr_mod.clear(path)
            return redirect(url_for("settings", block="bazarr", _anchor="bazarr"), code=303)
        url = (request.form.get("bazarr_url") or "").strip()
        key = (request.form.get("bazarr_key") or "").strip()
        if url and not bazarr_mod.url_ok(url):
            return _render_settings(error="Bazarr address: http:// or https:// and a host, with no "
                                          "path or login. Not saved.", status=400)
        if url and bazarr_mod.takes_env_key(path, url):
            return _render_settings(error="Bazarr address: set BAZARR_URL in .env, where its API key "
                                          "is. Not saved.", status=400)
        if key and not bazarr_mod.key_ok(key):
            return _render_settings(error="Bazarr API key: letters and digits, as Bazarr shows it. "
                                          "Not saved.", status=400)
        if url or key:
            bazarr_mod.save(path, url=url or None, key=key or None)
        return redirect(url_for("settings", block="bazarr", _anchor="bazarr"), code=303)

    @app.post("/settings/vision")
    def save_vision_settings():
        """The vision models that read title cards (verify/vision.py): the gate's address, model
        and token, and OpenRouter's key and models, kept beside the credentials file, never in
        config.yml. The addresses and models are drawn in their fields, so a blank one forgets
        it; the token and key never are, so a blank one keeps what is stored, but for a gate token
        whose address moves to another server or goes (vision.save). Remove forgets everything.
        Anything refused writes nothing."""
        cfg = _read_config(config_path)
        path = vision_mod.path_for(cfg.credentials_file)
        if request.form.get("forget"):
            vision_mod.save(path, gate_url="", gate_model="", gate_token="", openrouter_key="",
                            openrouter_models=[])
            return redirect(url_for("settings", block="vision", _anchor="vision"), code=303)
        url = (request.form.get("gate_url") or "").strip()
        model = (request.form.get("gate_model") or "").strip()
        token = (request.form.get("gate_token") or "").strip()
        key = (request.form.get("openrouter_key") or "").strip()
        listed = request.form.get("openrouter_models") or ""
        named = vision_mod.names(listed)
        if url and not vision_mod.gate_url_ok(url):
            return _render_settings(error="Gate address: http:// or https:// and a host, with no "
                                          "login. Not saved.", status=400)
        if model and not vision_mod.model_ok(model):
            return _render_settings(error="Gate model: one name, no spaces. Not saved.", status=400)
        for secret, what in ((token, "Gate token"), (key, "OpenRouter key")):
            if secret and not vision_mod.token_ok(secret):
                return _render_settings(error=f"{what}: 8 to 256 characters, no spaces. Not saved.",
                                        status=400)
        if len(named) != len([n for n in re.split(r"[,\n]", listed) if n.strip()]):
            return _render_settings(error="OpenRouter models: one a line, no spaces, each once, at "
                                          f"most {vision_mod.MODELS_KEPT}. Not saved.", status=400)
        vision_mod.save(path, gate_url=url, gate_model=model, gate_token=token or None,
                        openrouter_key=key or None, openrouter_models=named)
        return redirect(url_for("settings", block="vision", _anchor="vision"), code=303)

    @app.post("/settings/plex/sign-in")
    def plex_sign_in():
        """Start Plex's sign-in: a PIN from plex.tv, then the browser to app.plex.tv to sign in
        and approve Reefarr, which sends it back to plex_signed_in. Not while .env sets the
        token, which wins anyway."""
        cfg = _read_config(config_path)
        path = plexauth.path_for(cfg.credentials_file)
        if plexauth.status(path)["from_env"]:
            return _plex_back("env")
        try:
            pin = plexauth.start(path)
        except Exception as exc:
            app.logger.warning("Plex sign-in could not start: %s", type(exc).__name__)
            return _plex_back("failed")
        plex_pin.clear()
        plex_pin.update(pin, at=time.monotonic())
        return redirect(plexauth.auth_url(path, pin["code"], url_for("plex_signed_in", _external=True)),
                        code=303)

    @app.get("/settings/plex/signed-in")
    def plex_signed_in():
        """Where app.plex.tv sends the browser back: the sign-in started here is finished, if
        plex.tv says it was approved. Takes nothing off the request."""
        cfg = _read_config(config_path)
        pin = dict(plex_pin)
        if not pin or time.monotonic() - pin["at"] > plexauth.PIN_LIFE:
            plex_pin.clear()
            return _plex_back("failed")
        try:
            done = plexauth.finish(plexauth.path_for(cfg.credentials_file), pin)
        except Exception as exc:
            app.logger.warning("Plex sign-in could not finish: %s", type(exc).__name__)
            return _plex_back("failed")
        if not done:
            return _plex_back("failed")
        plex_pin.clear()
        return _plex_back("in")

    @app.post("/settings/plex/sign-out")
    def plex_sign_out():
        cfg = _read_config(config_path)
        plexauth.clear(plexauth.path_for(cfg.credentials_file))
        return _plex_back("out")

    # ── episode verification's pages ─────────────────────────────────────────

    @app.get("/verify")
    def verify_page():
        """Episode verification: what it is doing, the picker, what is asked for, and every
        series checked. Reads config.yml and verification's files and asks Sonarr nothing. ?done=
        is only ever matched against fixed words, never echoed. ?page= is the log's page, read as
        a number or as page 1."""
        cfg = _read_config(config_path)
        return render_template("verify.html", vp=verifypage.page(cfg, downloads.utcnow(),
                                                                 request.args.get("page")),
                               done=request.args.get("done"))

    @app.get("/verify/<int:series_id>")
    def verify_series_page(series_id):
        """One series' results, season by season. ?show= is one of verifypage.SHOWS or all."""
        cfg = _read_config(config_path)
        vp = verifypage.series_page(cfg, series_id, downloads.utcnow(), request.args.get("show"))
        if vp is None:
            abort(404)
        # each episode's link to play it in Plex, where PLEX_URL and PLEX_TOKEN are set
        nonlocal plex_links
        if plex_links is None:
            plex_links = plex.Links(plexauth.path_for(cfg.credentials_file))
        links = plex_links.episodes(vp["tvdb"])
        for s in vp["seasons"]:
            for g in s["rows"]:
                for e in g["rows"]:
                    e["plex"] = links.get(verifypage.numbers(e["ident"]))
        return render_template("verify_series.html", vp=vp, done=request.args.get("done"))

    @app.get("/verify/open")
    def verify_open():
        """The picker's "Open its page": a series id off the form, and nothing else of it."""
        series_id = _id_text(request.args.get("series_id"))
        if series_id is None:
            abort(404)
        return redirect(url_for("verify_series_page", series_id=series_id), code=303)

    def _verify_ask(cfg, kind: str, key: str, back: str):
        """Leave an ask for verification and go back to `back`. Nothing is left while it's
        switched off: it clears what it finds then, and the page says to switch it on first."""
        if not cfg.verify.enabled:
            return redirect(f"{back}?done=off", code=303)
        return _verify_asks(cfg, kind, [key], back)

    def _verify_asks(cfg, kind: str, keys: list, back: str):
        try:
            left = verify_state.ask_many(verify_state.asks_path(cfg.verify_file), kind, keys)
        except verify_state.Full:
            return redirect(f"{back}?done=full", code=303)
        return redirect(f"{back}?done={kind if left else 'unwritten'}", code=303)

    @app.post("/verify/check")
    def verify_check_picked():
        """Check the series picked on /verify: only one verification listed from Sonarr."""
        cfg = _read_config(config_path)
        back = url_for("verify_page")
        series_id = _id_text(request.form.get("series_id"))
        if series_id is None or not verifypage.listed(cfg, series_id, None):
            return redirect(f"{back}?done=unknown", code=303)
        methods = verifypage.methods_asked(cfg, request.form)
        if methods is False:
            return redirect(f"{back}?done=nomethods", code=303)
        return _verify_ask(cfg, "check", verify_state.check_key(series_id, None, methods), back)

    @app.post("/verify/<int:series_id>/check")
    def verify_check(series_id):
        """Check a series, or with a season off the form, that season of it: only one
        verification listed from Sonarr with files. The picker's All is an empty season."""
        cfg = _read_config(config_path)
        back = url_for("verify_series_page", series_id=series_id)
        text = request.form.get("season")
        season = None
        if text:
            season = (int(text) if text.isascii() and text.isdigit() and len(text) <= 4
                      and text == str(int(text)) else -1)
        if season == -1 or not verifypage.listed(cfg, series_id, season):
            return redirect(f"{back}?done=unknown", code=303)
        methods = verifypage.methods_asked(cfg, request.form)
        if methods is False:
            return redirect(f"{back}?done=nomethods", code=303)
        return _verify_ask(cfg, "check", verify_state.check_key(series_id, season, methods), back)

    @app.post("/verify/<int:series_id>/stop")
    def verify_stop(series_id):
        cfg = _read_config(config_path)
        return _verify_ask(cfg, "stop", str(series_id),
                           url_for("verify_series_page", series_id=series_id))

    @app.post("/verify/<int:series_id>/reimport")
    def verify_reimport(series_id):
        """Reimport the ticked files onto the episodes picked for them, as one job. Every value
        is held to what the series' results offer (verifypage.reimport_pairs) before anything is
        written, and nothing ticked, or anything else, writes nothing."""
        cfg = _read_config(config_path)
        back = url_for("verify_series_page", series_id=series_id)
        if not cfg.verify.enabled:
            return redirect(f"{back}?done=off", code=303)
        pairs = verifypage.reimport_pairs(cfg, series_id, request.form)
        if pairs is None:
            return redirect(f"{back}?done=invalid", code=303)
        if not pairs:
            return redirect(f"{back}?done=none", code=303)
        return _verify_ask(cfg, "reimport", verify_state.reimport_key(series_id, pairs), back)

    @app.post("/verify/<int:series_id>/reimport/dismiss")
    def verify_dismiss(series_id):
        """Take one of the series' stopped reimports off its page: `job` is one the page lists
        (verifypage.stopped). What it left in Sonarr and staging is not touched."""
        cfg = _read_config(config_path)
        back = url_for("verify_series_page", series_id=series_id)
        job = request.form.get("job")
        if job not in {r["job"] for r in verifypage.stopped(cfg, series_id)}:
            return redirect(back, code=303)
        return _verify_ask(cfg, "dismiss", job, back)

    @app.post("/verify/<int:series_id>/subtitles")
    def verify_unsub(series_id):
        """Remove the ticked files' subtitles through Bazarr, a file an ask: each `unsub` is a file
        on a subtitle mismatch in the series' results (verifypage.unsub_ok), and one that is not
        leaves nothing asked for any of them. Which subtitle file goes is the process's to work out
        (verify/subtitles.py), from the results and the disk."""
        cfg = _read_config(config_path)
        back = url_for("verify_series_page", series_id=series_id)
        if not cfg.verify.enabled:
            return redirect(f"{back}?done=off", code=303)
        picked = request.form.getlist("unsub")
        if not picked:
            return redirect(f"{back}?done=none", code=303)
        files = [_id_text(f) for f in picked]
        if (len(files) > verify_state.MAX_ASKS or len(set(files)) != len(files)
                or any(f is None or not verifypage.unsub_ok(cfg, series_id, f) for f in files)):
            return redirect(f"{back}?done=invalid", code=303)
        return _verify_asks(cfg, "unsub", [f"{series_id}:{f}" for f in files], back)

    @app.post("/verify/<int:series_id>/split")
    def verify_split(series_id):
        """Split one file that holds another story: an approval of the cut the page showed, left
        for the splitter as its own page's is. `file` is "<file id>:<digest>"."""
        cfg = _read_config(config_path)
        back = url_for("verify_series_page", series_id=series_id)
        if not cfg.split.enabled:
            return redirect(f"{back}?done=splitoff", code=303)
        key = verifypage.split_key(cfg, series_id, request.form.get("file"))
        if key is None:
            return redirect(f"{back}?done=changed", code=303)
        if not split_state.ask(split_state.asks_path(cfg.split_file), "approve_files", key):
            return redirect(f"{back}?done=unwritten", code=303)
        return redirect(f"{back}?done=split", code=303)

    @app.get("/verify/<int:series_id>/picture/<int:episode_id>/<which>")
    def verify_picture(series_id, episode_id, which):
        """One picture: served only when the series' results list it, from a name made of the
        episode id and a fixed word, never from the request's own text."""
        path = verifypage.picture(_read_config(config_path), series_id, episode_id, which)
        if path is None:
            abort(404)
        return send_file(path, mimetype="image/jpeg", max_age=3600)

    # ── the episode splitter's pages ─────────────────────────────────────────

    @app.get("/split")
    def split_page():
        """The episode splitter: what it is doing, what stopped, every series it found, and the
        history of every file it finished. Reads config.yml and the splitter's files and asks
        Sonarr nothing. ?page= is read as a number or as page 1; ?show=all lists every series (the default is those with a file that really holds more than one episode); ?done= is only ever matched
        against fixed words, never echoed."""
        cfg = _read_config(config_path)
        return render_template("split.html", sp=splitpage.page(cfg, downloads.utcnow(),
                                                               request.args.get("page"),
                                                               request.args.get("show")),
                               done=request.args.get("done"))

    @app.get("/split/<int:series_id>")
    def split_series_page(series_id):
        cfg = _read_config(config_path)
        sp = splitpage.series_page(cfg, series_id, downloads.utcnow(), request.args.get("page"))
        if sp is None:
            abort(404)
        # ?n= is a count for the banner, read as a whole number from 0 to 9999 or as 0
        n = request.args.get("n", 0, type=int)
        return render_template("split_series.html", sp=sp, done=request.args.get("done"),
                               n=n if 0 <= n <= 9999 else 0, error=None)

    @app.get("/split/frame/<int:file_id>/<int:k>/<which>")
    def split_frame(file_id, k, which):
        """One cut's picture: served only when .split.json lists it, from a name made of the two
        ints and the one word, never from the request's own text."""
        path = splitpage.picture(_read_config(config_path), file_id, k, which)
        if path is None:
            abort(404)
        return send_file(path, mimetype="image/jpeg", max_age=3600)

    def _split_ask(cfg, kind: str, key: str, back: str):
        """Leave an ask for the splitter and go back to `back`. Nothing is left while it's
        switched off: it clears what it finds then, and the page says to switch it on first."""
        if not cfg.split.enabled:
            return redirect(f"{back}?done=off", code=303)
        if not split_state.ask(split_state.asks_path(cfg.split_file), kind, key):
            return redirect(f"{back}?done=unwritten", code=303)
        return redirect(f"{back}?done={kind}", code=303)

    def _split_entry(cfg, series_id: int) -> dict:
        entry = split_state.read(cfg.split_file)["series"].get(series_id)
        if entry is None:
            abort(404)
        return entry

    def _split_ticked() -> list:
        """The `file` values of a selection form, at most as many as the asks file keeps: each
        text, for the caller to read as the ids (and digests) it takes."""
        return [v for v in request.form.getlist("file")[:split_state.MAX_FILE_ASKS]
                if isinstance(v, str)]

    def _split_file_id(text: str):
        return int(text) if statefile.id_key(text) else None

    @app.post("/split/<int:series_id>/approve")
    def split_approve(series_id):
        """Approve the files ticked, each as the page showed it. A value is
        "<file id>:<the file's digest>": a file that is not one of the series' proposed files, or
        is ignored or queued already, is dropped, and one whose digest is not the stored one has
        changed since the page was drawn, so it is not asked for and the page says so. What is asked is one
        ask a file, in one write, and the splitter checks each digest again before it records
        anything."""
        cfg = _read_config(config_path)
        entry = _split_entry(cfg, series_id)
        back = url_for("split_series_page", series_id=series_id)
        files = {f["file_id"]: f for f in entry["files"]}
        keys, stale = [], 0
        for value in _split_ticked():
            id_text, _, digest = value.partition(":")
            file_id = _split_file_id(id_text)
            f = files.get(file_id)
            if (f is None or not f["proposed"] or f["left_out"]
                    or file_id in entry["approved_files"]):
                continue
            if f["digest"] is None or digest != f["digest"]:
                stale += 1
                continue
            keys.append(f"{series_id}:{file_id}:{digest}")
        if not cfg.split.enabled:
            return redirect(f"{back}?done=off", code=303)
        if not keys:
            return redirect(f"{back}?done={'changed' if stale else 'none'}", code=303)
        if not split_state.ask_many(split_state.asks_path(cfg.split_file), "approve_files", keys):
            return redirect(f"{back}?done=unwritten", code=303)
        return redirect(f"{back}?done=approve&n={len(set(keys))}", code=303)

    @app.post("/split/<int:series_id>/withdraw")
    def split_withdraw(series_id):
        cfg = _read_config(config_path)
        _split_entry(cfg, series_id)
        return _split_ask(cfg, "withdraw", str(series_id),
                          url_for("split_series_page", series_id=series_id))

    @app.post("/split/<int:series_id>/propose")
    def split_propose(series_id):
        cfg = _read_config(config_path)
        _split_entry(cfg, series_id)
        return _split_ask(cfg, "propose", str(series_id),
                          url_for("split_series_page", series_id=series_id))

    def _split_render(cfg, series_id: int, error: str):
        sp = splitpage.series_page(cfg, series_id, downloads.utcnow(), request.args.get("page"))
        return render_template("split_series.html", sp=sp, done=None, n=0, error=error), 400

    @app.post("/split/<int:series_id>/rule")
    def split_rule(series_id):
        """Save a series' rule to split.series in config.yml. Every value goes through the
        loader's own checks (config._split_block) before anything is written, so the form can't
        save what the loader would refuse, and nothing is written if any of it is refused. The
        files left out stay as config.yml has them: this form doesn't carry them."""
        cfg = _read_config(config_path)
        entry = _split_entry(cfg, series_id)
        if entry["tvdb"] is None:
            return _split_render(cfg, series_id, "Not saved: Sonarr gives this series no TVDB id, so it cannot "
                                                 "have a rule of its own.")
        old = splitpage.rule_of(cfg, entry["tvdb"])
        values: dict = {"rule": request.form.get("rule") or "middle"}
        for field, key in (("at", "split_at"), ("gap_min", "split_gap"), ("gap_max", "split_gap"),
                           ("min_black", "min_black")):
            value, refused = _typed_number(request.form.get(field),
                                           f"split.series.{entry['tvdb']}.{field}", key)
            if refused:
                return _split_render(cfg, series_id, f"{refused}. Not saved.")
            if value is not None:
                values[field] = _written(value)
        values["needs_silence"] = _ticked("needs_silence")
        values["stretch"] = request.form.get("stretch") or "first"
        values["leave_out"] = list(old.leave_out)
        written = splitpage.rule_values(values)
        try:
            config_split_block({"series": {entry["tvdb"]: written}})
        except SystemExit as exc:
            said = str(exc).removeprefix("config.yml: ")
            return _split_render(cfg, series_id, f"{said}. Not saved.")
        try:
            update_split_series(config_path, entry["tvdb"], written)
        except NotYaml as exc:
            return _split_render(cfg, series_id, _unwritable(exc))
        except ValueError as exc:
            return _split_render(cfg, series_id, str(exc))
        return redirect(url_for("split_series_page", series_id=series_id) + "?done=rule", code=303)

    def _split_leave_out(series_id: int, ignore: bool):
        """Leave the files ticked out of the series' proposal, or put them back, in one write to
        config.yml. Only the ids are read off the form, and only ids of the series' files that
        the change would alter count: a proposed file not yet ignored to ignore it, an ignored one
        to restore it. The entry is read just before the write, as every config.yml write is."""
        cfg = _read_config(config_path)
        entry = _split_entry(cfg, series_id)
        back = url_for("split_series_page", series_id=series_id)
        if entry["tvdb"] is None:
            return _split_render(cfg, series_id, "Not saved: Sonarr gives this series no TVDB id, "
                                                 "so it cannot have a rule of its own.")
        rule = splitpage.rule_of(cfg, entry["tvdb"])
        eligible = ({f["file_id"] for f in entry["files"] if f["proposed"]} - set(rule.leave_out)
                    if ignore else {f["file_id"] for f in entry["files"]} & set(rule.leave_out))
        ticked = []
        for value in _split_ticked():
            # the Proposal's boxes carry "<id>:<digest>", the Ignored list's the id alone
            file_id = _split_file_id(value.partition(":")[0])
            if file_id in eligible and file_id not in ticked:
                ticked.append(file_id)
        if not ticked:
            return redirect(f"{back}?done=none", code=303)
        leave_out = ([*rule.leave_out, *ticked] if ignore
                     else [f for f in rule.leave_out if f not in ticked])
        values = splitpage.rule_values({**splitpage.as_values(rule), "leave_out": leave_out})
        try:
            update_split_series(config_path, entry["tvdb"], values)
        except NotYaml as exc:
            return _split_render(cfg, series_id, _unwritable(exc))
        except ValueError as exc:
            return _split_render(cfg, series_id, str(exc))
        return redirect(f"{back}?done={'ignore' if ignore else 'restore'}&n={len(ticked)}", code=303)

    @app.post("/split/<int:series_id>/ignore")
    def split_ignore(series_id):
        return _split_leave_out(series_id, True)

    @app.post("/split/<int:series_id>/restore")
    def split_restore(series_id):
        return _split_leave_out(series_id, False)

    @app.post("/split/file/<int:file_id>/put_back")
    def split_put_back(file_id):
        cfg = _read_config(config_path)
        if splitpage.stopped_file(cfg, file_id) is None:
            abort(404)
        return _split_ask(cfg, "put_back", str(file_id), url_for("split_page"))

    @app.post("/split/file/<int:file_id>/carry_on")
    def split_carry_on(file_id):
        cfg = _read_config(config_path)
        if splitpage.stopped_file(cfg, file_id) is None:
            abort(404)
        return _split_ask(cfg, "carry_on", str(file_id), url_for("split_page"))

    @app.get("/activity")
    def activity():
        """What Reefarr is doing and what it has done, newest first, out of the records its
        parts keep (activitypage). Asks Sonarr nothing. ?show= is one of activitypage.PARTS or
        every part, and ?page= is read as a number or as page 1; neither is ever echoed."""
        cfg = _read_config(config_path)
        return render_template("activity.html", ap=activitypage.page(
            cfg, downloads.utcnow(), request.args.get("show"), request.args.get("page")))

    @app.get("/fallback")
    def fallback_page():
        """What the quality fallback is doing, what its last run found, and what it grabbed.
        Reads config.yml and .fallback.json and asks Sonarr nothing, so it draws with Sonarr
        down. ?asked= and ?off= are only ever matched as present, never echoed."""
        cfg = _read_config(config_path)
        return render_template("fallback.html", fb=_fallback_page(cfg, downloads.utcnow()),
                               asked_now=request.args.get("asked") is not None,
                               refused_off=request.args.get("off") is not None,
                               refused_write=request.args.get("unwritten") is not None)

    @app.post("/fallback/run")
    def fallback_run():
        """Leave "run now" for the fallback container, which looks every few seconds. Nothing is
        left while it's switched off: the container clears a note it finds then, and the page
        says to switch it on first rather than claiming a run is coming."""
        cfg = _read_config(config_path)
        if not cfg.fallback.enabled:
            return redirect(url_for("fallback_page", off=1), code=303)
        if not fallback.ask(cfg.fallback_file):
            return redirect(url_for("fallback_page", unwritten=1), code=303)
        return redirect(url_for("fallback_page", asked=1), code=303)

    def _source_types(cfg, form) -> list[str]:
        """Which types the form offers. A paid source appears once its login is
        set — offering CuriosityStream to somebody who has never entered a
        password produces a series that validates, saves, and then fails every
        download, which is a worse outcome than not being offered it.

        A type already chosen in the entry being edited is always offered,
        whatever the credentials say. Dropping it from the <select> would make
        the next save silently rewrite that source as whichever type happened to
        be first in the list.

        In the order the reader sees them, by the name the <select> shows.
        """
        chosen = {value for key, value in form.items() if key.endswith("_type")}
        paid = _paid_types()
        return [
            name for name in sorted(REGISTRY, key=lambda n: _type_name(n).casefold())
            if name in chosen
            or name not in paid
            or credentials.status(cfg.credentials_file, paid[name])["set"]
        ]

    def _stored_patterns(mode, series) -> dict:
        """Each stored source's title_regex by row number, for its card to show.

        Read off config.yml rather than the form, which never carries one
        (_parse_source), so a refused save's redraw still shows what a save
        would keep. Nothing on an add, and nothing for a file that can't be
        read: the page that says so is drawn either way.
        """
        if mode != "edit":
            return {}
        try:
            entry = get_series_entry(config_path, series.get("tvdbId"))
        except (NotYaml, OSError):
            return {}
        return {i: source["title_regex"]
                for i, source in enumerate((entry or {}).get("sources") or [], start=1)
                if isinstance(source, dict) and isinstance(source.get("title_regex"), str)}

    def _render_form(mode, series, form, error=None, verdicts=None, blocking=False, status=200):
        cfg = _read_config(config_path)
        # enough rows for what's configured, plus one to grow into
        used = max((int(k[1:].split("_")[0]) for k in form if k.startswith("s") and k[1:2].isdigit()), default=1)
        return render_template(
            "series_form.html",
            mode=mode,
            series=series,
            form=form,
            error=error,
            verdicts=verdicts,
            blocking=blocking,
            source_count=max(2, min(used + 1, MAX_SOURCES)),
            source_types=_source_types(cfg, form),
            kinds={name: REGISTRY[name] for name in REGISTRY},
            type_name=_type_name,
            field_types=_FIELD_TYPES,
            patterns=_stored_patterns(mode, series),
            checks=_row_checks(form, verdicts),
            player_clients=ytdlopts.PLAYER_CLIENTS,
            # the types whose playback check failing points at a login
            login_types=sorted(_paid_types()),
            catalogue_limit=cfg.catalogue_limit,
            check_depth=validate.CHECK_DEPTH,
            ytdl_format=cfg.ytdl_format,
        ), status

    def _save(mode, tvdb_id, write):
        """Shared by add and edit: parse, validate, then write. mode is the
        form's ("add" or "edit"), which is what a refusal is drawn in.

        Validation runs before the write and can stop it. A resolvable address
        with nothing behind it doesn't stop it twice — see _validate_sources for
        why junior-vets has to remain savable.
        """
        cfg, sonarr = _load(config_path)
        series = sonarr.series_by_tvdb(tvdb_id)
        if series is None:
            abort(404)

        # what the write would say, said before the listings and probes below
        # rather than after them: a form opened before a key went in twice
        # (configwriter.check_editable). An add asks whether its own append
        # could be written too, which an edit's swap can't be asked before the
        # entry is known.
        try:
            check_editable(config_path, adding=(mode == "add"))
        except NotYaml as exc:
            return _render_form(mode, series, request.form, error=_unwritable(exc), status=400)

        # ...and so is a stored entry the form can't draw whole. The write
        # rewrites the entry from what was posted, so a source past the last
        # rendered row (_unshowable_sources) or a key on one with no field
        # (_unshowable_keys) would go without a word. Asked of the stored
        # entry, which is None for an add, and never of the post.
        stored = get_series_entry(config_path, tvdb_id)
        refusal = _form_refusal(stored)
        if refusal:
            return _render_form(mode, series, request.form, error=refusal, status=400)

        try:
            entry = _entry_from_form(tvdb_id, request.form, stored)
        except ValueError as exc:
            return _render_form(mode, series, request.form, error=str(exc), status=400)

        if not request.form.get("confirm"):
            verdicts, blocking, warning = _validate_sources(entry, cfg, series["title"])
            if blocking or warning:
                return _render_form(mode, series, request.form, verdicts=verdicts,
                                    blocking=blocking, status=400 if blocking else 200)

        try:
            write(entry)
        except NotYaml as exc:
            return _render_form(mode, series, request.form, error=_unwritable(exc), status=400)
        except ValueError as exc:
            return _render_form(mode, series, request.form, error=str(exc), status=400)
        # the index page's banner keys are past tense, the form's modes are not
        saved = "added" if mode == "add" else "edited"
        return redirect(url_for("index", **banners.seal(**{saved: series["title"]})))

    def _grab_carry(info: dict, url: str, stored: dict, source: str) -> dict:
        """Everything the queue needs about the video, as form fields.

        Carried through the second step rather than re-probed, because the
        reader has already been shown these values and a second probe can
        answer differently — a different format, a different client, a video
        edited in the seconds between. What they agreed to is what gets queued.

        None of it is trusted for anything but the filename and the request.
        The address is validated again on the way out (grab_url), and the rest
        only ever reaches naming.release_name.
        """
        return {
            "url": url,
            "video_title": info.get("title") or "",
            "video_id": _handle(info.get("id")),
            "duration": info.get("duration") or "",
            "height": info.get("height") or "",
            "vcodec": info.get("vcodec") or "",
            "acodec": info.get("acodec") or "",
            "has_drm": "1" if info.get("has_drm") else "",
            # carried like the rest, because the re-drawn step renders the same
            # table: grab_queue read a `posted` field the carry never emitted,
            # so pressing "Use this series" blanked the Posted row while Title
            # and Length survived — the one value on that table that silently
            # disagreed with the one above it
            "posted": _posted(info.get("upload_date")),
            "source": _handle(source, "manual"),
            "player_client": stored.get("player_client", ""),
        }

    def _kept(value) -> str:
        """A carried value, trimmed and otherwise left alone.

        Not _text, which is a *sort key* and casefolds — right for comparing two
        rows, wrong for anything that travels. Folding a YouTube id is not
        cosmetic: it is the second half of the staging ledger's key
        ("youtube:x14GvmeM1hk"), so a folded one stops matching the file it was
        recorded against and the next run reads this grab's download as
        somebody else's and fetches over it.
        """
        return str(value if value is not None else "").strip()

    def _grab_from_form(form) -> dict:
        """The carried fields back off the form, typed."""
        return {
            "url": form.get("url") or "",
            "video_title": _kept(form.get("video_title")),
            "video_id": _handle(form.get("video_id")),
            "duration": _whole(form.get("duration")) if form.get("duration") else None,
            "height": _whole(form.get("height")) if form.get("height") else None,
            "vcodec": _kept(form.get("vcodec")) or None,
            "acodec": _kept(form.get("acodec")) or None,
            "has_drm": bool(form.get("has_drm")),
            "posted": _kept(form.get("posted")),
            "source": _handle(form.get("source"), "manual"),
            # not free text either: it is spliced into yt-dlp's extractor_args
            "player_client": _handle(form.get("player_client")),
        }

    def _grab_carry_back(carried: dict) -> dict:
        """The typed carry dict as form fields again, for a re-drawn step.

        Round-tripping rather than keeping the raw form: what goes back out is
        what _grab_from_form read, so a field that failed to parse on the way
        in cannot come back looking valid on the way out.
        """
        return {
            "url": carried["url"],
            "video_title": carried["video_title"],
            "video_id": carried["video_id"],
            "duration": carried["duration"] if carried["duration"] is not None else "",
            "height": carried["height"] if carried["height"] is not None else "",
            "vcodec": carried["vcodec"] or "",
            "acodec": carried["acodec"] or "",
            "has_drm": "1" if carried["has_drm"] else "",
            "posted": carried["posted"],
            "source": carried["source"],
            "player_client": carried["player_client"],
        }

    def _grab_episode(value) -> tuple[int | None, int | None]:
        """"2:6" as (2, 6), and anything else as (None, None).

        The select's own values are the only ones this ever sees in practice,
        but it is a form field and the page has no auth, so a pair that isn't
        two whole numbers is refused rather than crashing the route.
        """
        season, _, number = str(value or "").partition(":")
        try:
            return int(season), int(number)
        except (TypeError, ValueError):
            return None, None

    def _render_grab(video=None, carry=None, series_options=None, chosen_tvdb=None,
                     episode_options=None, chosen_episode=None, typed="",
                     problem=None, asked_problem=None, forget_problem=None,
                     status=200):
        """The page, in whichever of its two states.

        The waiting list and the outcomes are read on every render rather than
        passed in, because both change in the other container and a page that
        cached them would show a grab as queued for as long as somebody left
        the tab open. The download queue's section is too, for the same
        reason, and so are the banners after a cancel or a forgive, which are
        checked against the files (_ask_banner). `asked_problem` is a cancel or
        a forgive refused, which "Nothing was queued" would misdescribe.
        `forget_problem` is a Drop it the file would not take.

        That render is the answer to a POST and reads the request's query string
        like any other, and the query is hostile: a form on another page can aim
        one at an address carrying dropped, gone or queued. A banner saying the
        grab is gone, beside the error saying it is not, is the lie this error
        exists to avoid, so a failed Drop is shown with none of them. The same goes
        for `problem`: "Nothing was queued" beside a Queued banner is a page that
        contradicts itself, and this render answers /grab/queue?queued=1 as
        readily as any other.
        """
        cfg = _config_or_none()
        now = downloads.utcnow()
        view = _read_queue(cfg, now)
        path = _queue_path(cfg)
        asked = None
        if path is not None:
            asks = downloads.asks_file_for(path)
            for kind, param in (("cancel", "cancelling"), ("forgive", "forgiving")):
                if request.args.get(param):
                    asked = _ask_banner(view, asks, kind, request.args[param], cfg)
                    break
        # a failed Drop, or a paste that was not queued, is shown with none of them
        banners = {} if forget_problem or problem else {
            "queued": request.args.get("queued"), "dropped": request.args.get("dropped"),
            "gone": request.args.get("gone")}
        return render_template(
            "grab.html",
            video=video, carry=carry or {},
            series_options=series_options or [], chosen_tvdb=chosen_tvdb,
            episode_options=episode_options or [], chosen_episode=chosen_episode,
            typed=typed, problem=problem,
            queued=banners.get("queued"), dropped=banners.get("dropped"),
            gone=banners.get("gone"),
            pending=_grab_pending(), outcomes=manualgrab.outcomes(_manual_file()),
            downloads_section=_downloads_page(view, cfg, now),
            queue_on=downloads.enabled(cfg),
            asked=asked, asked_problem=asked_problem, forget_problem=forget_problem,
        ), status

    def _config_or_none():
        """config.yml, or None where it won't load: the grab page renders over a
        broken one, which is why _manual_file has a fallback too. None is what
        _queue_path reads as "use _DOWNLOADS_FILE"."""
        try:
            return _read_config(config_path)
        except Exception:
            return None

    def _manual_file():
        """Where the queue lives, off a config that may not load.

        A broken config.yml has to leave this page renderable — it is one of
        the few that says what is wrong — so the default stands in rather than
        the read being allowed to raise.
        """
        try:
            return _read_config(config_path).manual_file
        except Exception:
            return Config.manual_file

    def _grab_pending() -> list[dict]:
        """Queued grabs, each carrying the key its Drop button posts back.

        The key the grab sits under in the file, not one rebuilt from its
        fields: forget() pops by the file's key, and the file is hand-editable.
        """
        return [{**g, "key": key} for key, g in manualgrab.pending_keyed(_manual_file())]

    def _episode_options(sonarr, series_id: int, video_title: str) -> list[dict]:
        """One series' episodes, best guess first, as the select renders them."""
        episodes = sonarr.episodes(series_id)
        return [{"season": e.season, "number": e.number,
                 "title": e.title or f"Episode {e.number}",
                 "has_file": e.has_file, "key": f"{e.season}:{e.number}"}
                for e in manualgrab.rank_episodes(video_title, episodes)]

    @app.get("/grab")
    def grab():
        return _render_grab()[0]

    @app.post("/grab/look")
    def grab_look():
        """What is at that address, and what it is probably an episode of.

        The probe is the expensive part and it happens here, once, before
        anything is chosen — so the reader sees the real title before picking a
        series, and the client that answered is settled while somebody is still
        looking at the page. See manualgrab.probe_clients. It is asked under a
        wall clock (probe_within), in a child process that is killed when the
        budget runs out, because a host that hangs would otherwise hold this
        request for as long as five clients take between them, and one that
        never stops sending would hold this process's memory for as long as it
        kept on.

        With manual_grab.tenplay_login on, the child is told where the 10
        login is kept (manual_login_file), and gives it to the probe of an
        address that is exactly a 10 episode's. This process never reads it.
        """
        typed = request.form.get("url") or ""
        url, refused = grab_url(typed)
        if refused:
            # filled in again so a typo is corrected rather than retyped —
            # except where the value's problem *is* a credential in it, which
            # has no business going back into a value= on a page with no auth.
            # Same helper and same reasoning as the Sonarr address field.
            return _render_grab(typed=_typed_back(typed), problem=refused, status=400)

        cfg, sonarr = _load(config_path)
        try:
            info, stored, reason = manualgrab.probe_within(
                url, credentials_file=manual_login_file(cfg))
        except manualgrab.ProbeTimedOut as slow:
            # not "every client refused it": nobody was refused, nobody
            # answered. Saying the video is broken would send the reader off
            # to find another when the same address may be fine in a minute.
            # 504 rather than 400 because the fault is not in what was pasted.
            # The paste goes back in the box, and the message quotes nothing.
            # It does not say "nothing was queued" itself: grab.html puts that
            # in front of every problem, and saying it twice reads as two things.
            if slow.busy:
                why = "other look-ups are running. Try again in a minute"
            else:
                why = f"no answer from that address in {manualgrab.PROBE_BUDGET:g} seconds. Try again"
            return _render_grab(typed=typed, status=504, problem=f"{why}.")
        except manualgrab.ProbeFailed as fell:
            # the look-up broke, and nobody read the address and refused it,
            # so it is not "nothing could read that address": a host can make
            # a child die on purpose, and an honest one by accident, and
            # either way the fault is not in what was pasted. 502 for the
            # same reason the timeout is a 5xx. The paste goes back too.
            return _render_grab(typed=typed, status=502, problem=f"{fell.reason}.")
        if info is None:
            # every client refused it. The last refusal is the most specific
            # thing anybody has, and it is yt-dlp's own words rather than ours.
            # For a 10 address that had no login with it, those words don't say
            # what to change, so what is missing is named in front of them.
            wanted = _TENPLAY_LOGIN.get(login_wanted(cfg, url))
            return _render_grab(typed=typed, status=400,
                                problem=(f"{wanted}. " if wanted else "")
                                + f"no client could read that address: {reason}")

        library = sonarr.all_series()
        if not library:
            return _render_grab(typed=typed, status=400,
                                problem="Sonarr has no series to put it in")
        video_title = info.get("title") or ""
        ranked = manualgrab.rank_series(video_title, library)
        best = ranked[0]
        options = _episode_options(sonarr, best["id"], video_title)
        return _render_grab(
            video={"title": video_title, "url": url,
                   "length": _length(info.get("duration")),
                   "posted": _posted(info.get("upload_date"))},
            carry=_grab_carry(info, url, stored,
                              str(info.get("extractor_key") or "manual").casefold()),
            series_options=ranked, chosen_tvdb=best.get("tvdbId"),
            episode_options=options,
            chosen_episode=options[0]["key"] if options else None,
            typed=typed,
        )[0]

    @app.post("/grab/queue")
    def grab_queue():
        """Queue it, or re-draw this step against a different series.

        Two buttons, one route, because they post the same form and differ only
        in what happens next — and because a `restep` that went somewhere else
        would need every carried field spelled out twice.
        """
        carried = _grab_from_form(request.form)
        url, refused = grab_url(carried["url"])
        if refused:
            # the address came off this page's own hidden field, so this is
            # either a hand-built post or a page left open across an edit
            return _render_grab(problem=refused, status=400)

        _cfg, sonarr = _load(config_path)
        library = sonarr.all_series()
        video_title = carried["video_title"]
        ranked = manualgrab.rank_series(video_title, library)
        chosen = _whole(request.form.get("tvdb_id"))
        series = next((s for s in library if s.get("tvdbId") == chosen), None)
        if series is None:
            return _render_grab(problem="Sonarr does not have that series", status=400)

        # off the carry like everything else on this table, not re-derived from
        # a raw form field: _posted wants yt-dlp's YYYYMMDD and the carry holds
        # the formatted date, so asking it again turned a real date into ""
        video = {"title": video_title, "url": url,
                 "length": _length(carried["duration"]),
                 "posted": carried["posted"]}

        if request.form.get("restep"):
            options = _episode_options(sonarr, series["id"], video_title)
            return _render_grab(
                video=video, carry=_grab_carry_back(carried),
                series_options=ranked, chosen_tvdb=chosen,
                episode_options=options,
                chosen_episode=options[0]["key"] if options else None,
            )[0]

        season, number = _grab_episode(request.form.get("episode"))
        if season is None:
            return _render_grab(problem="pick an episode for it", status=400)
        episode = next((e for e in sonarr.episodes(series["id"])
                        if e.season == season and e.number == number), None)
        if episode is None:
            return _render_grab(problem="Sonarr does not have that episode", status=400)

        key = manualgrab.queue(_manual_file(), {
            "url": url, "tvdb_id": chosen, "season": season, "episode": number,
            "series_title": series.get("title") or "",
            "episode_title": episode.title or "",
            "video_title": video_title, "video_id": carried["video_id"],
            "duration": carried["duration"], "height": carried["height"],
            "vcodec": carried["vcodec"], "acodec": carried["acodec"],
            "has_drm": carried["has_drm"], "source": carried["source"],
            "ytdl": {"player_client": carried["player_client"]} if carried["player_client"] else {},
        })
        if key is None:
            # /config full or read-only: nothing is in the queue, so the redirect
            # and its banner would promise a fetch the loop cannot know about.
            # Not a redirect for the reason grab_forget gives: a reload of one
            # would keep saying something about a write that was never retried
            return _render_grab(
                problem="config directory is not writable.",
                status=500)
        return redirect(url_for("grab", queued="1"))

    @app.post("/grab/forget")
    def grab_forget():
        """Take back a queued grab the loop hasn't claimed yet.

        The banner follows what forget() did to the file, not the button having
        been pressed. The loop claims a grab within a few seconds of it being
        queued, so a page left open across that moment is showing a grab that
        is already downloading, and "Dropped" over it would be false.

        The key is a form field and is hostile: forget() only looks it up in a
        dict, so a key nothing was queued under is the same plain answer as a
        grab that has gone. `gone` and `dropped` are two params rather than one
        with a value because the template reads a present param as its cue.

        A third answer is not a redirect: when the file won't take the change
        the grab is still queued, and neither banner is true. It renders the
        page with an error and a 500, the way a cancel whose inbox can't be
        written does (_ask_the_loop), so a reload of the address afterwards
        doesn't keep saying something about a write that was never retried.
        """
        outcome = manualgrab.forget(_manual_file(), request.form.get("key") or "")
        if outcome == manualgrab.DROPPED:
            return redirect(url_for("grab", dropped="1"))
        if outcome == manualgrab.UNWRITABLE:
            return _render_grab(forget_problem="config directory is not writable",
                                status=500)
        return redirect(url_for("grab", gone="1"))

    def _ask_the_loop(kind: str, field: str, param: str, refused: str):
        """Shared by Cancel and Try it again: validate, ask, redirect.

        The field is held to the inbox's own rule before anything is read or
        written (downloads.ask_ok, which ask() applies again), so a value this
        page never drew changes nothing and says so with a 400, on the grab
        page, with the rail still marking it. This page has no auth in front
        of it and the inbox is read by a process running as root: nothing
        reaches the file on the strength of having been posted.

        Then a 404, writing nothing, unless there's a pump to take the ask
        (_pumped): with the queue switched off and nothing left in it, the
        page is meant to be the one from before the queue, and an inbox file
        nothing will ever read, written into /config by anyone who can reach
        the port, is not that. A tab left open while a switched-off queue
        drained is the innocent way here.

        Then the ask, and a redirect whose banner is worked out from the files
        on the way back (_ask_banner), not from having got this far.
        """
        ident = request.form.get(field) or ""
        if not downloads.ask_ok(kind, ident):
            return _render_grab(asked_problem=refused, status=400)
        cfg = _config_or_none()
        path = _queue_path(cfg)
        if path is None or not _pumped(_read_queue(cfg, downloads.utcnow()), cfg):
            abort(404)  # no queue, or nobody to ask: there's nothing this could do
        if not downloads.ask(downloads.asks_file_for(path), kind, ident):
            return _render_grab(asked_problem="the fetch loop's inbox is not writable", status=500)
        return redirect(url_for("grab", **{param: ident}, _anchor="downloads"))

    @app.post("/grab/downloads/cancel")
    def grab_cancel():
        """Skip a waiting download, or drop a waiting grab: the fetch loop does
        it within a few seconds, and only while it's still waiting. Keyed by
        the entry's own random id, never the episode's (downloads.py says why)."""
        return _ask_the_loop("cancel", "id", "cancelling",
                             "that is not a download this page listed")

    @app.post("/grab/downloads/forgive")
    def grab_forgive():
        """Try it again: forget a skipped video, so the next scan can match it."""
        return _ask_the_loop("forgive", "video", "forgiving",
                             "that is not a video this page listed")

    @app.get("/series/<int:tvdb_id>")
    def add_series_form(tvdb_id):
        cfg, sonarr = _load(config_path)
        series = sonarr.series_by_tvdb(tvdb_id)
        if series is None:
            abort(404)
        if any(spec.tvdb_id == tvdb_id for spec in cfg.series):
            return redirect(url_for("index", **banners.seal(already=series["title"])))
        try:
            check_editable(config_path, adding=True)
        except NotYaml as exc:
            # _load has just read the same file, so this is one only ruamel
            # refuses, or one it can't write this series into as YAML, and no
            # save from this form could be written. The page is drawn up front,
            # unlike the edit form's: that draws (it only reads the entry) and
            # refuses at Save, in the form, for a file that can't be written back
            # at all; for one that only an append can't, an edit saves, and the
            # page says so (ConfigNotAddable).
            if isinstance(exc, NotWritable) and exc.only_adding:
                raise ConfigNotAddable(str(exc)) from None
            raise ConfigUnwritable(str(exc)) from None
        return _render_form("add", series, {"s1_type": "iview"})[0]

    @app.post("/series/<int:tvdb_id>")
    def save_series(tvdb_id):
        # repeat_ok: a double-click is two of these, and the browser shows the answer to
        # the second. An identical one is the first click's own save, not a clash.
        return _save("add", tvdb_id,
                     lambda entry: add_series_entry(config_path, entry, repeat_ok=True))

    @app.get("/series/<int:tvdb_id>/edit")
    def edit_series_form(tvdb_id):
        """Change a series that's already tracked — which is mostly what you
        want when one is failing: a bigger catalogue limit, a min_duration, or
        a second source alongside the one that isn't finding anything."""
        _cfg, sonarr = _load(config_path)
        series = sonarr.series_by_tvdb(tvdb_id)
        try:
            entry = get_series_entry(config_path, tvdb_id)
        except NotYaml as exc:
            # _load has just read the same file, so this is one only ruamel
            # refuses. The form is filled from ruamel's reading of the entry,
            # and its save would be refused the same way.
            raise ConfigUnwritable(str(exc)) from None
        if entry is None:
            abort(404)  # not tracked — there's nothing to edit, only to add
        if series is None:
            # configured but gone from Sonarr. still editable: that's how you
            # fix a wrong tvdb_id, and the row on the index page says so too
            series = {"title": f"tvdb {tvdb_id}", "tvdbId": tvdb_id}
        # said on the page rather than only after Save changes, the way a key
        # written twice is: the rows it can't show aren't on the page to notice
        return _render_form("edit", series, _form_from_entry(entry),
                            error=_form_refusal(entry))[0]

    @app.post("/series/<int:tvdb_id>/edit")
    def save_series_edit(tvdb_id):
        return _save("edit", tvdb_id,
                     lambda entry: update_series_entry(config_path, tvdb_id, entry))

    return app
