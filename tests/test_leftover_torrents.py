"""Torrents left behind in one qBittorrent category, reported and never touched.

ReadMeABook, deployed on 2026-12-03 beside the arr stack, adds torrents to qBittorrent in the
category `readmeabook` with no share limit, and removes one only once Audiobookshelf has matched
the book. A book that never matches seeds for good on the scratch disk. With
`leftover_torrents.enabled`, the quality fallback's container asks qBittorrent for that category
every few minutes and lists what has been there too long, in two kinds that are never mixed:
finished that long ago and still there, and added that long ago and still not finished.

It only ever reads: one GET of /api/v2/torrents/info. Nothing is removed, paused or changed.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import logging
import re
from types import SimpleNamespace

import pytest

import reefarr.config as config_mod
from helpers import real_pyyaml
from reefarr import fallback, leftovers
from reefarr import web as web_module
from reefarr.config import FallbackSpec, LeftoverSpec
from test_fallback_page import _client, _state
from test_settings_sonarr import settings_client  # noqa: F401
from test_web import web_client  # noqa: F401

NOW = dt.datetime(2026, 12, 3, 12, 0, tzinfo=dt.timezone.utc)
BASE = {"sonarr": {"url": "http://sonarr:8989"}, "series": []}


def _unix(hours_ago, now=NOW):
    return int((now - dt.timedelta(hours=hours_ago)).timestamp())


def torrent(name="A Book", added=100.0, done=None, progress=1.0, category="readmeabook",
            state="stalledUP", size=500_000_000, hash_=None, now=NOW):
    """One entry of /api/v2/torrents/info. `added` and `done` are hours before `now`; done None
    is the -1 qBittorrent has for a download that hasn't finished."""
    return {"hash": hash_ or f"hash-{name}", "name": name, "category": category,
            "added_on": _unix(added, now), "completion_on": -1 if done is None else _unix(done, now),
            "progress": progress, "state": state, "size": size, "amount_left": 0}


def _found(torrents, hours=24.0):
    rows, unread = leftovers.find(torrents, "readmeabook", NOW, hours)
    return {r["name"]: r for r in rows}, unread


# ── which torrents, and which of the two kinds ───────────────────────────────


def test_finished_over_the_age_is_one_kind_and_unfinished_over_it_the_other():
    rows, unread = _found([
        torrent("done long ago", added=50, done=30),
        torrent("never finished", added=30, progress=0.4, state="stalledDL"),
        torrent("done lately", added=50, done=2),
        torrent("added lately", added=3, progress=0.1, state="downloading"),
    ])
    assert {name: r["kind"] for name, r in rows.items()} == {
        "done long ago": "finished", "never finished": "unfinished"}
    assert unread == 0


def test_a_finished_torrent_is_aged_from_when_it_finished_not_when_it_was_added():
    """A book that took a week to arrive and arrived an hour ago is not left behind: the
    matcher hasn't had its turn."""
    rows, _ = _found([torrent("slow", added=200, done=1)])
    assert rows == {}


def test_a_magnet_with_no_metadata_is_not_finished():
    """qBittorrent says amount_left 0 of a magnet it knows nothing about: progress is what
    says whether it is done."""
    rows, _ = _found([torrent("magnet", added=48, progress=0, state="metaDL", size=-1)])
    assert rows["magnet"]["kind"] == "unfinished" and rows["magnet"]["size"] is None


def test_nearly_done_is_not_done_and_is_not_said_as_100():
    rows, _ = _found([torrent("nearly", added=48, progress=0.9999, state="stalledDL")])
    assert (rows["nearly"]["kind"], rows["nearly"]["percent"]) == ("unfinished", 99)


@pytest.mark.parametrize("state", sorted(leftovers.FINISHED_STATES))
def test_a_finished_torrent_part_way_through_a_recheck_is_still_finished(state):
    """qBittorrent's progress is the recheck's while one runs, and 0 with nothing selected. Listed
    as unfinished it would be named twice, once under each kind."""
    rows, _ = _found([torrent("rechecking", added=90, done=50, progress=0.3, state=state)])
    assert (rows["rechecking"]["kind"], rows["rechecking"]["percent"]) == ("finished", 100)


@pytest.mark.parametrize("state", ["checkingDL", "stalledDL", "pausedDL", "stoppedDL", "metaDL",
                                   "missingFiles", "error", ""])
def test_any_other_state_goes_by_progress(state):
    rows, _ = _found([torrent("part", added=90, progress=0.3, state=state)])
    assert rows["part"]["kind"] == "unfinished"


@pytest.mark.parametrize("done", [-1, 0, -28800, 4294967295, "soon", None, True])
def test_a_finished_torrent_with_no_usable_finish_time_is_aged_from_when_it_was_added(done):
    entry = torrent("odd", added=48)
    entry["completion_on"] = done
    rows, _ = _found([entry])
    assert rows["odd"]["kind"] == "finished" and rows["odd"]["finished"] is None


def test_exactly_the_age_counts():
    rows, _ = _found([torrent("on the hour", added=90, done=24), torrent("short of it", added=90, done=23.9)])
    assert list(rows) == ["on the hour"]


def test_the_age_is_the_configured_one():
    rows, _ = _found([torrent("a", added=90, done=30)], hours=48)
    assert rows == {}


def test_only_the_configured_category_is_listed():
    """qBittorrent is asked for the category, and the answer is held to it too: an older Web API
    that ignores the parameter would otherwise list every film on the box."""
    rows, unread = _found([torrent("film", category="radarr", done=90),
                           torrent("under", category="readmeabook/x", done=90),
                           torrent("none", category="", done=90),
                           torrent("book", done=90)])
    assert list(rows) == ["book"] and unread == 0


@pytest.mark.parametrize("entry", [
    "junk", None, 5, {}, {"category": "readmeabook"},
    {**torrent(done=90), "added_on": "yesterday"},
    {**torrent(done=90), "added_on": 0},
    {**torrent(done=90), "added_on": 10 ** 30},
    {**torrent(done=90), "progress": "all"},
    {**torrent(done=90), "progress": float("nan")},
    {**torrent(done=90), "name": None, "hash": None},
])
def test_an_entry_it_cannot_read_is_counted_and_the_rest_are_listed(entry):
    """Left out without a word it would look like nothing was left behind. A category can't be
    read off something that isn't a torrent, so those are counted too."""
    if isinstance(entry, dict) and entry and "category" not in entry:
        entry["category"] = "readmeabook"
    rows, unread = _found([entry, torrent("fine", done=90)])
    assert list(rows) == ["fine"] and unread == 1


@pytest.mark.parametrize("category", [None, 5, ["readmeabook"]])
def test_a_torrent_that_names_no_category_is_not_taken_for_one_of_ours(category):
    rows, unread = _found([{**torrent("whose", done=90), "category": category}])
    assert rows == {} and unread == 1


def test_a_torrent_with_no_name_goes_by_its_hash():
    rows, _ = _found([{**torrent(done=90, hash_="abc123"), "name": ""}])
    assert list(rows) == ["abc123"]


def test_the_longest_left_comes_first():
    rows, _ = leftovers.find([torrent("newer", added=60, done=30),
                              torrent("oldest", added=500, done=400),
                              torrent("stuck", added=200, progress=0.2)], "readmeabook", NOW, 24)
    assert [r["name"] for r in rows] == ["oldest", "stuck", "newer"]


# ── asking qBittorrent ───────────────────────────────────────────────────────


class _Response:
    def __init__(self, body, status=200):
        self.body, self.status_code = body, status

    def json(self):
        if isinstance(self.body, Exception):
            raise self.body
        return self.body


def _requests(monkeypatch, response):
    """A requests that records every call and has no way to change anything: any verb but get
    fails the test."""
    calls = []

    def get(url, **kwargs):
        calls.append((url, kwargs))
        return response

    def refuse(*a, **k):
        raise AssertionError("the check must only read")

    monkeypatch.setattr(leftovers, "requests", SimpleNamespace(
        get=get, post=refuse, put=refuse, delete=refuse, patch=refuse, request=refuse,
        Session=refuse))
    return calls


def test_it_asks_for_the_category_with_one_get_and_follows_nowhere(monkeypatch):
    calls = _requests(monkeypatch, _Response([torrent()]))
    assert leftovers.fetch("http://qbittorrent:8080", "readmeabook") == [torrent()]
    ((url, kwargs),) = calls
    assert url == "http://qbittorrent:8080/api/v2/torrents/info"
    assert kwargs["params"] == {"category": "readmeabook"}
    assert kwargs["allow_redirects"] is False and kwargs["timeout"] > 0


@pytest.mark.parametrize("status", [301, 403, 404, 500])
def test_any_answer_but_200_is_a_failure_that_says_its_status(monkeypatch, status):
    _requests(monkeypatch, _Response([], status))
    with pytest.raises(leftovers.Refused) as caught:
        leftovers.fetch("http://qbittorrent:8080", "readmeabook")
    assert fallback.failed(caught.value) == f"Refused {status}"


@pytest.mark.parametrize("body", [{"torrents": []}, "Ok.", None, ValueError("not json")])
def test_an_answer_that_is_no_list_is_a_failure_not_an_empty_category(monkeypatch, body):
    _requests(monkeypatch, _Response(body))
    with pytest.raises((leftovers.Refused, ValueError)):
        leftovers.fetch("http://qbittorrent:8080", "readmeabook")


# ── the config ───────────────────────────────────────────────────────────────


def _load(raw, tmp_path, monkeypatch):
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: raw)
    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")
    return config_mod.Config.load(path)


def test_it_ships_off(tmp_path, monkeypatch):
    cfg = _load(dict(BASE), tmp_path, monkeypatch)
    assert cfg.leftovers == LeftoverSpec()
    assert (cfg.leftovers.enabled, cfg.leftovers.url, cfg.leftovers.category, cfg.leftovers.hours) \
        == (False, "http://qbittorrent:8080", "", 24.0)


@pytest.mark.parametrize("raw", ["true", "yes", 1, [True], None])
def test_only_a_real_true_turns_it_on(tmp_path, monkeypatch, raw):
    cfg = _load({**BASE, "leftover_torrents": {"enabled": raw, "category": "readmeabook"}},
                tmp_path, monkeypatch)
    assert cfg.leftovers.enabled is False


def test_on_with_its_settings(tmp_path, monkeypatch):
    cfg = _load({**BASE, "leftover_torrents": {"enabled": True, "category": " readmeabook ",
                                               "qbittorrent_url": "https://qb.lan/qb/", "hours": 48}},
                tmp_path, monkeypatch)
    assert cfg.leftovers == LeftoverSpec(True, "https://qb.lan/qb", "readmeabook", 48.0)


@pytest.mark.parametrize("category", [None, "", "   "])
def test_on_with_no_category_is_refused_by_name(tmp_path, monkeypatch, category):
    """An empty category is qBittorrent's "uncategorised", which nobody means by leaving it out."""
    with pytest.raises(SystemExit, match=r"leftover_torrents\.category"):
        _load({**BASE, "leftover_torrents": {"enabled": True, "category": category}},
              tmp_path, monkeypatch)


@pytest.mark.parametrize("category", [5, ["readmeabook"], True, {"a": 1}])
def test_a_category_that_is_not_text_is_refused(tmp_path, monkeypatch, category):
    with pytest.raises(SystemExit, match=r"leftover_torrents\.category has to be"):
        _load({**BASE, "leftover_torrents": {"category": category}}, tmp_path, monkeypatch)


@pytest.mark.parametrize("url", ["qbittorrent:8080", "ftp://qb", "http://", 8080,
                                 "http://admin:s3cret@qb:8080", "http://qb:8080/?token=s3cret",
                                 "http://qb:99999"])
def test_an_address_it_cannot_use_is_refused_and_never_quoted(tmp_path, monkeypatch, url):
    with pytest.raises(SystemExit, match=r"leftover_torrents\.qbittorrent_url") as caught:
        _load({**BASE, "leftover_torrents": {"qbittorrent_url": url}}, tmp_path, monkeypatch)
    assert "s3cret" not in str(caught.value)


@pytest.mark.parametrize("hours", [0, 0.5, 8761, "24", True, float("nan")])
def test_hours_it_cannot_use_are_refused_by_name(tmp_path, monkeypatch, hours):
    with pytest.raises(SystemExit, match=r"leftover_torrents\.hours has to be"):
        _load({**BASE, "leftover_torrents": {"hours": hours}}, tmp_path, monkeypatch)


def test_a_block_that_is_no_block_is_refused(tmp_path, monkeypatch):
    with pytest.raises(SystemExit, match=r"leftover_torrents: has to be a block"):
        _load({**BASE, "leftover_torrents": "readmeabook"}, tmp_path, monkeypatch)


def test_a_misspelt_key_is_said(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.WARNING)
    _load({**BASE, "leftover_torrents": {"catagory_x": "y"}}, tmp_path, monkeypatch)
    assert "leftover_torrents: holds catagory_x:" in caplog.text


def test_the_example_config_ships_it_off(tmp_path, monkeypatch):
    yaml = real_pyyaml()
    if yaml is None:
        pytest.skip("PyYAML isn't installed")
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod, "yaml", yaml)
    example = (config_mod.Path(__file__).parent.parent / "config.example.yml").read_bytes()
    assert b"\nleftover_torrents:" in example
    path = tmp_path / "config.yml"
    path.write_bytes(example)
    assert config_mod.Config.load(path).leftovers == LeftoverSpec()


# ── the container ────────────────────────────────────────────────────────────


class _Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


def _daemon(tmp_path, monkeypatch, answers, spec=None, **kwargs):
    """A Daemon with everything else off, whose qBittorrent gives `answers` in turn (the last
    one again after that), and whose Sonarr must never be asked."""
    clock = _Clock()
    asked = []

    def ask(url, category):
        asked.append((url, category))
        answer = answers[min(len(asked), len(answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def no_sonarr(cfg):
        raise AssertionError("this check asks Sonarr nothing")

    cfg = SimpleNamespace(fallback=FallbackSpec(), dry_run=False,
                          fallback_file=tmp_path / "fallback.json",
                          leftovers=spec or LeftoverSpec(True, "http://qb:8080", "readmeabook", 24.0))
    daemon = fallback.Daemon(tmp_path / "config.yml", cfg, clock=clock, sleep=lambda s: None,
                             sonarr_for=no_sonarr, qbittorrent=ask, **kwargs)
    monkeypatch.setattr(daemon, "_reload", lambda: None)
    return daemon, clock, asked


def _written(daemon):
    return fallback.read(daemon.cfg.fallback_file)


def _lines(daemon):
    return [line["line"] for line in _written(daemon)["log"]]


def test_with_the_fallback_off_it_still_looks_and_writes_what_it_found(tmp_path, monkeypatch):
    daemon, _, asked = _daemon(tmp_path, monkeypatch, [[torrent("Left", added=50, done=30)]])
    assert daemon.step() == "off"
    assert asked == [("http://qb:8080", "readmeabook")]
    written = _written(daemon)
    assert [(r["name"], r["kind"]) for r in written["leftovers"]] == [("Left", "finished")]
    assert written["leftovers_category"] == "readmeabook"
    assert written["leftovers_checked"] == NOW.isoformat(timespec="seconds")
    assert written["leftovers_total"] == 1 and written["leftovers_failed"] is None


def test_switched_off_it_asks_nothing(tmp_path, monkeypatch):
    daemon, _, asked = _daemon(tmp_path, monkeypatch, [[]],
                               spec=LeftoverSpec(False, "http://qb:8080", "readmeabook", 24.0))
    daemon.step()
    assert asked == [] and _written(daemon)["leftovers_checked"] is None


def test_it_looks_every_five_minutes_and_not_every_turn(tmp_path, monkeypatch):
    daemon, clock, asked = _daemon(tmp_path, monkeypatch, [[]])
    daemon.step()
    clock.now += dt.timedelta(minutes=4)
    daemon.step()
    assert len(asked) == 1
    clock.now += dt.timedelta(minutes=1)
    daemon.step()
    assert len(asked) == 2


def test_each_one_is_logged_once_across_checks_and_restarts(tmp_path, monkeypatch):
    left = torrent("Left", added=50, done=30)
    stuck = torrent("Stuck", added=30, progress=0.5, state="stalledDL")
    daemon, clock, _ = _daemon(tmp_path, monkeypatch, [[left], [left, stuck], [left, stuck]])
    for _ in range(3):
        daemon.step()
        clock.now += fallback.STALL_EVERY
    again, _, _ = _daemon(tmp_path, monkeypatch, [[left, stuck]])
    again.step()
    said = [line for line in _lines(again) if "left behind" in line]
    assert said == ["left behind in readmeabook: Left, finished over 24 hours ago and still there",
                    "left behind in readmeabook: Stuck, added over 24 hours ago and not finished"]


def test_one_that_goes_leaves_the_list(tmp_path, monkeypatch):
    daemon, clock, _ = _daemon(tmp_path, monkeypatch, [[torrent("Left", added=50, done=30)], []])
    daemon.step()
    clock.now += fallback.STALL_EVERY
    daemon.step()
    assert _written(daemon)["leftovers"] == [] and _written(daemon)["leftovers_total"] == 0


def test_a_failed_check_keeps_the_last_list_says_so_once_and_clears_on_success(tmp_path, monkeypatch,
                                                                               caplog):
    error = leftovers.Refused(403)
    left = [torrent("Left", added=50, done=30)]
    daemon, clock, _ = _daemon(tmp_path, monkeypatch, [left, error, error, left])
    daemon.step()
    first = _written(daemon)["leftovers_checked"]
    for _ in range(2):
        clock.now += fallback.STALL_EVERY
        daemon.step()
    written = _written(daemon)
    assert [r["name"] for r in written["leftovers"]] == ["Left"]
    assert written["leftovers_checked"] == first
    assert written["leftovers_failed"]["line"] == "Refused 403"
    assert [x for x in _lines(daemon) if "failed" in x] == [
        "the check for left-behind torrents failed: Refused 403"]
    clock.now += fallback.STALL_EVERY
    daemon.step()
    assert _written(daemon)["leftovers_failed"] is None


def test_a_failure_never_puts_the_address_in_the_log_or_the_file(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    error = ConnectionError("Max retries exceeded with url: http://qb.secret.lan:8080/api")
    daemon, _, _ = _daemon(tmp_path, monkeypatch, [error])
    daemon.step()
    assert "secret" not in caplog.text
    assert "secret" not in daemon.cfg.fallback_file.read_text(encoding="utf-8")
    assert _written(daemon)["leftovers_failed"]["line"] == "ConnectionError"


def test_another_category_does_not_inherit_the_last_ones_list(tmp_path, monkeypatch):
    daemon, clock, _ = _daemon(tmp_path, monkeypatch,
                               [[torrent("Left", added=50, done=30)], leftovers.Refused(500)])
    daemon.step()
    daemon.cfg.leftovers = LeftoverSpec(True, "http://qb:8080", "other", 24.0)
    clock.now += fallback.STALL_EVERY
    daemon.step()
    written = _written(daemon)
    assert (written["leftovers"], written["leftovers_checked"], written["leftovers_category"]) \
        == ([], None, "other")


def test_the_file_keeps_so_many_and_says_how_many_there_were(tmp_path, monkeypatch):
    many = [torrent(f"b{n}", added=500, done=30 + n) for n in range(fallback.LEFTOVERS_KEPT + 7)]
    daemon, clock, _ = _daemon(tmp_path, monkeypatch, [many])
    daemon.step()
    written = _written(daemon)
    raw = json.loads(daemon.cfg.fallback_file.read_text(encoding="utf-8"))
    assert len(raw["leftovers"]) == len(written["leftovers"]) == fallback.LEFTOVERS_KEPT
    assert written["leftovers_total"] == fallback.LEFTOVERS_KEPT + 7
    assert written["leftovers_finished"] == fallback.LEFTOVERS_KEPT + 7
    assert written["leftovers"][0]["name"] == f"b{fallback.LEFTOVERS_KEPT + 6}"
    # the ones past the cap aren't said again on every check
    said = len(_lines(daemon))
    clock.now += fallback.STALL_EVERY
    daemon.step()
    assert len(_lines(daemon)) == said


def test_a_check_that_finds_many_new_ones_does_not_flood_the_log(tmp_path, monkeypatch):
    many = [torrent(f"b{n:02}", added=500, done=90 - n) for n in range(15)]
    daemon, _, _ = _daemon(tmp_path, monkeypatch, [many])
    daemon.step()
    said = [line for line in _lines(daemon) if line.startswith("left behind")]
    assert len(said) == 11 and said[0].startswith("left behind in readmeabook: b00,")
    assert said[-1] == "left behind in readmeabook: 5 more, listed on the Quality fallback page"


def test_a_dry_run_looks_all_the_same(tmp_path, monkeypatch):
    daemon, _, asked = _daemon(tmp_path, monkeypatch, [[]], dry_run=True)
    daemon.step()
    assert len(asked) == 1


# ── the pages ────────────────────────────────────────────────────────────────

ON = "enabled: false\nleftover_torrents:\n  enabled: true\n  category: readmeabook"


def _row(name="Left", kind="finished", added=50, finished=30, **fields):
    now = dt.datetime.now(dt.timezone.utc)
    row = {"hash": f"h-{name}", "name": name, "kind": kind,
           "added": (now - dt.timedelta(hours=added)).isoformat(),
           "finished": None if finished is None else (now - dt.timedelta(hours=finished)).isoformat(),
           "percent": 100 if kind == "finished" else 40, "state": "stalledUP", "size": 500_000_000}
    row.update(fields)
    return row


def _pages(settings_client, tmp_path, block=ON, **fields):  # noqa: F811
    client, _, state = _client(settings_client, tmp_path, block=block)
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    doc = {"state": "off", "leftovers_category": "readmeabook", "leftovers_checked": now,
           "leftovers": [], "leftovers_total": 0, "leftovers_finished": 0}
    doc.update(fields)
    _state(state, **doc)
    return client


def _front(client) -> str | None:
    """The tracked-series page's note on the left-behind torrents, as HTML, or None for none."""
    page = client.get("/").get_data(as_text=True)
    if 'class="note leftovers"' not in page:
        return None
    return page.split('class="note leftovers"', 1)[1].split("</p>", 1)[0].split(">", 1)[1]


def _words(markup: str) -> str:
    """What a reader sees: no tags, entities as characters, one space between words."""
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", markup)).split())


def _numbers(markup: str) -> list[str]:
    """The numbers a piece of the page says, leaving out its relative times."""
    return re.findall(r"\d+", _words(re.sub(r"<time\b.*?</time>", " ", markup, flags=re.S)))


def _times(markup: str) -> list[str]:
    """The moments a piece of the page draws, by their datetime attribute."""
    return re.findall(r'<time class="rel" datetime="([^"]+)"', markup)


def _listing(client) -> str | None:
    """Quality fallback's section on the left-behind torrents, from its anchor to the next
    section's heading, as HTML; None when the page has none."""
    page = client.get("/fallback").get_data(as_text=True)
    if '<span id="leftovers"></span>' not in page:
        return None
    section = page.split('<span id="leftovers"></span>', 1)[1]
    return section.split("</h2>", 1)[1].split("<h2>", 1)[0]


def _kinds(section: str) -> tuple[str, str]:
    """The section's two lists, finished then unfinished, each from its heading to the next."""
    finished, unfinished = section.split("<h3>")[1:]
    return finished, unfinished


def _hint(section: str) -> str:
    """The line under the section's heading."""
    return section.split('<p class="hint">', 1)[1].split("</p>", 1)[0]


def _facts_row(client) -> str:
    """The left-behind torrents' row in Quality fallback's facts table, its last."""
    page = client.get("/fallback").get_data(as_text=True)
    table = page.split('<table class="facts">', 1)[1].split("</tbody>", 1)[0]
    return table.rsplit("<tr>", 1)[1]


def test_off_the_pages_name_the_keys_and_say_nothing_on_the_front(settings_client, tmp_path):  # noqa: F811
    # switched off with the category still written, and a list from when it was on
    client = _pages(settings_client, tmp_path, block=ON.replace("  enabled: true", "  enabled: false"),
                    leftovers=[_row()], leftovers_total=1, leftovers_finished=1)
    row = _facts_row(client)
    assert '<span class="mono">' in row and 'href="#leftovers"' not in row, \
        "off, with the key that turns it on named, and no list to link to"
    assert _listing(client) is None
    assert _front(client) is None


def test_the_two_kinds_are_listed_apart(settings_client, tmp_path):  # noqa: F811
    client = _pages(settings_client, tmp_path,
                    leftovers=[_row("Done Book"), _row("Slow Book", kind="unfinished", finished=None,
                                                       state="stalledDL")],
                    leftovers_total=2, leftovers_finished=1)
    assert 'href="#leftovers"' in _facts_row(client)
    finished, unfinished = _kinds(_listing(client))
    assert "Done Book" in finished and "Slow Book" not in finished
    assert "Slow Book" in unfinished and "Done Book" not in unfinished
    assert "40%" in unfinished and "stalledDL" in unfinished and "0.50 GB" in finished


def test_the_front_page_counts_each_kind_and_links_to_the_list(settings_client, tmp_path):  # noqa: F811
    client = _pages(settings_client, tmp_path,
                    leftovers=[_row("a"), _row("b", kind="unfinished", finished=None)],
                    leftovers_total=2, leftovers_finished=1)
    front = _front(client)
    assert _numbers(front) == ["2", "1", "24", "1", "24"], \
        "2 left behind: 1 finished over 24 hours ago, 1 added over 24 hours ago"
    assert "readmeabook" in front and 'href="/fallback#leftovers"' in front
    assert 'id="leftovers"' in client.get("/fallback").get_data(as_text=True)


def test_nothing_left_is_nothing_on_the_front(settings_client, tmp_path):  # noqa: F811
    client = _pages(settings_client, tmp_path)
    assert _front(client) is None
    section = _listing(client)
    assert "<h3>" not in section and '<div class="empty">' in section
    assert len(_times(_hint(section))) == 1, "looked at, and nothing there"


def test_a_check_that_is_failing_is_on_the_front_page_even_with_nothing_listed(settings_client,  # noqa: F811
                                                                              tmp_path):
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    client = _pages(settings_client, tmp_path,
                    leftovers_failed={"at": now, "line": "Refused 403"})
    front = _front(client)
    assert front is not None and "readmeabook" in front and "Refused 403" in front
    assert _times(front) == [], "the failure, not an age"
    failing = re.findall(r'<p class="note">(.*?)</p>', _listing(client), re.S)
    assert len(failing) == 1 and "Refused 403" in failing[0] and _times(failing[0]) == [now], \
        "the list says what failed and since when"


def test_a_container_that_has_stopped_is_on_the_front_page(settings_client, tmp_path):  # noqa: F811
    old = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=3)).isoformat()
    client = _pages(settings_client, tmp_path, updated=old)
    front = _front(client)
    assert front is not None and "reefarr-fallback" in front
    assert _times(front) == [old], "when the container last wrote, not when it last looked"


def test_never_written_is_said_too(settings_client, tmp_path):  # noqa: F811
    client, _, _ = _client(settings_client, tmp_path, block=ON)
    front = _front(client)
    assert front is not None and "reefarr-fallback" in front and _times(front) == [] and _numbers(front) == []
    section = _listing(client)
    assert 'class="empty"' not in section and _times(_hint(section)) == [], \
        "a list nobody has read is not called empty"


def test_a_list_from_another_category_is_not_shown(settings_client, tmp_path):  # noqa: F811
    client = _pages(settings_client, tmp_path, leftovers_category="old",
                    leftovers=[_row("Old Book")], leftovers_total=1, leftovers_finished=1)
    assert _front(client) is None, "the container is running, so there is nothing to do"
    section = _listing(client)
    assert "Old Book" not in section
    assert 'class="empty"' not in section and _times(_hint(section)) == [], \
        "a list nobody has read is not called empty"


@pytest.mark.parametrize("hours", [1.5, 3])
def test_a_container_that_writes_but_has_not_looked_for_hours_is_not_said(settings_client, tmp_path,  # noqa: F811
                                                                          hours):
    """It looks again by itself once a run is over, so the front page has nothing to ask for."""
    then = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)).isoformat()
    client = _pages(settings_client, tmp_path, leftovers_checked=then)
    assert _front(client) is None
    assert _times(_hint(_listing(client))) == [then], "its own page says when it last looked"


def test_an_old_list_says_how_old(settings_client, tmp_path):  # noqa: F811
    then = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=3)).isoformat()
    client = _pages(settings_client, tmp_path, leftovers_checked=then, leftovers=[_row()],
                    leftovers_total=1, leftovers_finished=1)
    front = _front(client)
    assert _numbers(front) == ["1", "1", "24"], "1 left behind, finished over 24 hours ago"
    assert _times(front) == [then], "and when the list was made"


def test_more_than_the_file_keeps_is_said(settings_client, tmp_path):  # noqa: F811
    client = _pages(settings_client, tmp_path, leftovers=[_row()], leftovers_total=205,
                    leftovers_finished=205)
    hints = re.findall(r'<p class="hint">(.*?)</p>', _listing(client), re.S)
    assert _numbers(hints[-1]) == ["204"], "how many more there are than are listed"
    assert _numbers(_front(client))[0] == "205"


def test_entries_qbittorrent_gave_that_could_not_be_read_are_said(settings_client, tmp_path):  # noqa: F811
    client = _pages(settings_client, tmp_path, leftovers_unread=3)
    notes = re.findall(r'<p class="note">(.*?)</p>', _listing(client), re.S)
    assert [_numbers(n) for n in notes] == [["3"]]
    assert _numbers(_front(client)) == ["3"]


def test_a_torrent_name_is_text_on_the_page(settings_client, tmp_path):  # noqa: F811
    client = _pages(settings_client, tmp_path, leftovers=[_row("<script>alert(1)</script>")],
                    leftovers_total=1, leftovers_finished=1)
    assert "<script>alert(1)" not in client.get("/fallback").get_data(as_text=True)


def test_the_address_is_on_no_page(settings_client, tmp_path):  # noqa: F811
    client = _pages(settings_client, tmp_path,
                    block=ON + "\n  qbittorrent_url: http://qb.secret.lan:8080",
                    leftovers_failed={"at": NOW.isoformat(), "line": "ConnectionError"})
    for page in ("/", "/fallback"):
        assert "secret" not in client.get(page).get_data(as_text=True)


def test_the_file_written_by_the_container_reads_back_whole(tmp_path, monkeypatch):
    daemon, _, _ = _daemon(tmp_path, monkeypatch, [[torrent("Left", added=50, done=30), "junk"]])
    daemon.step()
    raw = json.loads(daemon.cfg.fallback_file.read_text(encoding="utf-8"))
    read = fallback.read(daemon.cfg.fallback_file)
    for key in ("leftovers", "leftovers_checked", "leftovers_category", "leftovers_total",
                "leftovers_finished", "leftovers_unread", "leftovers_failed"):
        assert read[key] == raw[key], key
    assert read["leftovers_unread"] == 1


def test_a_kind_the_cap_left_out_entirely_is_not_a_bare_heading(settings_client, tmp_path):  # noqa: F811
    client = _pages(settings_client, tmp_path, leftovers=[_row()], leftovers_total=203,
                    leftovers_finished=200)
    finished, unfinished = _kinds(_listing(client))
    assert "<table>" in finished and "<table>" not in unfinished
    hint = re.search(r'<p class="hint">(.*?)</p>', unfinished, re.S)
    assert hint and _numbers(hint.group(1)) == ["3"], "how many there are of a kind none of is listed"


@pytest.mark.parametrize("state", ["moving", "error", "checkingResumeData", "somethingNew"])
def test_all_of_it_here_is_finished_whatever_the_state_says(state):
    rows, _ = _found([torrent("whole", added=90, done=50, progress=1, state=state)])
    assert rows["whole"]["kind"] == "finished"
