"""/grab/look does not hold a web worker, or the web process's memory, for as
long as a host cares to keep it.

probe_clients() tries up to five YouTube player clients in turn. Called with
no timeout, a pasted address whose host hangs (or answers a byte at a time)
holds the request until every client has given up, and the page just spins.
yt-dlp's socket_timeout only bounds silence, so the bound the route needs is a
wall clock, and it has to cover all five clients between them rather than each
in turn.

And it has to bound the resource, not only the wait. A host that answers 200
and then streams a page without end never goes quiet, so a probe thread left to
end by itself past the budget outlives the page by as long as the host keeps
sending, and the web process grows by megabytes a second. So the probe is a
child process, killed at the budget.

The child is faked with `python -c` stand-ins that hang, beat, refuse or
answer, because "hangs" is the case under test and a real socket that never
answers is not something a suite can hold open politely. The hang tests wind
the budget down to a couple of seconds; nothing that expects an answer does,
and a test that needs the child to be running before its budget means anything
holds the clock back until it is (_ClockStartsWhen), because on a machine with
other Python sessions busy an interpreter takes seconds to start and the tests
have no business measuring that. Three tests use the real thing, a real
yt-dlp child against a real socket, because that is the case a fake would only
have re-described; they are marked realnet (`-m "not realnet"` leaves them
out of a busy run) and skip where yt-dlp is not installed.

The child's own protections (stdout kept for the answer, the alarm, the memory
guard) need a child that can import reefarr, and importing it imports
yt_dlp; they do not need the real one, since the probe is replaced. Those
tests run against a stub yt_dlp put on the child's PYTHONPATH (stub_ytdlp), so
they run wherever the suite does: the dev box that must not have yt-dlp
installed as much as the one that has.
"""

from __future__ import annotations

import html
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from helpers import queued_grabs
from reefarr import manualgrab
from reefarr import web as web_module

from test_web import _FakeSonarr, web_client  # noqa: F401

ROOT = Path(__file__).resolve().parent.parent
VIDEO = "https://www.youtube.com/watch?v=x14GvmeM1hk"

# ── stand-ins for the child: what `python -m reefarr probe-one` would be ──

HANG = "import time; time.sleep(60)"

# leaves a mark every 50ms in the file it is given, until it is killed, so that
# a test can tell whether it is still alive without asking the OS about pids
BEAT = """
import sys, time
while True:
    with open(sys.argv[1], 'a') as fh:
        fh.write('x')
    time.sleep(0.05)
"""

# five "clients" that each take 0.25s to refuse, 1.25s in a row
SLOW_REFUSALS = """
import sys, time, json
sys.stdin.buffer.read()
for _ in range(5):
    time.sleep(0.25)
sys.stdout.write(json.dumps({"info": None, "stored": {}, "reason": "not available"}))
"""

# answers at once, and shows what it was asked by putting the per-client
# timeout it received in the title
ANSWER = """
import sys, json
req = json.loads(sys.stdin.buffer.read())
sys.stdout.write(json.dumps({"info": {"title": "Mr Men, Mr Dizzy", "id": "x14GvmeM1hk",
    "duration": 437, "upload_date": "20220307", "extractor_key": "Youtube",
    "height": "t=%s" % req["timeout"]}, "stored": {"player_client": "android"}, "reason": ""}))
"""

REFUSAL = """
import sys, json
sys.stdin.buffer.read()
sys.stdout.write(json.dumps({"info": None, "stored": {}, "reason": "Private video"}))
"""

CRASH = "import sys; sys.stdin.buffer.read(); sys.stderr.write('boom\\n'); sys.exit(1)"
TOO_BIG = "import sys; sys.stdin.buffer.read(); sys.exit(3)"
GARBAGE = "import sys; sys.stdin.buffer.read(); sys.stdout.write('not json at all')"


def _child(monkeypatch, script, *args):
    """Put a stand-in where the real child would be started, and return the
    list every start is recorded in."""
    starts: list = []

    def argv():
        starts.append(1)
        return [sys.executable, "-c", script, *args]
    monkeypatch.setattr(manualgrab, "_child_argv", argv)
    return starts


@pytest.fixture(autouse=True)
def no_real_probe(monkeypatch):
    """Nothing here may start a real probe by accident and go to the network:
    a test that wants a child says which."""
    def refuse():
        raise AssertionError("a test started the real probe child without meaning to")
    monkeypatch.setattr(manualgrab, "_child_argv", refuse)


@pytest.fixture
def quick(monkeypatch):
    # for a child that hangs: a hang costs the whole budget, so it is short
    monkeypatch.setattr(manualgrab, "PROBE_BUDGET", 1.5)
    monkeypatch.setattr(manualgrab, "PROBE_SOCKET_TIMEOUT", 0.2)


@pytest.fixture
def patient(monkeypatch):
    # for a child that answers: an answer that comes in time never spends the
    # budget, so it can be generous, and has to be. A fresh interpreter takes
    # seconds to start when other Python sessions are busy
    monkeypatch.setattr(manualgrab, "PROBE_BUDGET", 15)
    monkeypatch.setattr(manualgrab, "PROBE_SOCKET_TIMEOUT", 0.2)


def _slack(budget: float) -> float:
    """The longest a call may take against `budget` and still have been cut off
    by it: the budget, then the kill, the reaping and the page. Scaled, so that
    a busy machine stretches both sides and a call that ignored the budget (the
    children here sleep for a minute) is still far outside it."""
    return budget * 2 + 3


class _ClockStartsWhen:
    """Holds the budget's clock back until `up()` is true.

    The budget starts when the parent waits on the child, which is before a
    fresh interpreter has finished starting, let alone imported yt-dlp and
    connected. What a hang test needs is a budget that runs out on a child that
    is doing what it does, so the parent's wait is made in short slices until
    `up()` says the child is at it (or `patience` runs out, and the test's own
    precondition then says so) and only then is the real wait made, with the
    real budget the code under test passed. `started` is when that was, so a
    test can measure what it means to. The reaping after the kill is not the
    budget and is left alone.
    """

    def __init__(self, monkeypatch, up, patience: float = 60):
        self.started: float | None = None
        calls: list = []
        real = subprocess.Popen.communicate

        def communicate(proc, input=None, timeout=None):
            calls.append(1)
            if len(calls) > 1:
                return real(proc, input, timeout=timeout)
            give_up = time.monotonic() + patience
            while not up() and time.monotonic() < give_up:
                try:
                    return real(proc, input, timeout=0.05)     # it ended by itself
                except subprocess.TimeoutExpired:
                    input = None        # already handed over by the first slice
            self.started = time.monotonic()
            return real(proc, input, timeout=timeout)
        monkeypatch.setattr(subprocess.Popen, "communicate", communicate)

    def took(self) -> float:
        assert self.started is not None
        return time.monotonic() - self.started


def _wait_for(condition, patience: float = 30) -> None:
    """Until `condition()` holds. It always does within a moment on an idle
    machine; a test that says what it is waiting for fails on the assertion
    after it, not on a guess at how long a busy one takes."""
    deadline = time.monotonic() + patience
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.01)


def _beating(path: Path):
    return lambda: path.exists() and path.stat().st_size > 0


def _series():
    _FakeSonarr.series = [{"tvdbId": 81339, "title": "Mr Men", "id": 423, "monitored": True}]
    _FakeSonarr.episodes_by_series_id = {423: []}


def _page_text(body: str) -> str:
    return html.unescape(" ".join(re.sub(r"<[^>]+>", " ", body).split()))


def _banners(body: str) -> list[tuple[str, str]]:
    """Every message the page leads with, in order, as (class, icon). A look-up
    that did not get as far as a video is one error and nothing beside it."""
    head = body.split("<script>")[0].split("<h1>")[0]
    return re.findall(r'<p class="(banner|note|error)"><svg class="i"><use href="#i-([a-z-]+)">',
                      head)


ONE_ERROR = [("error", "x")]


def _stopped(path: Path) -> bool:
    """True if what is writing to `path` has stopped, judged over a third of a
    second (it writes every 50ms)."""
    before = path.stat().st_size
    time.sleep(0.35)
    return path.stat().st_size == before


# ── the route ────────────────────────────────────────────────────────────


def test_a_probe_that_hangs_costs_the_budget_and_is_a_504(
        web_client, monkeypatch, quick):
    """A slow host is not a verdict on the video: a 5xx, not the 400 of a
    refusal, after a child was started (unlike a paste turned away as busy)."""
    client, config_path, _ = web_client
    _series()
    starts = _child(monkeypatch, HANG)

    started = time.monotonic()
    resp = client.post("/grab/look", data={"url": VIDEO})
    took = time.monotonic() - started

    body = resp.get_data(as_text=True)
    assert took < _slack(1.5), f"held the worker for {took:.1f}s against a 1.5s budget"
    assert resp.status_code == 504
    assert len(starts) == 1, "a look-up was started, and given up on"
    assert _banners(body) == ONE_ERROR
    assert VIDEO in html.unescape(body), "the paste goes back in the box to try again"
    cfg = web_module.Config.load(config_path)
    assert queued_grabs(cfg.manual_file) == []


def test_the_child_is_killed_at_the_budget_not_left_running(monkeypatch, quick, tmp_path):
    """The point of running the probe in a child: what is given up on must
    actually stop, because a probe left going would keep a connection and its
    memory for as long as the host cares to."""
    beat = tmp_path / "beat"
    beat.write_text("")
    _child(monkeypatch, BEAT, str(beat))
    clock = _ClockStartsWhen(monkeypatch, _beating(beat))

    with pytest.raises(manualgrab.ProbeTimedOut):
        manualgrab.probe_within(VIDEO)

    assert clock.took() < _slack(manualgrab.PROBE_BUDGET), "the budget did not end it"
    assert beat.stat().st_size > 0, "precondition: the child ran"
    assert _stopped(beat), "the child was still running after the page gave up"


@pytest.mark.skipif(not hasattr(os, "killpg"), reason="process groups are POSIX")
def test_what_the_child_started_is_killed_with_it(monkeypatch, quick, tmp_path):
    """The kill is of the group (yt-dlp can start an ffmpeg), by the child's
    own pid, so a grandchild does not outlive the page either."""
    beat = tmp_path / "beat"
    beat.write_text("")
    script = ("import subprocess, sys, time\n"
              "subprocess.Popen([sys.executable, '-c', %r, sys.argv[1]])\n"
              "time.sleep(60)\n" % BEAT)
    _child(monkeypatch, script, str(beat))
    _ClockStartsWhen(monkeypatch, _beating(beat))

    with pytest.raises(manualgrab.ProbeTimedOut):
        manualgrab.probe_within(VIDEO)

    assert beat.stat().st_size > 0, "precondition: the grandchild ran"
    assert _stopped(beat), "the child's own child was left running"


def test_the_budget_is_for_all_the_clients_not_each_of_them(web_client, monkeypatch):
    """Five clients that each take 0.25s to refuse cost 1.25s in a row. With a
    0.9s budget the route answers by then, so the budget is a total."""
    client, _, _ = web_client
    _series()
    monkeypatch.setattr(manualgrab, "PROBE_BUDGET", 0.9)
    starts = _child(monkeypatch, SLOW_REFUSALS)

    started = time.monotonic()
    resp = client.post("/grab/look", data={"url": VIDEO})
    took = time.monotonic() - started

    assert resp.status_code == 504
    assert took < _slack(0.9), f"took {took:.2f}s: the budget was applied per client"
    assert len(starts) == 1
    assert _banners(resp.get_data(as_text=True)) == ONE_ERROR


def test_the_child_is_asked_with_the_per_client_timeout(monkeypatch):
    _child(monkeypatch, ANSWER)

    info, stored, reason = manualgrab.probe_within(VIDEO)

    assert info["height"] == f"t={manualgrab.PROBE_SOCKET_TIMEOUT}"
    assert stored == {"player_client": "android"}, "the client that answered travels back"
    assert reason == ""


def test_every_client_is_asked_with_the_timeout_it_was_given(monkeypatch):
    """The child's half of it: whatever the parent says is yt-dlp's socket
    timeout reaches every one of the five probes."""
    seen: list = []

    def refusing(url, extra=None, timeout=None):
        seen.append(timeout)
        return None, "Private video"
    monkeypatch.setattr("reefarr.sources.base.probe_or_reason", refusing)

    answer = manualgrab.answer_probe(VIDEO, 7)

    assert seen == [7] * len(manualgrab.PLAYER_CLIENTS)
    assert answer["info"] is None and "Private video" in answer["reason"], (
        "a refusal that arrived in time is still yt-dlp's own words")


def _raising(exc):
    def probe(url, extra=None, timeout=None):
        raise exc
    return probe


def test_something_yt_dlp_raises_that_probe_or_reason_misses_is_a_refusal(monkeypatch):
    """probe_or_reason catches DownloadError only. A RequestError (a redirect
    to file:///) must not kill the child, and the answer is yt-dlp's own words,
    tidied the way any refused probe's are."""
    boom = type("RequestError", (Exception,), {"__module__": "yt_dlp.networking.exceptions"})
    monkeypatch.setattr("reefarr.sources.base.probe_or_reason",
                        _raising(boom("Unsupported url scheme: \"file\"")))

    answer = manualgrab.answer_probe(VIDEO, 5)

    assert answer["info"] is None and answer["stored"] == {}
    assert answer["reason"] == 'Unsupported url scheme: "file"'


@pytest.mark.parametrize("exc", [
    PermissionError(13, "denied", "/run/secret/cookies.txt"),
    ModuleNotFoundError("No module named 'yt_dlp'"),
    OSError(28, "No space left on device"),
    MemoryError(),
    KeyError("formats"),
])
def test_a_crash_that_is_not_yt_dlps_is_not_turned_into_a_refusal(monkeypatch, exc):
    """A full temp directory, a missing dependency or a bug in an extractor is
    the look-up's fault, not something the host said. Made into a refusal it
    would read as "nothing could read that address" on every paste; it has to
    end the child instead, so the parent says the look-up stopped."""
    monkeypatch.setattr("reefarr.sources.base.probe_or_reason", _raising(exc))

    with pytest.raises(type(exc)):
        manualgrab.answer_probe(VIDEO, 5)


def test_a_crash_reason_is_capped(monkeypatch):
    boom = type("RequestError", (Exception,), {"__module__": "yt_dlp.networking.exceptions"})
    monkeypatch.setattr("reefarr.sources.base.probe_or_reason",
                        _raising(boom("x" * 5000)))

    answer = manualgrab.answer_probe(VIDEO, 5)

    assert len(answer["reason"]) <= 300


def test_a_refusal_that_arrives_in_time_reaches_the_page(web_client, monkeypatch, patient):
    client, _, _ = web_client
    _series()
    _child(monkeypatch, REFUSAL)

    resp = client.post("/grab/look", data={"url": VIDEO})

    assert resp.status_code == 400, "a refusal is the one outcome that does blame the address"
    body = resp.get_data(as_text=True)
    assert _banners(body) == ONE_ERROR
    assert "Private video" in _page_text(body), "in yt-dlp's words"


def test_a_probe_that_answers_in_time_is_unaffected(web_client, monkeypatch, patient):
    client, config_path, _ = web_client
    _series()
    _child(monkeypatch, ANSWER)

    resp = client.post("/grab/look", data={"url": VIDEO})

    assert resp.status_code == 200
    assert "Mr Men, Mr Dizzy" in resp.get_data(as_text=True)
    cfg = web_module.Config.load(config_path)
    assert queued_grabs(cfg.manual_file) == [], "looking is not queueing"


@pytest.mark.parametrize("script, says", [
    (CRASH, "stopped before it had an answer"),
    (GARBAGE, "stopped before it had an answer"),
    (TOO_BIG, "more than a look-up will hold"),
])
def test_a_child_that_fell_over_is_the_lookups_fault_not_the_addresss(
        web_client, monkeypatch, patient, script, says):
    """It crashed, printed rubbish, or was stopped for its size. None of those
    is a refusal: nothing read the address and said no, so the status is a 5xx
    like the timeout's, not the 400 of a verdict on it, and the page gives the
    look-up's own reason. None may reach Flask as an
    exception either: a hostile paste must not be able to draw a traceback."""
    client, config_path, _ = web_client
    _series()
    _child(monkeypatch, script)

    resp = client.post("/grab/look", data={"url": VIDEO})

    body = resp.get_data(as_text=True)
    text = _page_text(body)
    assert resp.status_code == 502
    assert says in text
    assert _banners(body) == ONE_ERROR
    assert VIDEO in html.unescape(body), "the paste goes back in the box to try again"
    assert queued_grabs(web_module.Config.load(config_path).manual_file) == []
    assert manualgrab._running == 0


# the real probe_child_main and the real answer_probe in a real process, with
# only probe_clients replaced by something that raises what is named in RAISES:
# what the child does with it, and what the page then says, without a network
RAISING_CHILD = """
import sys
sys.path.insert(0, {root!r})
from reefarr import manualgrab
class RequestError(Exception):
    pass
RequestError.__module__ = "yt_dlp.networking.exceptions"
def probe(url, timeout=None):
    raise {raises}
manualgrab.probe_clients = probe
sys.exit(manualgrab.probe_child_main())
"""


@pytest.mark.parametrize("raises, status, says", [
    ("RequestError('Unsupported url scheme: file')", 400,
     "Unsupported url scheme: file"),
    ('PermissionError(13, "denied", "/run/secret/cookies.txt")', 502,
     "stopped before it had an answer"),
    ("ModuleNotFoundError('No module named yt_dlp')", 502,
     "stopped before it had an answer"),
])
def test_what_the_child_does_with_a_probe_that_raises_and_what_the_page_says(
        stub_ytdlp, web_client, monkeypatch, patient, raises, status, says):
    """A yt-dlp exception the probe let through is the host's refusal (400, its
    own words). Anything else is the look-up's fault (502), with no verdict on
    the address and no path or traceback on the page."""
    client, _, _ = web_client
    _series()
    monkeypatch.setattr(manualgrab, "PROBE_BUDGET", 60)
    _child(monkeypatch, RAISING_CHILD.format(root=str(ROOT), raises=raises))

    resp = client.post("/grab/look", data={"url": VIDEO})

    body = resp.get_data(as_text=True)
    text = _page_text(body)
    assert resp.status_code == status, text
    assert says in text
    assert _banners(body) == ONE_ERROR
    assert "Traceback" not in text and "/run/secret" not in text and "yt_dlp" not in text.replace(
        "Unsupported", "")
    assert manualgrab._running == 0


def test_an_answer_from_a_child_that_then_fell_over_is_not_believed(monkeypatch):
    """Exit status first. A child that wrote something and then died did not
    finish, and what it wrote is not an answer to act on."""
    script = """
import sys, json
sys.stdin.buffer.read()
sys.stdout.write(json.dumps({"info": {"title": "T"}, "stored": {}, "reason": ""}))
sys.stdout.flush()
sys.exit(1)
"""
    _child(monkeypatch, script)

    with pytest.raises(manualgrab.ProbeFailed, match="stopped before it had an answer"):
        manualgrab.probe_within(VIDEO)


def test_no_child_outlives_the_call_whatever_goes_wrong_in_it(monkeypatch, quick, tmp_path):
    """Not only the timeout: something unforeseen while waiting on the child
    (here, communicate raising) must still leave nothing running."""
    beat = tmp_path / "beat"
    beat.write_text("")
    _child(monkeypatch, BEAT, str(beat))
    real = subprocess.Popen.communicate
    calls: list = []

    def flaky(self, *args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            deadline = time.monotonic() + 60
            while not _beating(beat)() and time.monotonic() < deadline:
                time.sleep(0.02)      # let it start beating
            raise RuntimeError("unforeseen")
        return real(self, *args, **kwargs)
    monkeypatch.setattr(subprocess.Popen, "communicate", flaky)

    with pytest.raises(RuntimeError, match="unforeseen"):
        manualgrab.probe_within(VIDEO)

    assert beat.stat().st_size > 0, "precondition: the child ran"
    assert _stopped(beat), "the child was left running behind an exception"
    assert manualgrab._running == 0


def test_a_child_that_cannot_be_started_is_the_lookups_fault_in_words(
        web_client, monkeypatch, patient):
    client, _, _ = web_client
    _series()
    monkeypatch.setattr(manualgrab, "_child_argv", lambda: ["/no/such/interpreter"])

    resp = client.post("/grab/look", data={"url": VIDEO})

    assert resp.status_code == 502, "the look-up's fault, not a refusal of the address"
    assert "could not be started" in _page_text(resp.get_data(as_text=True))


def test_what_comes_back_is_cut_down_to_what_the_page_reads(monkeypatch):
    """A title comes off somebody else's page, and the answer is a few hundred
    bytes whatever the host sent."""
    script = """
import sys, json
sys.stdin.buffer.read()
sys.stdout.write(json.dumps({"info": {"title": "T" * 100000, "id": "i", "formats": [1] * 1000,
    "description": "d" * 100000, "duration": [1], "has_drm": True}, "stored": {"player_client": "bogus"},
    "reason": "r" * 100000}))
"""
    _child(monkeypatch, script)

    info, stored, reason = manualgrab.probe_within(VIDEO)

    assert set(info) == {"title", "id", "has_drm"}, "only what the page reads, and only plain values"
    assert len(info["title"]) <= 1000
    assert stored == {}, "a client the list does not have is not carried"
    assert len(reason) <= 300


# ── when several are running ─────────────────────────────────────────────


def test_a_place_is_free_again_as_soon_as_its_probe_is_killed(
        web_client, monkeypatch, quick):
    """The cap counts look-ups running, and a look-up that missed its budget is
    not running: it was killed. So a hostile host that never answers holds a
    place for the budget and no longer (a probe left on a thread would hold it
    for as long as the host kept sending, and six of them would lock the page
    until a restart)."""
    client, _, _ = web_client
    _series()
    monkeypatch.setattr(manualgrab, "MAX_PROBES", 1)
    _child(monkeypatch, HANG)
    assert client.post("/grab/look", data={"url": VIDEO}).status_code == 504

    _child(monkeypatch, ANSWER)
    monkeypatch.setattr(manualgrab, "PROBE_BUDGET", 15)
    resp = client.post("/grab/look", data={"url": VIDEO})

    assert resp.status_code == 200
    assert "Mr Men, Mr Dizzy" in resp.get_data(as_text=True)


def test_past_the_cap_a_paste_is_turned_away_without_starting_anything(monkeypatch):
    monkeypatch.setattr(manualgrab, "MAX_PROBES", 2)
    monkeypatch.setattr(manualgrab, "PROBE_BUDGET", 2)
    starts = _child(monkeypatch, HANG)
    holders = [threading.Thread(target=_swallow, args=(lambda: manualgrab.probe_within(VIDEO),))
               for _ in range(2)]
    for holder in holders:
        holder.start()
    deadline = time.monotonic() + 30
    while len(starts) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(starts) == 2, "precondition: both places are taken"

    began = time.monotonic()
    with pytest.raises(manualgrab.ProbeTimedOut) as refused:
        manualgrab.probe_within(VIDEO)
    turned_away_in = time.monotonic() - began
    for holder in holders:
        holder.join(30)

    assert refused.value.busy
    assert turned_away_in < 1, "a paste past the cap waits for nothing, not for the 2s budget"
    assert len(starts) == 2, "a third child was started on top of two"


def _swallow(call):
    try:
        call()
    except manualgrab.ProbeTimedOut:
        pass


def test_the_cap_holds_when_many_pastes_arrive_at_once(monkeypatch):
    """Web is threaded. A check and a start that are two steps let thirty
    simultaneous pastes all see room, so they are one, under a lock."""
    monkeypatch.setattr(manualgrab, "MAX_PROBES", 3)
    monkeypatch.setattr(manualgrab, "PROBE_BUDGET", 1.5)
    starts = _child(monkeypatch, HANG)
    outcomes: list = []
    gun = threading.Barrier(30)

    def paste():
        gun.wait()
        try:
            manualgrab.probe_within(VIDEO)
            outcomes.append("answered")
        except manualgrab.ProbeTimedOut as slow:
            outcomes.append("busy" if slow.busy else "timeout")

    threads = [threading.Thread(target=paste) for _ in range(30)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(15)

    assert len(starts) <= 3, f"{len(starts)} children started against a cap of 3"
    assert outcomes.count("busy") >= 27
    assert manualgrab._running == 0, "every place was given back"


def test_a_place_is_given_back_when_the_probe_raises(monkeypatch):
    """Whatever ends a look-up, including something unforeseen in here, the
    count comes back down, or the page locks itself out one paste at a time."""
    monkeypatch.setattr(manualgrab, "MAX_PROBES", 1)

    def explode():
        raise RuntimeError("unforeseen")
    monkeypatch.setattr(manualgrab, "_child_argv", explode)

    for _ in range(3):
        with pytest.raises(RuntimeError, match="unforeseen"):
            manualgrab.probe_within(VIDEO)

    assert manualgrab._running == 0


def test_the_lockout_a_hostile_page_can_cause_is_bounded_by_the_budget(
        web_client, monkeypatch, quick):
    """Pinned so it is a known limit and not a surprise: with every place taken
    by hosts that never answer, an honest paste is turned away as busy (504,
    plainly worded, nothing queued), and it works again when they have been
    killed."""
    client, config_path, _ = web_client
    _series()
    monkeypatch.setattr(manualgrab, "MAX_PROBES", 1)
    monkeypatch.setattr(manualgrab, "PROBE_BUDGET", 2.5)
    starts = _child(monkeypatch, HANG)
    holder = threading.Thread(target=_swallow, args=(lambda: manualgrab.probe_within(VIDEO),))
    holder.start()
    _wait_for(lambda: manualgrab._running == 1 and len(starts) == 1)

    locked_out = client.post("/grab/look", data={"url": VIDEO})
    assert locked_out.status_code == 504
    assert len(starts) == 1, "turned away as busy: no child of its own was started"
    assert _banners(locked_out.get_data(as_text=True)) == ONE_ERROR
    cfg = web_module.Config.load(config_path)
    assert queued_grabs(cfg.manual_file) == []

    holder.join(30)
    _child(monkeypatch, ANSWER)
    monkeypatch.setattr(manualgrab, "PROBE_BUDGET", 15)
    assert client.post("/grab/look", data={"url": VIDEO}).status_code == 200


def test_giving_up_and_refusing_are_logged_with_the_host_and_the_count(
        web_client, monkeypatch, quick, caplog):
    client, _, _ = web_client
    _series()
    _child(monkeypatch, HANG)
    monkeypatch.setattr(manualgrab, "MAX_PROBES", 1)
    secret = "https://www.youtube.com/watch?v=x14GvmeM1hk&token=hunter2"
    holder = threading.Thread(target=_swallow, args=(lambda: manualgrab.probe_within(secret),))

    with caplog.at_level("WARNING", logger="reefarr.manualgrab"):
        holder.start()
        _wait_for(lambda: manualgrab._running == 1)
        client.post("/grab/look", data={"url": secret})
        refused = [r.getMessage() for r in caplog.records]
        caplog.clear()
        holder.join(30)
        gave_up = [r.getMessage() for r in caplog.records]

    assert any("www.youtube.com" in m and "not started" in m and "1 look-ups" in m
               for m in refused), refused
    assert any("www.youtube.com" in m and "gave up" in m and "killed" in m
               for m in gave_up), gave_up
    assert not any("hunter2" in m or "token" in m for m in gave_up + refused), (
        "a pasted address's query string reached the log")


# ── the constants ────────────────────────────────────────────────────────


def test_the_real_constants_are_a_total_that_covers_more_than_one_client():
    """Not their values, which are the operator's call and are argued in the
    comment beside them, but their relation: a budget shorter than one
    client's own timeout would fail every slow-but-working paste, and one
    that reaches five of them adds up to the wait this exists to remove."""
    assert manualgrab.PROBE_BUDGET > manualgrab.PROBE_SOCKET_TIMEOUT
    assert manualgrab.PROBE_BUDGET < manualgrab.PROBE_SOCKET_TIMEOUT * len(manualgrab.PLAYER_CLIENTS)
    assert manualgrab.PROBE_BUDGET <= 60, "past a reverse proxy's usual minute the page never arrives"
    assert manualgrab.MAX_PROBES >= 2, "one paste in flight and one more must not lock out the next"
    assert manualgrab.MAX_PROBES <= 8, "every place is a process, and a hostile paste fills them all"
    assert manualgrab.MAX_CHILD_MEMORY >= 256 * 1024 * 1024, (
        "yt-dlp on a big page is well over a hundred megabytes; a ceiling under that fails honest pastes")
    assert manualgrab.MAX_CHILD_MEMORY <= 1024 * 1024 * 1024, (
        "every place may hold this much at once; a ceiling in gigabytes is no guard on a small server")


# ── the child's own limits ───────────────────────────────────────────────


@pytest.fixture
def start_guard():
    """manualgrab.guard_memory, with its watch ended and joined when the test
    is over: the thread otherwise lives for the whole pytest process, and
    conftest fails a test that leaves one running."""
    started = []

    def start(*args, **kwargs):
        stop = threading.Event()
        thread = manualgrab.guard_memory(*args, stop=stop, **kwargs)
        started.append((stop, thread))
        return thread

    yield start
    for stop, thread in started:
        stop.set()
        if thread is not None:
            thread.join(5)


def test_a_child_that_grows_past_its_ceiling_ends_itself(start_guard):
    died: list = []
    hit = threading.Event()

    def die(code):
        died.append(code)
        hit.set()
    thread = start_guard(1000, interval=0.01, rss=lambda: 5000, die=die)

    assert thread is not None
    assert hit.wait(10), "a child over its ceiling went on"
    assert died == [manualgrab.CHILD_TOO_BIG]


def test_a_child_under_its_ceiling_is_left_alone(start_guard):
    died: list = []
    thread = start_guard(1000, interval=0.01, rss=lambda: 10, die=lambda code: died.append(code))
    time.sleep(0.15)

    assert thread is not None and thread.is_alive()
    assert died == []


@pytest.mark.skipif(not os.path.exists("/proc/self/statm"), reason="the container's /proc")
def test_a_real_process_that_grows_is_ended_by_the_real_guard(stub_ytdlp):
    """No fakes: a process that buffers without end (what a host streaming a page
    forever makes yt-dlp do) is ended with the guard's own status by watching
    its real size, well before it could take the box's memory."""
    script = """
import sys, time
from reefarr import manualgrab
manualgrab.guard_memory(manualgrab._rss_bytes() + 60 * 1024 * 1024, interval=0.02)
held = []
while True:
    held.append(bytearray(8 * 1024 * 1024))
    time.sleep(0.02)
"""
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, cwd=ROOT, timeout=30)

    assert done.returncode == manualgrab.CHILD_TOO_BIG, done.stderr


def test_where_the_size_cannot_be_told_there_is_no_guard_and_no_crash():
    assert manualgrab.guard_memory(1000, rss=lambda: None) is None


@pytest.fixture(scope="module")
def _stub_ytdlp_dir(tmp_path_factory):
    """A yt_dlp package with the two names reefarr imports from it, the shape
    conftest stubs in-process. Anything that uses YoutubeDL for real fails loudly:
    a test that reaches it has stopped being about the child's own protections."""
    root = tmp_path_factory.mktemp("stub_ytdlp")
    pkg = root / "yt_dlp"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("""
class YoutubeDL:
    def __init__(self, *args, **kwargs):
        raise AssertionError('the stub yt_dlp was asked to do a real probe')
""", encoding="utf-8")
    (pkg / "utils.py").write_text("""
class DownloadError(Exception):
    pass
""", encoding="utf-8")
    return root


@pytest.fixture
def stub_ytdlp(_stub_ytdlp_dir, monkeypatch):
    """Put the stub first on the PYTHONPATH every child started from here
    inherits, so the child imports it whether or not the real yt-dlp is
    installed. The real one is left for the realnet tests, which ask for
    real_ytdlp instead."""
    path = os.environ.get("PYTHONPATH")
    monkeypatch.setenv("PYTHONPATH", str(_stub_ytdlp_dir) + (os.pathsep + path if path else ""))


@pytest.fixture(scope="module")
def real_ytdlp():
    """A child that can import what the real one imports, as the container's
    can. The suite stubs yt-dlp in-process (see conftest), and a child is a
    fresh interpreter with no stub, so this asks one."""
    done = subprocess.run([sys.executable, "-c", "import yt_dlp"], capture_output=True, cwd=ROOT)
    if done.returncode != 0:
        pytest.skip("yt-dlp is not installed for a child to import")


def _run_child(script: str, *, request: dict, timeout: float = 120):
    """The real probe_child_main in a real process, with the probe itself
    replaced by `script`'s fake. Run from the repo root, which is what puts
    reefarr on the child's path."""
    return subprocess.run([sys.executable, "-c", script], input=json.dumps(request).encode(),
                          capture_output=True, cwd=ROOT, timeout=timeout)


def test_the_answer_is_the_only_thing_on_the_childs_stdout(stub_ytdlp):
    """yt-dlp and anything under it prints. It has to land in the log, not in
    the line the parent parses, or one chatty extractor is a broken page."""
    script = """
import os, sys
from reefarr import manualgrab
def fake(url, timeout=None):
    print("noise on stdout")
    sys.stdout.flush()
    os.write(1, b"raw noise on fd 1\\n")
    return {"title": "T", "id": "i", "formats": [1] * 100, "description": "d" * 50000}, {}, ""
manualgrab.probe_clients = fake
sys.exit(manualgrab.probe_child_main())
"""
    done = _run_child(script, request={"url": VIDEO, "timeout": 5, "lifetime": 100})

    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {"info": {"title": "T", "id": "i"}, "stored": {}, "reason": ""}
    assert b"noise on stdout" in done.stderr and b"raw noise on fd 1" in done.stderr


def test_the_child_watches_its_own_size_with_the_real_ceiling(stub_ytdlp):
    """The guard itself is tested above with a fake size; this is that the child
    actually starts one, and with MAX_CHILD_MEMORY, since the real thing can only
    trip where /proc exists."""
    script = """
import sys
from reefarr import manualgrab
manualgrab.probe_clients = lambda url, timeout=None: (None, {}, "no")
manualgrab.guard_memory = lambda limit: sys.stderr.write("guarding %d\\n" % limit)
sys.exit(manualgrab.probe_child_main())
"""
    done = _run_child(script, request={"url": VIDEO, "timeout": 5, "lifetime": 100})

    assert done.returncode == 0, done.stderr
    assert f"guarding {manualgrab.MAX_CHILD_MEMORY}".encode() in done.stderr


@pytest.mark.parametrize("request_line", [b"", b"not json", b"[]", b'{"url": 5, "timeout": 1, "lifetime": 1}',
                                          b'{"url": "http://x/", "timeout": "soon", "lifetime": 1}'])
def test_a_request_that_is_not_one_is_refused_without_a_probe(stub_ytdlp, request_line):
    script = """
import sys
from reefarr import manualgrab
def never(url, timeout=None):
    raise AssertionError("probed")
manualgrab.probe_clients = never
sys.exit(manualgrab.probe_child_main())
"""
    done = subprocess.run([sys.executable, "-c", script], input=request_line,
                          capture_output=True, cwd=ROOT, timeout=120)

    assert done.returncode == 2
    assert done.stdout == b""


@pytest.mark.skipif(not hasattr(signal, "SIGALRM"), reason="alarm is POSIX")
def test_a_child_whose_parent_has_gone_ends_itself_at_its_lifetime(stub_ytdlp):
    """The parent kills the group at the budget. If the parent is itself gone
    (the web process killed mid-paste), the alarm is what ends the child."""
    script = """
import sys, time
from reefarr import manualgrab
manualgrab.probe_clients = lambda url, timeout=None: time.sleep(60)
sys.exit(manualgrab.probe_child_main())
"""
    began = time.monotonic()
    done = _run_child(script, request={"url": VIDEO, "timeout": 5, "lifetime": 1})

    assert time.monotonic() - began < 50, "the alarm did not end it (the probe sleeps for 60s)"
    assert done.returncode == -signal.SIGALRM


# ── hostile addresses ────────────────────────────────────────────────────


@pytest.mark.parametrize("pasted", [
    "file:///etc/passwd",
    "FILE:///C:/Windows/win.ini",
    "ftp://example.com/v.mp4",
    "javascript:alert(1)",
    "data:text/html,<script>alert(1)</script>",
    "//example.com/watch?v=x",
    "http:///no-host",
    "https://",
    "https://www.youtube.com/watch?v=x\nhttps://evil.example",
    "https://www.youtube.com/watch?v=" + "a" * 3000,
    "https://www.youtube.com/wat ch",
    "https://www.youtube.com/<script>",
])
def test_an_address_the_route_should_never_probe_is_never_probed(web_client, pasted):
    """The autouse guard raises if a child is started, so this only passes if
    the pasted-address checks refused it first."""
    client, _, _ = web_client
    _series()

    resp = client.post("/grab/look", data={"url": pasted})

    assert resp.status_code == 400
    assert "<script>alert" not in resp.get_data(as_text=True)


# ── the real thing ───────────────────────────────────────────────────────


class _Host:
    """A socket that speaks just enough HTTP to be a hostile page: it answers
    200 text/html, then sends 60 KiB every 10ms for as long as the other end
    reads, and notes when the other end goes away."""

    def __init__(self):
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(10)
        self.port = self.listener.getsockname()[1]
        self.asked = threading.Event()
        self.dropped = threading.Event()
        self.sent = 0
        threading.Thread(target=self._accept, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/x"

    def _accept(self):
        while True:
            try:
                conn, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        try:
            conn.settimeout(15)
            conn.recv(4096)
            self.asked.set()
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n\r\n")
            chunk = b"<p>" + b"a" * 60000 + b"</p>"
            while True:
                conn.sendall(chunk)
                self.sent += len(chunk)
                time.sleep(0.01)
        except OSError:
            self.dropped.set()      # reset or timed out: the reader is gone
        finally:
            conn.close()

    def close(self):
        self.listener.close()


@pytest.mark.realnet
def test_a_host_that_never_stops_sending_is_cut_off_and_let_go_of(real_ytdlp, monkeypatch):
    """The whole thing against the real child and a real yt-dlp and no fakes. The
    host answers 200 and streams without end, so no read ever goes quiet and
    socket_timeout never trips; the probe is abandoned at the budget as it must
    be, and the connection is then dropped, because the process holding it is
    gone. The server sees the reader go, which it would never do while a
    thread was still buffering.

    The budget's clock starts when the child is being fed, not when it is
    spawned: how long yt-dlp takes to import and connect is the machine's
    business, and the budget only has to outlast a child that is at it."""
    monkeypatch.undo()          # the autouse guard: this one wants the real child
    monkeypatch.setattr(manualgrab, "PROBE_BUDGET", 2)
    monkeypatch.setattr(manualgrab, "PROBE_SOCKET_TIMEOUT", 3)
    host = _Host()
    clock = _ClockStartsWhen(monkeypatch, lambda: host.sent > 1_000_000)
    try:
        with pytest.raises(manualgrab.ProbeTimedOut):
            manualgrab.probe_within(host.url)
        took = clock.took()

        assert host.asked.is_set(), "precondition: the probe reached the host"
        assert host.sent > 1_000_000, "precondition: it was being fed"
        assert took < _slack(2), f"answered after {took:.1f}s against a 2s budget"
        assert host.dropped.wait(20), "the reader was still there after the page gave up"
        assert manualgrab._running == 0
    finally:
        host.close()


@pytest.mark.realnet
def test_a_real_probe_of_a_direct_link_comes_back_through_the_child(real_ytdlp, monkeypatch):
    """The whole protocol, once, with nothing faked: the real child, a real
    yt-dlp, a real (local) address that is a video file."""
    monkeypatch.undo()
    monkeypatch.setattr(manualgrab, "PROBE_BUDGET", 120)     # an answer is expected; only a hang spends it
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(5)

    def serve():
        while True:
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            try:
                conn.settimeout(5)
                conn.recv(4096)
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp4\r\n"
                             b"Content-Length: 4\r\nConnection: close\r\n\r\nabcd")
            except OSError:
                pass
            finally:
                conn.close()
    threading.Thread(target=serve, daemon=True).start()
    try:
        info, stored, reason = manualgrab.probe_within(
            f"http://127.0.0.1:{listener.getsockname()[1]}/Some_Video.mp4")
    finally:
        listener.close()

    assert info is not None, reason
    assert info.get("title") == "Some_Video"
    assert stored == {}


@pytest.mark.realnet
def test_a_redirect_to_a_file_address_is_a_refusal_not_a_crash(
        web_client, real_ytdlp, monkeypatch):
    """A host answering 302 with Location: file:///etc/passwd reads as a 400
    refusal in yt-dlp's own words, never as a look-up that fell over: the real
    child, a real yt-dlp and a real socket. Which exception yt-dlp raises for it
    depends on the handler it picks (some builds give a DownloadError that
    probe_or_reason already catches, others a RequestError it does not), so this
    pins what the reader is told on whichever it is. The RequestError path
    itself is pinned by the answer_probe tests and by
    test_what_the_child_does_with_a_probe_that_raises_and_what_the_page_says.
    The file is not read either way."""
    client, _, _ = web_client
    _series()
    monkeypatch.setattr(manualgrab, "_child_argv", lambda: [sys.executable, "-m", "reefarr", "probe-one"])
    monkeypatch.setattr(manualgrab, "PROBE_BUDGET", 120)     # an answer is expected; only a hang spends it
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(5)

    def serve():
        while True:
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            try:
                conn.settimeout(5)
                conn.recv(4096)
                conn.sendall(b"HTTP/1.1 302 Found\r\nLocation: file:///etc/passwd\r\n"
                             b"Content-Length: 0\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
            finally:
                conn.close()
    threading.Thread(target=serve, daemon=True).start()
    try:
        resp = client.post("/grab/look",
                           data={"url": f"http://127.0.0.1:{listener.getsockname()[1]}/v"})
    finally:
        listener.close()

    body = resp.get_data(as_text=True)
    text = _page_text(body)
    assert resp.status_code == 400, text
    assert _banners(body) == ONE_ERROR
    assert "Traceback" not in text
