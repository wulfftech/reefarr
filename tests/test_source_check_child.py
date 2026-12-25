"""The series form's Save checks its sources in a child process the web can
kill, the way the grab page's look-up is made (tests/test_grab_look_timeout.py)
and for the same reason. A check lists somebody else's address, and listed in
the web process, a host that answers 200 and then streams without end grew it
by hundreds of megabytes a second, for as long as the host kept sending, and the
save never answered.

Pinned here: each source is checked in a child (`reefarr check-one`), and a
save's sources share one wall clock, a source being started only while more
than half of it is left. A child past it is killed, with anything it started. A
check that ran and ended without a verdict stops the save, and one that was
never started warns, each saying which without naming the address, and what is
said under the rows never tells the reader to fix an address nothing looked at.
Every log line names the host alone. The children take the look-ups' places, so
the two are held to one count between them, and one that never answered counts
as having made every probe it was given. What crosses the pipe, and the child's
own request, are tests/test_check_child_answer.py.

The parent's cases are made with `python -c` stand-ins (a child that hangs,
beats, dies or answers what it is told to), since what is under test is what
the parent does with each. Where the case is the child's own, the real
`python -m reefarr check-one` runs against a stub yt_dlp put first on its
PYTHONPATH (stub_listing), so those run wherever the suite does, a box without
yt-dlp included. One test runs the real child and a real yt-dlp against a real
socket that never stops sending; it is marked realnet and skips where yt-dlp is
not installed.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from reefarr import credentials, manualgrab, playability, validate
from reefarr import web as web_module
from reefarr.playability import PER_SAVE
from reefarr.sources.base import Verdict

from test_check_child_answer import _full, _read
from test_grab_look_timeout import (BEAT, CRASH, GARBAGE, HANG, TOO_BIG, VIDEO,  # noqa: F401
                                    _beating, _ClockStartsWhen, _Host, _page_text, _slack, _stopped,
                                    _swallow, _wait_for, real_ytdlp)
from test_web import _FakeSonarr, web_client  # noqa: F401

ROOT = Path(__file__).resolve().parent.parent
YT = "https://www.youtube.com/@ZeeKayEducation/videos"
OTHER = "https://www.youtube.com/@HeroElementary/videos"
FORM = {"source_count": "1", "s1_type": "youtube", "s1_value": YT}
TWO = {**FORM, "source_count": "2", "s2_type": "youtube", "s2_value": OTHER}

# what the web calls a source check, as it imports it. web_client puts
# test_web's fake in its place, for the tests that are about the form
REAL_CHECK = web_module.check_source

# ── stand-ins for the child: what `python -m reefarr check-one` would be ──

# answers what it is told to, once it has read its request
ANSWERS = """
import sys
sys.stdin.buffer.read()
sys.stdout.write({answer!r})
"""

# answers, and then dies, which is not a check that finished
ANSWERS_THEN_DIES = ANSWERS + "sys.stdout.flush()\nsys.exit(1)\n"

# answers with the request it was given, as the summary
ECHOES = """
import json, sys
asked = json.loads(sys.stdin.buffer.read())
sys.stdout.write(json.dumps({"ok": True, "usable": True, "summary": json.dumps(asked), "titles": [],
    "counted": 0, "truncated": False, "mentions": None, "show_title": None, "show_matches": None,
    "playability": None}))
"""

# notes each request in the file it is given, then dies for an address on the
# channel @dies and answers the rest
RECORDS = """
import sys
asked = sys.stdin.buffer.read()
with open(sys.argv[1], "ab") as fh:
    fh.write(asked + b"\\n")
if b"/@dies/" in asked:
    sys.exit(1)
sys.stdout.write({answer!r})
"""


def _answer(**fields) -> str:
    """The answer a real child that found `fields` writes, made the way it makes it."""
    verdict = validate.Verdict(**{"ok": True, "usable": True, "summary": "youtube: listed 3 video(s)",
                                  "titles": ["Junior Vets | S1E1"], "counted": 3, "mentions": 1,
                                  **fields})
    return json.dumps(validate._carried(verdict))


def _child(monkeypatch, script, *args):
    """A stand-in where the real child would be started. The list returned
    gets one entry for each start."""
    starts: list = []

    def argv():
        starts.append(1)
        return [sys.executable, "-c", script, *args]
    monkeypatch.setattr(validate, "_child_argv", argv, raising=False)
    return starts


def _real_child(monkeypatch):
    """The real `python -m reefarr check-one`, started from the root of this
    checkout, which is what puts this reefarr on its path."""
    monkeypatch.chdir(ROOT)
    monkeypatch.setattr(validate, "_child_argv",
                        lambda: [sys.executable, "-m", "reefarr", "check-one"], raising=False)


@pytest.fixture(autouse=True)
def no_real_check(monkeypatch):
    """Nothing here starts the real child by accident: a test that wants one
    says which."""
    def refuse():
        raise AssertionError("a test started the real check child without meaning to")
    monkeypatch.setattr(validate, "_child_argv", refuse, raising=False)


@pytest.fixture
def quick(monkeypatch):
    # for a child that hangs: a hang costs the whole budget, so it is short
    monkeypatch.setattr(validate, "CHECK_BUDGET", 1.5, raising=False)


@pytest.fixture
def patient(monkeypatch):
    # for a child that answers: an answer that comes in time never spends the
    # budget, and a fresh interpreter takes seconds to start when other Python
    # sessions are busy
    monkeypatch.setattr(validate, "CHECK_BUDGET", 60, raising=False)


@pytest.fixture
def real_check(web_client, monkeypatch):
    """The series form with the check it really makes, and a series to save."""
    monkeypatch.setattr(web_module, "check_source", REAL_CHECK)
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Junior Vets", "monitored": True}]
    return web_client


def _check(body, number: int) -> str:
    """One source's check, as its card on the page reads: the slot under that
    card's address, up to the next field. `body` is a response or its HTML."""
    return _page_text(_slot(body, number))


def _slot(body, number: int) -> str:
    """The HTML of source `number`'s check, as _check reads it."""
    if not isinstance(body, str):
        body = body.get_data(as_text=True)
    slot = body.split(f'data-check="{number}">', 1)[1]
    return slot.split('<div class="slot slot-season"', 1)[0]


def _under_rows(resp) -> tuple[str, frozenset[str]]:
    """What the save's checks came to, above the form: whether it is the error
    of a save that stopped or the note of one Save anyway can pass, and its
    sentences, which these tests compare between saves and never read."""
    body = resp.get_data(as_text=True)
    block = body.split('<div class="verdicts">', 1)[1].split("</div>", 1)[0]
    found = re.search(r'<p class="(error|note)">(.*?)</p>', block, re.S)
    sentences = re.split(r"(?<=[.!?])\s+", _page_text(found.group(2)))
    return found.group(1), frozenset(s for s in sentences if s)


def _offers_save_anyway(resp) -> bool:
    return 'name="confirm" value="1"' in resp.get_data(as_text=True)


def _answered_with(client, monkeypatch, rows, form=None):
    """The form saved with each source's check answering one of ROWS, in order."""
    answers = [ROWS[row]() for row in rows]
    monkeypatch.setattr(web_module, "check_source", lambda *args, **kwargs: answers.pop(0))
    return client.post("/series/2", data=form or TWO)


# ── the save ─────────────────────────────────────────────────────────────────


def test_a_saves_check_runs_in_a_child_and_one_that_hangs_costs_the_save_its_budget(
        real_check, monkeypatch, quick):
    client, config_path, _ = real_check
    before = config_path.read_bytes()
    starts = _child(monkeypatch, HANG)

    started = time.monotonic()
    resp = client.post("/series/2", data=FORM)
    took = time.monotonic() - started

    text = _page_text(resp.get_data(as_text=True))
    assert starts == [1], "the source was checked inside the web process, which nothing can stop"
    assert took < _slack(1.5), f"held the save for {took:.1f}s against a 1.5s budget"
    assert resp.status_code == 400, "a check with no answer stops the save"
    assert ("youtube: could not be checked — it had no answer when this save's "
            "1.5 seconds ran out, so it was stopped") in text
    assert not _offers_save_anyway(resp)
    assert config_path.read_bytes() == before, "nothing was written"
    assert manualgrab._running == 0
    # what is said above the form is a stopped check's, not a refused address's:
    # nothing was learned about the address
    assert _under_rows(resp) == _under_rows(_answered_with(client, monkeypatch, ["stopped"], FORM))


def test_the_sources_of_one_save_share_its_clock(real_check, monkeypatch, quick):
    """Not a clock each: four sources that hang would be four budgets, and the
    page has to answer inside a reverse proxy's minute."""
    client, _, _ = real_check
    starts = _child(monkeypatch, HANG)

    started = time.monotonic()
    resp = client.post("/series/2", data=TWO)
    took = time.monotonic() - started

    text = _page_text(resp.get_data(as_text=True))
    assert took < _slack(1.5), f"took {took:.1f}s: each source had a clock of its own"
    assert starts == [1], "the second source was started after the save's time was up"
    assert "could not be checked" in _check(resp, 1)
    assert ("youtube: not checked — the sources above it used most of this save's 1.5 seconds, "
            "so it wasn't started" in _check(resp, 2))
    assert resp.status_code == 400, "the first source's check ran and had no answer"


def test_every_source_on_the_form_is_given_the_one_deadline(web_client, monkeypatch):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Junior Vets", "monitored": True}]
    deadlines: list = []

    def check(spec_type, options, deadline=None, **kwargs):
        deadlines.append(deadline)
        return validate.Verdict(ok=True, usable=True, summary="youtube: listed 0 video(s)", mentions=0)
    monkeypatch.setattr(web_module, "check_source", check)

    before = time.monotonic()
    client.post("/series/2", data=TWO)
    after = time.monotonic()

    assert len(deadlines) == 2 and deadlines[0] == deadlines[1], deadlines
    assert before + validate.CHECK_BUDGET <= deadlines[0] <= after + validate.CHECK_BUDGET


def test_what_the_real_child_finds_is_what_the_form_shows(real_check, monkeypatch, patient, stub_listing):
    """The whole protocol through the page: the real child lists through the
    stub, counts the mentions, and the form draws what it sent back."""
    client, config_path, _ = real_check
    _real_child(monkeypatch)
    stub_listing(entries=[{"id": f"v{i}", "title": f"Hero Elementary | Ep {i}",
                           "url": f"https://www.youtube.com/watch?v=v{i}"} for i in range(3)])

    resp = client.post("/series/2", data=FORM)

    text = _page_text(resp.get_data(as_text=True))
    assert resp.status_code == 200, text
    assert "youtube: listed 3 video(s)" in text
    card = _slot(resp, 1)
    assert 'class="verdict warn"' in card, "a warning, as the listing never names the series"
    mentions = _page_text(re.search(r'<div class="hint">(.*?)</div>', card, re.S).group(1))
    assert re.findall(r"\d+", mentions) == ["0", "3"] and "Junior Vets" in mentions, \
        "none of the three titles names the series"
    assert "Hero Elementary | Ep 2" in text
    assert _offers_save_anyway(resp)
    assert "tvdb_id: 2" not in config_path.read_text(encoding="utf-8")


def test_a_check_that_never_answered_counts_the_probes_it_was_given_as_made(
        real_check, monkeypatch, patient, tmp_path):
    """Two probes a save, tops, counted as they're made. A child that died may
    have made them before it did, so the next source is not handed a fresh
    pair, and the row that failed has no playback line of its own."""
    client, _, _ = real_check
    web_module.Config.load("config.yml").validate_playability = True
    asked = tmp_path / "asked"
    _child(monkeypatch, RECORDS.format(answer=_answer()), str(asked))

    resp = client.post("/series/2", data={**TWO, "s1_value": "https://www.youtube.com/@dies/videos"})

    requests = [json.loads(line) for line in asked.read_bytes().splitlines()]
    assert [r["probes"] for r in requests] == [PER_SAVE, 0]
    assert "youtube: could not be checked — the check stopped before it had an answer" in _check(resp, 1)
    assert [_slot(resp, n).count('<div class="verdict ') for n in (1, 2)] == [1, 1], \
        "each card has its row and no playback line"


def test_a_save_whose_checks_were_turned_away_warns_and_saves_anyway(real_check, monkeypatch):
    """Turned away because every place is taken, which any page on the LAN can
    keep up: nothing was asked of the address, so the form doesn't say to fix
    it, and Save anyway saves it rather than leaving a hand edit as the way."""
    client, config_path, _ = real_check
    monkeypatch.setattr(manualgrab, "MAX_PROBES", 0)
    starts = _child(monkeypatch, HANG)

    resp = client.post("/series/2", data=FORM)

    text = _page_text(resp.get_data(as_text=True))
    assert starts == []
    assert resp.status_code == 200, "a warning, not a refusal"
    assert ("youtube: not checked — other checks are already running, so this one "
            "wasn't started. Try again in a minute") in text
    assert _offers_save_anyway(resp)
    # said as a check that never started is, and not as a listing that warned
    said = _under_rows(resp)
    assert said[0] == "note"
    assert said == _under_rows(_answered_with(client, monkeypatch, ["unstarted"], FORM))
    monkeypatch.setattr(web_module, "check_source", REAL_CHECK)

    saved = client.post("/series/2", data={**FORM, "confirm": "1"})

    assert saved.status_code == 302
    assert "tvdb_id: 2" in config_path.read_text(encoding="utf-8")


# one row of each kind the form can be shown, made the way the check makes it
ROWS = {
    "refused": lambda: Verdict(ok=False, usable=False,
                               summary="youtube: listed nothing — check the URL points at a video listing"),
    "warned": lambda: Verdict(ok=True, usable=True, summary="youtube: listed 40 video(s)",
                              titles=["Hero Elementary"], counted=40, mentions=0),
    "stopped": lambda: validate._unanswered(
        "youtube", "could not be checked — it had no answer when this save's 45 seconds ran out, so "
                   "it was stopped"),
    "unstarted": lambda: validate._unstarted(
        "youtube", "not checked — other checks are already running, so this one wasn't started. "
                   "Try again in a minute"),
}

# what is said above the form for each kind of row, as said for two rows of
# that kind alone: an address to fix, a check to run again, a warning, and a
# check that never started
ALONE = [("refused", "refused"), ("stopped", "stopped"), ("warned", "warned"),
         ("unstarted", "unstarted")]


def test_each_kind_of_row_is_said_its_own_way_under_the_rows(web_client, monkeypatch):
    """The four are four different things to say, so the matrix below, which
    compares a save with the saves of each kind alone, is comparing something."""
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Junior Vets", "monitored": True}]

    said = [_under_rows(_answered_with(client, monkeypatch, rows)) for rows in ALONE]

    assert [kind for kind, _ in said] == ["error", "error", "note", "note"]
    assert len(set(said)) == 4


@pytest.mark.parametrize("rows, status, like", [
    (("refused", "stopped"), 400, [("refused", "refused")]),
    (("stopped", "refused"), 400, [("refused", "refused")]),
    (("stopped", "unstarted"), 400, [("stopped", "stopped")]),
    (("unstarted", "stopped"), 400, [("stopped", "stopped")]),
    (("warned", "unstarted"), 200, [("warned", "warned")]),
    (("warned", "warned"), 200, [("warned", "warned")]),
    (("unstarted", "unstarted"), 200, [("unstarted", "unstarted")]),
], ids=["refused-stopped", "stopped-refused", "stopped-unstarted", "unstarted-stopped",
        "warned-unstarted", "warned-warned", "unstarted-unstarted"])
def test_what_is_said_under_the_rows_is_about_what_stopped_the_form(web_client, monkeypatch, rows,
                                                                     status, like):
    """An address that was looked at and found wanting is the one to fix. A
    check with no answer says nothing about its address: one that ran is worth
    a second try, and one that never started is a warning Save anyway passes,
    said only where no listing warned.
    What is said is what the saves in `like` say, between them."""
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Junior Vets", "monitored": True}]

    resp = _answered_with(client, monkeypatch, rows)

    assert resp.status_code == status
    kind, said = _under_rows(resp)
    assert kind == ("error" if status == 400 else "note")
    assert _offers_save_anyway(resp) is (status == 200)
    alike = [_under_rows(_answered_with(client, monkeypatch, pair)) for pair in like]
    assert said == frozenset().union(*(sentences for _, sentences in alike))


# ── one check ────────────────────────────────────────────────────────────────


def test_an_answer_that_comes_in_time_is_the_verdict(monkeypatch, patient):
    verdict = _full()
    _child(monkeypatch, ANSWERS.format(answer=json.dumps(validate._carried(verdict))))

    assert _read(validate.check_within("youtube", {"url": YT})) == _read(verdict)
    assert manualgrab._running == 0


def test_a_check_past_its_time_is_killed_and_not_left_running(monkeypatch, quick, tmp_path):
    """The point of the child: what is given up on has to stop, because a check
    left going keeps its connection and its memory for as long as the host
    cares to send."""
    beat = tmp_path / "beat"
    beat.write_text("")
    _child(monkeypatch, BEAT, str(beat))
    clock = _ClockStartsWhen(monkeypatch, _beating(beat))

    verdict = validate.check_within("youtube", {"url": YT})

    assert clock.took() < _slack(1.5), "the budget did not end it"
    assert verdict.ok is False and "could not be checked" in verdict.summary
    assert beat.stat().st_size > 0, "precondition: the child ran"
    assert _stopped(beat), "the child was still running after the save gave up on it"
    assert manualgrab._running == 0


@pytest.mark.skipif(not hasattr(os, "killpg"), reason="process groups are POSIX")
def test_what_the_check_started_is_killed_with_it(monkeypatch, quick, tmp_path):
    beat = tmp_path / "beat"
    beat.write_text("")
    script = ("import subprocess, sys, time\n"
              "subprocess.Popen([sys.executable, '-c', %r, sys.argv[1]])\n"
              "time.sleep(60)\n" % BEAT)
    _child(monkeypatch, script, str(beat))
    _ClockStartsWhen(monkeypatch, _beating(beat))

    validate.check_within("youtube", {"url": YT})

    assert beat.stat().st_size > 0, "precondition: the grandchild ran"
    assert _stopped(beat), "the check's own child was left running"


@pytest.mark.parametrize("script, says", [
    (CRASH, "the check stopped before it had an answer; the log says why"),
    (GARBAGE, "the check stopped before it had an answer; the log says why"),
    (ANSWERS_THEN_DIES, "the check stopped before it had an answer; the log says why"),
    (TOO_BIG, "that address sent more than a check will hold, so it was not read"),
], ids=["crash", "garbage", "answer-then-crash", "too-big"])
def test_a_check_that_ended_without_a_verdict_stops_the_save_and_says_why(
        monkeypatch, patient, caplog, script, says):
    """Not a verdict on the address: nothing read it and said no. It stops the
    save as a check that fell over does. Exit status first: a child that
    answered and then died did not finish."""
    _child(monkeypatch, script.format(answer=_answer()) if "{answer" in script else script)

    with caplog.at_level("WARNING", logger=validate.log.name):
        verdict = validate.check_within("youtube", {"url": YT})

    assert (verdict.ok, verdict.usable, verdict.unanswered) == (False, False, True)
    assert verdict.summary == f"youtube: could not be checked — {says}"
    assert verdict.playability is None, "it was given no probes, so it made none"
    assert [r.getMessage() for r in caplog.records if "source check for" in r.getMessage()] != []
    assert manualgrab._running == 0


def test_a_check_that_cannot_be_started_says_so_and_only_warns(monkeypatch, caplog):
    """Nothing was asked of the address. A fault that stops every child
    starting would otherwise stop every save until somebody edits by hand."""
    monkeypatch.setattr(validate, "_child_argv", lambda: ["/no/such/interpreter"], raising=False)

    verdict = validate.check_within("youtube", {"url": YT}, probes=PER_SAVE)

    assert (verdict.ok, verdict.usable, verdict.unanswered) == (True, False, True)
    assert verdict.summary == "youtube: not checked — the check could not be started; the log says why"
    assert verdict.playability is None, "nothing was started, so nothing was probed"
    assert manualgrab._running == 0


@pytest.mark.parametrize("script, probes, spent", [
    (CRASH, PER_SAVE, PER_SAVE),
    (CRASH, 1, 1),
    (CRASH, 0, None),
    (CRASH, None, None),
    (HANG, PER_SAVE, PER_SAVE),
    (TOO_BIG, 1, 1),
], ids=["crash-given-2", "crash-given-1", "crash-given-0", "crash-given-none", "hang-given-2",
        "too-big-given-1"])
def test_a_child_that_ran_and_never_answered_has_made_every_probe_it_was_given(
        monkeypatch, quick, script, probes, spent):
    _child(monkeypatch, script)

    verdict = validate.check_within("youtube", {"url": YT}, probes=probes)

    if spent is None:
        assert verdict.playability is None
    else:
        assert (verdict.playability.state, verdict.playability.probed) == ("unchecked", spent)
    assert verdict.ok is False


def test_a_source_whose_turn_comes_after_the_saves_time_is_not_started(monkeypatch):
    starts = _child(monkeypatch, HANG)

    verdict = validate.check_within("youtube", {"url": YT}, probes=PER_SAVE, deadline=time.monotonic() - 1)

    assert starts == []
    assert (verdict.ok, verdict.usable, verdict.unanswered) == (True, False, True)
    assert verdict.summary == (f"youtube: not checked — the sources above it used most of this save's "
                               f"{validate.CHECK_BUDGET:g} seconds, so it wasn't started")
    assert verdict.playability is None
    assert manualgrab._running == 0


def test_a_source_is_started_only_while_more_than_half_the_saves_time_is_left(monkeypatch):
    """One stopped at the deadline has then had longer than all the sources
    above it together, so the time that ran out was its own. One whose turn
    comes later is not started and warns: blamed for time the sources above it
    used, a save of slow but healthy sources would stop the same way each time."""
    monkeypatch.setattr(validate, "CHECK_BUDGET", 60, raising=False)
    starts = _child(monkeypatch, ANSWERS.format(answer=_answer()))

    late = validate.check_within("youtube", {"url": YT}, deadline=time.monotonic() + 29)

    assert starts == [], "started with less than half of the save's time left"
    assert (late.ok, late.usable, late.unanswered) == (True, False, True)

    in_time = validate.check_within("youtube", {"url": YT}, deadline=time.monotonic() + 31)

    assert starts == [1], "not started with more than half of the save's time left"
    assert in_time.summary == "youtube: listed 3 video(s)"


def test_a_source_started_late_is_waited_on_for_what_is_left_of_the_saves_time(monkeypatch):
    """Not a whole budget of its own: started with half the save's time left, a
    source that waited a whole one would hold the page past a reverse proxy's
    minute. The share a source must have left to be started is set to none
    here, so that the wait can be told apart from a whole budget."""
    monkeypatch.setattr(validate, "CHECK_BUDGET", 60, raising=False)
    monkeypatch.setattr(validate, "_LEAST_LEFT", 0, raising=False)
    _child(monkeypatch, HANG)

    began = time.monotonic()
    verdict = validate.check_within("youtube", {"url": YT}, deadline=time.monotonic() + 1.5)
    took = time.monotonic() - began

    assert took < _slack(1.5), f"waited {took:.1f}s with 1.5s of the save left"
    assert verdict.summary == ("youtube: could not be checked — it had no answer when this save's "
                               "60 seconds ran out, so it was stopped")
    assert manualgrab._running == 0


def test_a_saves_checks_end_inside_a_reverse_proxys_minute_and_a_stalled_probe_fits_in_them():
    assert validate.CHECK_BUDGET <= 60, "past a reverse proxy's usual minute the page never arrives"
    assert validate.CHECK_BUDGET > 3 * playability.SOCKET_TIMEOUT, (
        "a probe whose every read stalls is about three socket timeouts on YouTube, and one fits")


def test_the_child_is_asked_with_check_sources_arguments_and_told_to_outlive_its_time(
        monkeypatch, tmp_path):
    _child(monkeypatch, ECHOES)
    store = tmp_path / "credentials.json"

    verdict = validate.check_within(
        "youtube", {"url": YT, "catalogue_limit": 300}, limit=300, expect="Junior Vets",
        credentials_file=store, ytdl_defaults={"player_client": "android"}, probes=1,
        min_duration=900, deadline=time.monotonic() + 30)

    asked = json.loads(verdict.summary)
    lifetime = asked.pop("lifetime")
    assert asked == {"type": "youtube", "options": {"url": YT, "catalogue_limit": 300}, "limit": 300,
                     "expect": "Junior Vets", "credentials_file": str(store),
                     "ytdl_defaults": {"player_client": "android"}, "probes": 1, "min_duration": 900}
    assert 30 < lifetime <= 40, "ten seconds past the time it has, so its alarm never beats the kill"


def test_the_child_is_told_where_the_login_is_and_never_what_it_is(monkeypatch, patient, tmp_path):
    store = tmp_path / "credentials.json"
    credentials.save(store, "curiositystream", "someone@example.invalid", "hunter2-password")
    asked = tmp_path / "asked"
    _child(monkeypatch, RECORDS.format(answer=_answer()), str(asked))

    validate.check_within("curiositystream", {"series": "1234"}, credentials_file=store)

    sent = asked.read_bytes()
    assert json.loads(sent)["credentials_file"] == str(store)
    assert b"hunter2-password" not in sent and b"someone@example.invalid" not in sent


# an address with a login, a list id and a token in it, none of which a log
# line may carry
SECRET = "https://someone:hunter2@www.youtube.com/playlist?list=PLsecret&token=hunter2"


def _killed(monkeypatch):
    monkeypatch.setattr(validate, "CHECK_BUDGET", 1.5, raising=False)
    _child(monkeypatch, HANG)
    return {}


def _too_late(monkeypatch):
    _child(monkeypatch, HANG)
    return {"deadline": time.monotonic() - 1}


def _busy(monkeypatch):
    monkeypatch.setattr(manualgrab, "MAX_PROBES", 0)
    return {}


def _unstartable(monkeypatch):
    monkeypatch.setattr(validate, "_child_argv", lambda: ["/no/such/interpreter"], raising=False)
    return {}


def _ends(script):
    def child_that_ends(monkeypatch):
        monkeypatch.setattr(validate, "CHECK_BUDGET", 60, raising=False)
        _child(monkeypatch, script)
        return {}
    return child_that_ends


EVERY_WAY_A_CHECK_LOGS = {"killed": _killed, "too-late": _too_late, "busy": _busy,
                          "unstartable": _unstartable, "too-big": _ends(TOO_BIG), "died": _ends(CRASH)}


@pytest.mark.parametrize("way", list(EVERY_WAY_A_CHECK_LOGS))
def test_the_log_names_the_host_and_never_the_rest_of_the_address(monkeypatch, caplog, way):
    """The log is read by more people than the form is, and an address can
    carry a login and a token. Whichever way a check ends, what the web
    process says of it is the source's type and the address's host."""
    kwargs = EVERY_WAY_A_CHECK_LOGS[way](monkeypatch)

    with caplog.at_level("WARNING", logger=validate.log.name):
        validate.check_within("youtube", {"url": SECRET}, **kwargs)
    said = [r.getMessage() for r in caplog.records if r.name == validate.log.name]

    assert len(said) == 1, said
    assert "source check for youtube on www.youtube.com" in said[0], said
    assert not any(bit in said[0] for bit in ("someone", "hunter2", "PLsecret", "playlist")), said


@pytest.mark.parametrize("url, host", [
    ("http://ev\x1bc\x07il.example/x?token=hunter2", "ev?c?il.example"),
    ("http://a\x0bb\x0cc\x00d\x7fe\x85f\u2028g.example/", "a?b?c?d?e?f?g.example"),
    ("http://www.youtube.com was fine.example/", "www.youtube.com?was?fine.example"),
    ("http://" + "a" * 100_000 + ".example/", "a" * 253),
], ids=["escape-and-bell", "every-other-control", "spaces", "a-hundred-thousand-long"])
def test_the_host_a_log_line_names_is_what_prints_and_no_longer_than_a_dns_name(
        monkeypatch, caplog, url, host):
    """The form keeps an address as it was typed. A host that held a terminal's
    escapes, line separators or spaces would go into `docker logs` as it is, and
    one a hundred thousand characters long would be a line that long."""
    monkeypatch.setattr(manualgrab, "MAX_PROBES", 0)

    with caplog.at_level("WARNING", logger=validate.log.name):
        validate.check_within("youtube", {"url": url})
    said = [r.getMessage() for r in caplog.records if r.name == validate.log.name]

    assert len(said) == 1, said
    assert said[0].startswith(f"source check for youtube on {host} was not started"), repr(said[0][:400])
    assert said[0].isprintable(), repr(said[0][:400])


# ── the places ───────────────────────────────────────────────────────────────


def test_checks_and_look_ups_take_their_places_from_one_count(monkeypatch):
    """The places bound the web container's memory, MAX_PROBES children at
    MAX_CHILD_MEMORY each, whatever the children are for: a check finds a
    look-up's place taken, and a paste finds a check's."""
    monkeypatch.setattr(manualgrab, "MAX_PROBES", 1)
    monkeypatch.setattr(manualgrab, "PROBE_BUDGET", 3)
    monkeypatch.setattr(validate, "CHECK_BUDGET", 3, raising=False)
    monkeypatch.setattr(manualgrab, "_child_argv", lambda: [sys.executable, "-c", HANG])
    starts = _child(monkeypatch, HANG)

    look_up = threading.Thread(target=_swallow, args=(lambda: manualgrab.probe_within(VIDEO),))
    look_up.start()
    _wait_for(lambda: manualgrab._running == 1)
    began = time.monotonic()
    turned_away = validate.check_within("youtube", {"url": YT})
    took = time.monotonic() - began
    look_up.join(30)

    assert starts == [], "a check was started on top of a look-up, past the cap"
    assert took < 1, "a check past the cap waits for nothing"
    assert (turned_away.ok, turned_away.usable) == (True, False), "a warning: nothing was asked"
    assert turned_away.summary == ("youtube: not checked — other checks are already running, so this "
                                   "one wasn't started. Try again in a minute")

    check = threading.Thread(target=validate.check_within, args=("youtube", {"url": YT}))
    check.start()
    _wait_for(lambda: manualgrab._running == 1)
    with pytest.raises(manualgrab.ProbeTimedOut) as busy:
        manualgrab.probe_within(VIDEO)
    check.join(30)

    assert busy.value.busy, "a paste was started on top of a check, past the cap"
    assert manualgrab._running == 0


def test_a_check_turned_away_as_busy_has_made_no_probes(monkeypatch):
    """Nothing was started, so the save's probes are still the next source's:
    counted as made, a flood of pastes would leave a source that does get a
    place with none."""
    monkeypatch.setattr(manualgrab, "MAX_PROBES", 0)
    starts = _child(monkeypatch, HANG)

    verdict = validate.check_within("youtube", {"url": YT}, probes=PER_SAVE)

    assert starts == []
    assert verdict.playability is None


def test_a_place_is_given_back_however_the_check_ends(monkeypatch):
    monkeypatch.setattr(manualgrab, "MAX_PROBES", 1)

    def explode():
        raise RuntimeError("unforeseen")
    monkeypatch.setattr(validate, "_child_argv", explode, raising=False)

    for _ in range(3):
        with pytest.raises(RuntimeError, match="unforeseen"):
            validate.check_within("youtube", {"url": YT})

    assert manualgrab._running == 0


# ── the real child ───────────────────────────────────────────────────────────


STUB_YTDLP = '''
"""A yt_dlp with the two names reefarr imports from it, for a real check
child. It lists what TVG_STUB_INFO holds, once it has done what TVG_STUB_DO says."""
import json
import os
import sys
import time


class YoutubeDL:
    def __init__(self, opts=None):
        self.opts = opts or {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, url, download=False):
        do = os.environ.get("TVG_STUB_DO", "")
        if do == "hang":
            time.sleep(120)
        elif do == "noise":
            print("noise on stdout")
            sys.stdout.flush()
            os.write(1, b"raw noise on fd 1\\n")
        elif do == "grow":
            held = []
            while True:
                held.append(bytearray(8 * 1024 * 1024))
                time.sleep(0.02)
        return json.loads(os.environ.get("TVG_STUB_INFO", '{"entries": []}'))
'''


@pytest.fixture(scope="module")
def _listing_ytdlp_dir(tmp_path_factory):
    root = tmp_path_factory.mktemp("listing_ytdlp")
    pkg = root / "yt_dlp"
    pkg.mkdir()
    (pkg / "__init__.py").write_text(STUB_YTDLP, encoding="utf-8")
    (pkg / "utils.py").write_text("class DownloadError(Exception):\n    pass\n", encoding="utf-8")
    return root


@pytest.fixture
def stub_listing(_listing_ytdlp_dir, monkeypatch):
    """The stub first on the PYTHONPATH every child started from here inherits,
    so a child imports it whether or not the real yt-dlp is installed. Returns
    the call that says what it lists and what it does first."""
    path = os.environ.get("PYTHONPATH")
    monkeypatch.setenv("PYTHONPATH", str(_listing_ytdlp_dir) + (os.pathsep + path if path else ""))
    monkeypatch.delenv("TVG_STUB_DO", raising=False)
    monkeypatch.delenv("TVG_STUB_INFO", raising=False)

    def listing(entries=None, do=""):
        if do:
            monkeypatch.setenv("TVG_STUB_DO", do)
        if entries is not None:
            monkeypatch.setenv("TVG_STUB_INFO", json.dumps({"entries": entries}))
    return listing


def _request(**changes) -> bytes:
    request = {"type": "youtube", "options": {"url": YT}, "limit": 40, "expect": "Junior Vets",
               "credentials_file": None, "ytdl_defaults": None, "probes": None, "min_duration": None,
               "lifetime": 100}
    request.update(changes)
    return json.dumps(request).encode()


def _run(argv: list[str], request: bytes, timeout: float = 120) -> subprocess.CompletedProcess:
    return subprocess.run(argv, input=request, capture_output=True, cwd=ROOT, timeout=timeout)


CHECK_ONE = [sys.executable, "-m", "reefarr", "check-one"]


def test_check_one_answers_one_line_and_is_not_in_help(stub_listing, capsys):
    from reefarr import __main__ as cli

    done = _run(CHECK_ONE, _request(type="no-such-type"))

    assert done.returncode == 0, done.stderr
    assert len(done.stdout.splitlines()) == 1
    assert validate._verdict_from(done.stdout).summary == "unknown source type 'no-such-type'"

    with pytest.raises(SystemExit) as raised:
        cli.main(["--help"])
    assert raised.value.code == 0
    assert "check-one" not in capsys.readouterr().out


def test_the_answer_is_the_only_thing_on_the_real_childs_stdout(stub_listing):
    """yt-dlp and anything under it prints. It has to land in the log, not in
    the line the parent parses, or one chatty extractor is a broken form."""
    stub_listing(entries=[{"id": "v1", "title": "Junior Vets | S1E1",
                           "url": "https://www.youtube.com/watch?v=v1"}], do="noise")

    done = _run(CHECK_ONE, _request())

    assert done.returncode == 0, done.stderr
    verdict = validate._verdict_from(done.stdout)
    assert (verdict.summary, verdict.titles, verdict.mentions) == (
        "youtube: listed 1 video(s)", ["Junior Vets | S1E1"], 1)
    assert b"noise on stdout" in done.stderr and b"raw noise on fd 1" in done.stderr


def test_the_real_child_watches_its_own_size_with_the_real_ceiling(stub_listing):
    """The guard is tested with a fake size in test_grab_look_timeout.py; this
    is that the check child starts one, with MAX_CHILD_MEMORY, which the real
    thing can only trip where /proc exists."""
    script = ("import sys\n"
              "from reefarr import manualgrab, validate\n"
              "manualgrab.guard_memory = lambda limit: sys.stderr.write('guarding %d\\n' % limit)\n"
              "sys.exit(validate.check_child_main())\n")

    done = _run([sys.executable, "-c", script], _request())

    assert done.returncode == 0, done.stderr
    assert f"guarding {manualgrab.MAX_CHILD_MEMORY}".encode() in done.stderr


@pytest.mark.skipif(not os.path.exists("/proc/self/statm"), reason="the container's /proc")
def test_a_real_child_fed_without_end_is_ended_by_its_guard(stub_listing):
    """No fakes but the listing: a check that buffers without end (what a host
    streaming a page forever makes yt-dlp's generic extractor do) ends with the
    guard's own status, by watching its real size. The ceiling is lowered to
    60 MiB over where it starts, so the test costs the box no more than that."""
    stub_listing(do="grow")
    script = ("import sys\n"
              "from reefarr import manualgrab, validate\n"
              "manualgrab.MAX_CHILD_MEMORY = manualgrab._rss_bytes() + 60 * 1024 * 1024\n"
              "sys.exit(validate.check_child_main())\n")

    done = _run([sys.executable, "-c", script], _request(), timeout=60)

    assert done.returncode == manualgrab.CHILD_TOO_BIG, done.stderr
    assert done.stdout == b""


@pytest.mark.skipif(not hasattr(signal, "SIGALRM"), reason="alarm is POSIX")
def test_a_real_child_whose_parent_has_gone_ends_itself_at_its_lifetime(stub_listing):
    """The parent kills the group when the save's time is up. If the parent is
    itself gone (the web process killed mid-save), the alarm ends the child."""
    stub_listing(do="hang")

    began = time.monotonic()
    done = _run(CHECK_ONE, _request(lifetime=1))

    assert time.monotonic() - began < 60, "the alarm did not end it (the listing sleeps for 120s)"
    assert done.returncode == -signal.SIGALRM


@pytest.mark.realnet
def test_a_host_that_never_stops_sending_is_cut_off_and_let_go_of(real_ytdlp, monkeypatch):
    """The defect itself, with nothing faked: a YouTube source whose address
    answers 200 and streams without end, checked by the real child with a real
    yt-dlp. No read goes quiet, so nothing but the clock can end it, and the
    connection is dropped when it does, because the process holding it is gone.
    The host sends 6 MB a second, a fraction of what a LAN can, so the test
    costs this machine little whatever it runs on.

    The clock starts when the child is being fed, not when it is spawned: how
    long yt-dlp takes to import and connect is the machine's business."""
    _real_child(monkeypatch)
    monkeypatch.setattr(validate, "CHECK_BUDGET", 2, raising=False)
    host = _Host()
    clock = _ClockStartsWhen(monkeypatch, lambda: host.sent > 1_000_000)
    try:
        verdict = validate.check_within("youtube", {"url": host.url})
        took = clock.took()

        assert host.asked.is_set(), "precondition: the check reached the host"
        assert host.sent > 1_000_000, "precondition: it was being fed"
        assert took < _slack(2), f"answered after {took:.1f}s against a 2s budget"
        assert verdict.ok is False and "could not be checked" in verdict.summary
        assert host.dropped.wait(20), "the reader was still there after the save gave up"
        assert manualgrab._running == 0
    finally:
        host.close()
