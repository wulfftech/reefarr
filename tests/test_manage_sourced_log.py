"""The stored scan's `sourced` list, read the way `added` is.

`sourced` is auto_source's log: one mapping per series it wired up, appended to
the stored scan so /manage can say what happened while nobody was watching. The
file is JSON on disk and hand-editable, and it is read before it is used like
every other list in it. Read as found, `"sourced": 5` would be a bare 500 on
/manage (the template takes its length), and auto_source's own append would
raise TypeError for anything that is not a list, which the loop's try swallows,
so the one thing that writes config.yml unattended would silently stop keeping
its log.

Read as far as it can be: a list of mappings, or none. What is kept of a list
with some bad entries is the good ones.
"""
from __future__ import annotations

import json
import re

import pytest

from reefarr import manage

from test_manage import _Sonarr, config_for, offer_row, report_with, series, sourcing_cfg, spec
from test_web import _manage_state, web_client  # noqa: F401


def logged(title="Gruen", tvdb_id=12, **kw):
    return {"ok": True, "title": title, "tvdb_id": tvdb_id, "detail": "iview gruen",
            "platform": "iview", "key": "gruen", "tracked": False,
            "at": "2026-09-01T10:00:00+00:00", **kw}


GOOD, ALSO_GOOD = logged("Aardvarks", 1), logged("Zoo Keepers", 2)

# every shape a hand edit can leave, and what of it is a log. The three lists
# that mix good and bad are the ones a "drop the field whole" fix would fail:
# that would forget what auto_source had already done.
HOSTILE = {
    "an int": (5, []),
    "a string": ("wired up", []),
    "a mapping": ({"title": "Gruen", "at": "2026-09-01T10:00:00+00:00"}, []),
    "a float": (1.5, []),
    "a bool": (True, []),
    "none": (None, []),
    "a list of non-mappings": (["gruen", 3, None, ["x"]], []),
    "an empty list": ([], []),
    "good entries among bad": ([GOOD, "bad", None, 7, ALSO_GOOD], [GOOD, ALSO_GOOD]),
    "only good entries": ([GOOD, ALSO_GOOD], [GOOD, ALSO_GOOD]),
}


def test_a_report_with_no_sourced_has_no_log():
    assert manage.sourced_log({}) == []


@pytest.mark.parametrize("stored, kept", HOSTILE.values(), ids=HOSTILE.keys())
def test_the_log_is_the_mappings_in_it(stored, kept):
    assert manage.sourced_log({"sourced": stored}) == kept


# ── auto_source writes it back ──────────────────────────────────────────────


def _source_once(tmp_path, stored):
    """One auto_source pass that writes one series, over a report whose
    `sourced` is `stored`. Returns what it left in the state file."""
    cfg = sourcing_cfg(tmp_path, spec(12, "iview"))
    config_path = config_for(tmp_path)
    report = report_with(candidates=[offer_row()])
    if stored != "__missing__":
        report["sourced"] = stored

    outcomes = manage.auto_source(cfg, _Sonarr(existing=[series("Gruen", tvdb_id=12)]),
                                  report, config_path)

    assert [o["ok"] for o in outcomes] == [True]
    return json.loads((tmp_path / "manage.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("stored, kept", HOSTILE.values(), ids=HOSTILE.keys())
def test_auto_source_recovers_from_a_bad_log_and_keeps_the_good_entries(tmp_path, stored, kept):
    """Read as found, a bad log raises TypeError on the `+`, before the write, so
    it would mean no log for good: the scan block's try swallows it every cycle."""
    state = _source_once(tmp_path, stored)

    assert state["sourced"][:-1] == kept
    assert [(r["tvdb_id"], r["platform"], r["ok"]) for r in state["sourced"][-1:]] == \
        [(12, "curiositystream", True)]


def test_auto_source_starts_a_log_when_there_was_none(tmp_path):
    state = _source_once(tmp_path, "__missing__")

    assert [r["tvdb_id"] for r in state["sourced"]] == [12]


def test_auto_source_sources_the_same_whatever_the_log_holds(tmp_path):
    """Only how it reads its own log changed. What it wrote to config.yml, and
    what it told the caller, is the same over a mangled log as over none."""
    outcomes = []
    for stored in (5, [GOOD, "bad"], "__missing__"):
        tmp = tmp_path / str(len(outcomes))
        tmp.mkdir()
        cfg = sourcing_cfg(tmp, spec(12, "iview"))
        config_path = config_for(tmp)
        report = report_with(candidates=[offer_row()])
        if stored != "__missing__":
            report["sourced"] = stored
        outcomes.append((
            manage.auto_source(cfg, _Sonarr(existing=[series("Gruen", tvdb_id=12)]),
                               report, config_path),
            config_path.read_text(encoding="utf-8")))

    assert outcomes[0] == outcomes[1] == outcomes[2]


# ── the page ────────────────────────────────────────────────────────────────


def _log(body):
    """The page's record of what the scans wired up, as (the figure on its
    summary, the text of each entry in page order), or None where none is drawn."""
    found = re.search(r'<details class="quiet">(.*?)</details>', body, re.S)
    if not found:
        return None
    summary = re.search(r"<summary>(.*?)</summary>", found.group(1), re.S).group(1)
    figure = int(re.search(r"(\d+)", re.sub(r"<[^>]+>", "", summary)).group(1))
    entries = [" ".join(re.sub(r"<[^>]+>", "", e).split())
               for e in re.findall(r'<div class="problem">(.*?)</div>', found.group(1), re.S)]
    return figure, entries


@pytest.mark.parametrize("stored, kept", HOSTILE.values(), ids=HOSTILE.keys())
def test_manage_renders_over_a_hand_edited_sourced_list(web_client, tmp_path, stored, kept):
    """`"sourced": 5` would be the template's `sourced_log|length` on an int, and a
    mapping would be `|reverse` on one: a bare 500, until the next weekly scan
    wrote the file again."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", sourced=stored)

    resp = client.get("/manage")
    body = resp.get_data(as_text=True)

    assert resp.status_code == 200
    assert 'id="filter"' in body, "the page over a stored scan, not its empty state"
    log = _log(body)
    if not kept:
        assert log is None
    else:
        figure, entries = log
        assert figure == len(entries) == len(kept)
        # newest first
        assert [e.split()[0] for e in entries] == [r["title"].split()[0] for r in reversed(kept)]


def test_the_old_address_renders_over_it_too(web_client, tmp_path):
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", sourced=5)

    assert client.get("/recon", follow_redirects=True).status_code == 200


def test_manage_renders_a_logged_entry_that_is_missing_its_fields(web_client, tmp_path):
    """A mapping is kept whole and drawn as it is: a title and a time are
    optional to the template, and an entry that has neither is one line with
    less on it, not a 500."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", sourced=[{}, {"title": "Gruen", "at": 5}])

    resp = client.get("/manage")

    assert resp.status_code == 200
    figure, entries = _log(resp.get_data(as_text=True))
    assert figure == len(entries) == 2
    assert entries[0].startswith("Gruen")
