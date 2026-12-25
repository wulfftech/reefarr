"""Once a file's import has been sent to Sonarr, whatever goes wrong stops the file with its held
copy kept.

The import can take half an hour on a big file, and Sonarr recycles the original as soon as the
first piece lands. A call to Sonarr that failed in that time used to end the turn with nothing
written down: the next turn took the file for one that hadn't been touched, and cleared staging.
"""

from __future__ import annotations

import datetime as dt

import pytest

from reefarr.split import flow, state
from test_split_flow import _history, _imports, run  # noqa: F401


class Answered(Exception):
    """What requests raises for a call Sonarr answered with an error."""

    def __init__(self, status):
        super().__init__(f"{status} for url: http://sonarr:8989/api/v3/x")
        self.response = type("R", (), {"status_code": status})()


class Unanswered(Exception):
    """What requests raises for a call with no answer: `response` is there, and None."""

    response = None


def _stopped_with_its_copy(d, staging):
    (row,) = state.read(d.cfg.split_file)["stopped"]
    assert row["file_id"] == 116547 and row["episode_ids"] == [27662, 27663]
    assert (staging / ".split" / "116547" / "hold" / "original.mkv").read_bytes() == b"x" * 10
    assert row["held"], "the page is told where"
    assert state.read(d.cfg.split_file)["flight"] is None and _history(d) == []
    return row


def _fail(sonarr, monkeypatch, name, exc, sent=True):
    """Has `name` fail once the import has been sent (or from the start)."""
    real = getattr(sonarr, name)

    def call(*a, **k):
        if _imports(sonarr) or not sent:
            raise exc
        return real(*a, **k)

    monkeypatch.setattr(sonarr, name, call)


@pytest.mark.parametrize("name, exc, step", [
    ("command", Answered(500), "import"), ("command", Answered(404), "import"),
    ("command", ValueError("not json"), "import"),
    ("episode_rows", Unanswered(), "confirm"), ("episode_rows", Answered(503), "confirm"),
    ("episode_file", Unanswered(), "confirm"),
])
def test_a_call_that_fails_after_the_import_stops_the_file(run, monkeypatch, name, exc, step):  # noqa: F811
    d, sonarr, _, staging, _ = run
    _fail(sonarr, monkeypatch, name, exc)
    assert d.step() == "splitting"
    row = _stopped_with_its_copy(d, staging)
    assert row["step"] == step and type(exc).__name__ in row["why"]
    assert "http" not in row["why"], "never Sonarr's address"


def test_the_import_command_itself_failing_stops_the_file(run, monkeypatch):  # noqa: F811
    """No answer to it doesn't say Sonarr never got it."""
    d, sonarr, _, staging, _ = run
    _fail(sonarr, monkeypatch, "_post", Unanswered(), sent=False)
    d.step()
    assert _stopped_with_its_copy(d, staging)["step"] == "import"


def test_the_series_waits_and_the_file_isnt_split_again(run, monkeypatch):  # noqa: F811
    d, sonarr, _, staging, _ = run
    _fail(sonarr, monkeypatch, "episode_file", Answered(500))
    d.step()
    monkeypatch.undo()
    d.propose_all()
    assert not d.split_next(sonarr)
    assert len(_imports(sonarr)) == 1
    _stopped_with_its_copy(d, staging)


def test_a_look_at_the_import_with_no_answer_is_asked_again(run, monkeypatch):  # noqa: F811
    d, sonarr, _, staging, slept = run
    real, looks = sonarr.command, []

    def command(command_id):
        looks.append(command_id)
        if len(looks) < 3:
            raise Unanswered()
        return real(command_id)

    monkeypatch.setattr(sonarr, "command", command)
    d.step()
    assert len(looks) == 3 and slept.count(flow.POLL) == 2
    assert [h["result"] for h in _history(d)] == ["split"]


def test_an_import_that_never_answers_stops_the_file_after_its_time(run, monkeypatch):  # noqa: F811
    d, sonarr, _, staging, slept = run
    _fail(sonarr, monkeypatch, "command", Unanswered())
    d.step()
    assert slept.count(flow.POLL) == flow.IMPORT_TIMEOUT / flow.POLL
    assert _stopped_with_its_copy(d, staging)["step"] == "import"


def test_a_look_that_takes_long_to_give_up_counts_for_as_long(run, monkeypatch):  # noqa: F811
    """Each unanswered look can hang for the call's own timeout, and the half hour is the clock's."""
    d, sonarr, _, staging, slept = run
    now = [d.flow.clock()]
    monkeypatch.setattr(d.flow, "clock", lambda: now[0])

    def command(command_id):
        now[0] += dt.timedelta(minutes=1)
        raise Unanswered()

    monkeypatch.setattr(sonarr, "command", command)
    d.step()
    assert slept.count(flow.POLL) == flow.IMPORT_TIMEOUT / 60 - 1
    assert _stopped_with_its_copy(d, staging)["step"] == "import"


def test_a_failure_while_sonarr_is_away_is_still_written_down(run, monkeypatch):  # noqa: F811
    """Which episodes have no file can't be asked, and the row is written without it."""
    d, sonarr, _, staging, _ = run
    sonarr.status = ["failed"]
    _fail(sonarr, monkeypatch, "episode_rows", Unanswered())
    d.step()
    row = _stopped_with_its_copy(d, staging)
    assert row["without"] == [] and "failed" in row["why"]
