"""The download queue on the web pages: the strip, the Downloads section of the
grab page, its two buttons, the tracked-series rows the queue now answers
for, and its settings.

Every page here reads .downloads.json and the children's reports through
downloads.read_view and writes nothing but an ask in the inbox. So the files
are written the way the pump and a child write them (downloads.store and
downloads.write_report), and then read back through the app as a browser
would, against the real clock: the web reads the time itself, and every stamp
below is relative to it with a few seconds of slack where a floor could tip.

test_web.py's stand-in config has no downloads_file, which is the queue never
having existed, and every page it renders is the page from before the queue.
The `queue` fixture gives that same config a queue file and a queue: switched
on, so each test starts from the page an operator with the queue on sees. The
Settings tests at the foot use test_settings_sonarr's fixture instead, which
reads the real config.yml through the real loader on every request, because
what they are about is what a save leaves in that file.

Each test was checked against the mutant named in its docstring, or in the
spec's table (W1 to W9) where that says it: the line the test is for was
broken, and the test had to fail.

None of them reads the pages' words. They read which element carries what:
the strip's state mark and the segments between its separators, the rows and
cells of the Downloads tables, the class and mark of a banner, the numbers,
names and times the files hold, and, where two states may only differ in what
they say, that they say different things.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import re
import secrets
import shutil
import subprocess
import types

import pytest
import ruamel.yaml

from reefarr import config as config_mod
from reefarr import downloads
from reefarr import web as web_module
from reefarr.config import ProviderSpec, QueueSpec
from reefarr.statuscache import StatusStore

from test_settings_sonarr import settings_client  # noqa: F401
from test_web import _FakeSonarr, _rendered, _result, _write_progress, _write_schedule, web_client  # noqa: F401


# ── writing the files the way the loop does ──────────────────────────────


def _now() -> dt.datetime:
    return downloads.utcnow()


def _ago(**delta) -> dt.datetime:
    return _now() - dt.timedelta(**delta)


def _entry(key="81189:2:5", *, state="waiting", origin="cycle", source="youtube",
           video="jMC66Cq9Hd4", eid=None, token=None, started=None, enqueued=None,
           kills=0, interrupted=0, series="Mr. Men", title="Mr. Uppity", not_before=None,
           url=None) -> downloads.Entry:
    """One entry, valid by downloads.validate_entry's rules (write_queue checks
    it reads back). The release stem is built from a fixed safe name rather than
    the titles, so a test can give a title anything a page must escape."""
    tvdb, season, episode = (int(n) for n in key.split(":"))
    ident = downloads.ident(season, episode)
    live = state != "waiting"
    return downloads.Entry(
        key=key, id=eid or secrets.token_hex(8), state=state, origin=origin,
        tvdb_id=tvdb, season=season, episode=episode, series_title=series,
        episode_title=title, source_type=None if origin == "manual" else source,
        source=source, video_id=video,
        url=url or f"https://www.youtube.com/watch?v={video}",
        stem=f"Show - {ident} - Ep [WEBDL-480p][AAC 2.0][h264]-{source}", ytdl={},
        enqueued_at=enqueued or _ago(minutes=30), not_before=not_before,
        started_at=started if started is not None else (_ago(hours=3, minutes=5) if live else None),
        kills=kills, interrupted=interrupted,
        token=token or (secrets.token_hex(8) if live else None), prior=None,
    )


def _event(entry: downloads.Entry, state: str, detail="", at=None) -> downloads.Event:
    return downloads.event_for(entry, state, detail, at or _ago(minutes=5))


def _dead(entry: downloads.Entry, reason="killed", until=None) -> downloads.DeadRecord:
    return downloads.DeadRecord(video=entry.dead_key, until=until or (_now() + dt.timedelta(days=5)),
                                reason=reason, key=entry.key, series_title=entry.series_title,
                                ident=entry.ident, at=_ago(hours=1))


def _write_queue(q, *entries, recent=(), dead=(), last_start=None, holding="", admitting=True):
    """The queue file as the pump stores it, checked to read back whole: an
    entry this helper built wrong would otherwise be dropped on the way in and
    every assertion about it would pass on an empty page."""
    snap = downloads.Snapshot(entries={e.key: e for e in entries}, recent=list(recent),
                              dead={r.video: r for r in dead}, last_start=dict(last_start or {}),
                              admitting=admitting, holding=holding, updated=_ago(minutes=2))
    assert downloads.store(q.path, snap)
    read = downloads.load(q.path, _now(), owner=False)
    assert set(read.entries) == {e.key for e in entries}, "an entry the helper built didn't validate"
    assert len(read.dead) == len(dead)


def _report(q, entry, *, phase="downloading", updated=None, percent=43.2, last_bytes_at=None):
    """A child's report, as the child writes it."""
    assert downloads.write_report(q.child_dir, entry.token, downloads.Report(
        token=entry.token, phase=phase, updated=updated or _now(),
        last_bytes_at=last_bytes_at or _now(), percent=percent,
        downloaded_bytes=1000, total_bytes=2000))


def _raw_report(q, entry, **fields):
    """A report written by hand, for what write_report would never write."""
    q.child_dir.mkdir(parents=True, exist_ok=True)
    body = {"token": entry.token, "phase": "downloading", "updated": downloads.iso(_now()),
            "last_bytes_at": downloads.iso(_now()), **fields}
    (q.child_dir / f"{entry.token}.json").write_text(json.dumps(body), encoding="utf-8")


@pytest.fixture
def queue(web_client, tmp_path):
    """test_web's app with the download queue on: a queue file under tmp_path
    (where conftest keeps every state file), the queue switched on, and the
    stand-in config's other queue-facing attributes as a real Config has them."""
    client, config_path, status_path = web_client
    cfg = web_module.Config.load(str(config_path))
    cfg.downloads_file = tmp_path / "config" / ".downloads.json"
    cfg.queue = QueueSpec(enabled=True)
    cfg.probe_retry_days = 7
    # a fetch loop that has checked in and is between cycles: the strip's
    # queue branches only draw once the loop's own state is known (_strip.html)
    _write_schedule(tmp_path / "schedule.json")
    return types.SimpleNamespace(
        client=client, cfg=cfg, path=cfg.downloads_file, tmp=tmp_path,
        child_dir=downloads.child_dir_for(cfg.downloads_file),
        asks=downloads.asks_file_for(cfg.downloads_file), status_path=status_path,
    )


def _page(client, url) -> str:
    resp = client.get(url)
    assert resp.status_code == 200, url
    return resp.get_data(as_text=True)


def _strip_html(body: str) -> str:
    """The strip's left half. Split at the right-hand span rather than at a
    closing div, because the strip's meter is a div of its own."""
    return _rendered(body).split('id="strip">')[1].split('<span class="right">')[0]


def _words(fragment: str) -> str:
    return html.unescape(" ".join(re.sub(r"<[^>]+>", " ", fragment).split()))


def _strip(body: str) -> tuple[str, str, list[str]]:
    """The strip's left half as (its state's class, its state's mark, the
    segments after the state, as text). The segments are what the separators
    divide: the series line, then each count or time beside it."""
    return _strip_parts(_strip_html(body))


def _strip_parts(part: str) -> tuple[str, str, list[str]]:
    """_strip, of the strip's HTML as the server or the tick drew it."""
    state = re.search(r'<span class="(state[^"]*)"><svg class="i"><use href="#i-([a-z-]+)">', part)
    pieces = re.split(r'<span class="sep">[^<]*</span>', part[state.end():])
    return state.group(1).strip(), state.group(2), [_words(p) for p in pieces[1:]]


def _lead(segment: str) -> int:
    """The count a strip segment starts with."""
    return int(re.match(r"\d+", segment).group(0))


def _when(fragment: str) -> dt.datetime | None:
    """The moment the first <time> in `fragment` stands for, or None for none."""
    found = re.search(r'<time[^>]*datetime="([^"]+)"', fragment)
    return dt.datetime.fromisoformat(found.group(1)) if found else None


def _close(at: dt.datetime | None, want: dt.datetime, slack: float = 5) -> bool:
    return at is not None and abs((at - want).total_seconds()) <= slack


def _section_html(body: str) -> str:
    """The Downloads section of the grab page, or "" when there isn't one. It
    ends where today's tables begin (the next h2), or at the page's own empty
    state, which is the one that links to Manage shows."""
    page = _rendered(body)
    if 'id="downloads"' not in page:
        return ""
    part = page.split('id="downloads"')[1].split("<h2>")[0]
    last = part.rfind('<div class="empty">')
    if last != -1 and 'href="/manage"' in part[last:]:
        part = part[:last]
    return part


def _section(body: str) -> str:
    """The Downloads section as text, or "" when there isn't one."""
    return _words(_section_html(body))


def _notes(body: str) -> list[str]:
    """The notices at the head of the Downloads section, as text."""
    return [_words(n) for n in re.findall(r'<p class="note">(.*?)</p>', _section_html(body), re.S)]


def _empty_state(body: str) -> str | None:
    found = re.search(r'<div class="empty">(.*?)</div>', _section_html(body), re.S)
    return _words(found.group(1)) if found else None


# a marker each of the section's tables has and no other does
DOWNLOADING = '<td class="nowrap"'
NEXT_UP = 'action="/grab/downloads/cancel"'
FINISHED = 'class="pill pill-'
SKIPPED = 'action="/grab/downloads/forgive"'


def _table(body: str, marker: str) -> list[list[str]]:
    """The rows of the section's table that has `marker`, each its cells' HTML,
    or [] for no such table. Downloading's cells are series, episode, from,
    progress and running; Next up's are series, episode, from, asked by,
    queued, starts and its button; Skipped's are video, episode, why, until and
    its button."""
    for table in re.findall(r"<table>(.*?)</table>", _section_html(body), re.S):
        if marker in table:
            rows = re.findall(r"<tr>(.*?)</tr>", table.split("<tbody>")[1], re.S)
            return [re.findall(r"<td[^>]*>(.*?)</td>", row, re.S) for row in rows]
    return []


def _row(rows: list[list[str]], title: str) -> list[str]:
    """The one row whose episode cell holds `title`."""
    [found] = [r for r in rows if title in _words(r[1])]
    return found


def _starts(row: list[str]) -> tuple[dt.datetime | None, str]:
    """A Next up row's Starts cell: the time it gives, and its text."""
    return _when(row[5]), _words(row[5])


def _hints(cell: str) -> list[str]:
    """The notes under a cell's value."""
    return [_words(h) for h in re.findall(r'<div class="hint">(.*?)</div>', cell, re.S)]


def _text(body: str) -> str:
    return _words(_rendered(body))


def _marked_pages(body: str) -> list[str]:
    """Where the rail links carrying aria-current go."""
    rail = re.search(r'<nav class="rail".*?</nav>', body, re.S)
    assert rail, "no rail on the page"
    return [re.search(r'href="([^"]*)"', attrs).group(1)
            for attrs in re.findall(r'<a class="nav"([^>]*)>', rail.group(0))
            if 'aria-current="page"' in attrs]


def _banners(body: str) -> list[tuple[str, str]]:
    """The messages above the page's heading, as (class, text): `banner` for
    something done, `note` for something that couldn't be, `error` for a
    refusal."""
    head = _rendered(body).split("<h1>")[0]
    return [(kind, _words(inner))
            for kind, inner in re.findall(r'<p class="(banner|note|error)">(.*?)</p>', head, re.S)]


def _kinds(body: str) -> list[str]:
    return [kind for kind, _ in _banners(body)]


# ── W1: no queue, no queue UI ────────────────────────────────────────────


def test_with_no_queue_file_on_the_config_nothing_of_the_queue_renders(web_client, tmp_path,
                                                                        monkeypatch):
    """W1. test_web's config has no downloads_file, which is the queue never
    having existed. Even with a queue file full of work where a real config
    would put one, and where the fallback for a broken config.yml looks,
    nothing reads it: no `downloads` in /progress.json, no section on /grab,
    and the strip is what it was before the file was there. Kills falling back
    to the default file for a config that loaded."""
    client, _, _ = web_client
    _write_schedule(tmp_path / "schedule.json")
    before = _strip_html(_page(client, "/grab"))
    q = types.SimpleNamespace(path=tmp_path / "config" / ".downloads.json",
                              child_dir=downloads.child_dir_for(tmp_path / "config" / ".downloads.json"))
    monkeypatch.setattr(web_module, "_DOWNLOADS_FILE", q.path)
    running = _entry(state="running")
    _write_queue(q, running, _entry("81189:2:6"))
    _report(q, running)

    assert "downloads" not in client.get("/progress.json").get_json()
    body = _page(client, "/grab")
    assert 'id="downloads"' not in body
    assert _strip_html(body) == before
    assert _strip(body)[:2] == ("state", "clock"), "idle, as it was"


def test_a_real_config_with_the_queue_off_and_no_file_renders_no_queue(queue):
    """W1, from the other side: the attribute exists, as it does on every real
    Config, the queue is off and the file was never written. Nothing renders.
    Kills a section drawn whenever there's a path."""
    queue.cfg.queue = QueueSpec(enabled=False)

    assert "downloads" not in queue.client.get("/progress.json").get_json()
    assert 'id="downloads"' not in _page(queue.client, "/grab")


def test_the_queue_switched_on_with_nothing_in_it_is_the_empty_state(queue):
    """On and empty: the section is there to say so, and
    /progress.json carries nothing, because nothing is active. Kills the empty
    state missing, and a `downloads` key sent for an empty queue."""
    queue.cfg.queue = QueueSpec(enabled=True, limit=7)

    empty = _empty_state(_page(queue.client, "/grab"))

    assert empty is not None
    assert "downloads" not in queue.client.get("/progress.json").get_json()


def test_the_queue_switched_off_with_entries_left_still_shows_them_and_says_so(queue):
    """Drain mode: off in config.yml, work still in the file. The section is
    there because the work is, with the notice that says what happens next.
    Kills rendering only when enabled, and the notice missing."""
    queue.cfg.queue = QueueSpec(enabled=False)
    _write_queue(queue, _entry(), admitting=False)

    body = _page(queue.client, "/grab")

    assert len(_notes(body)) == 1
    assert "Mr. Men" in _section(body)


def test_the_off_notice_is_not_shown_while_the_queue_is_on(queue):
    _write_queue(queue, _entry())
    assert _notes(_page(queue.client, "/grab")) == []


# ── W2: a hostile queue file is a notice, never a 500 ────────────────────


@pytest.mark.parametrize("text", ["", "x", "[]", "null", '{"entries":7}',
                                  '{"version": 1, "entries": {"1:1:1": "s"}}', "[" * 5000])
def test_a_hostile_queue_file_is_never_a_500(queue, text):
    """W2. The file is hand-editable and on the shared volume. Every page that
    reads it answers 200, and the grab page says the list can't be read where
    that's so. Kills a read that isn't read_view's (which never raises)."""
    queue.path.parent.mkdir(parents=True, exist_ok=True)
    queue.path.write_text(text, encoding="utf-8")

    for url in ("/", "/grab", "/progress.json"):
        assert queue.client.get(url).status_code == 200, url
    body = _page(queue.client, "/grab")
    if text in ("", "x", "[]", "null", "[" * 5000, '{"entries":7}'):
        assert len(_notes(body)) == 1, "the notice that the list can't be read"
        # the empty state is a claim about the list, which can't be made
        # about one the page has just said it can't read
        assert _empty_state(body) is None


def test_a_queue_file_over_two_megabytes_is_the_notice(queue):
    queue.path.parent.mkdir(parents=True, exist_ok=True)
    queue.path.write_bytes(b" " * (downloads.MAX_FILE_BYTES + 10))

    [note] = _notes(_page(queue.client, "/grab"))
    assert "it's larger than 2 MB" in note, "read_view's reason, in the notice"


def test_an_unreadable_file_with_the_queue_off_is_the_page_from_before(queue):
    """With the queue off, an unreadable file has no entries as the loop reads
    it (has_active), so there's no pump to rewrite it and the notice's
    promise would never come true, and the empty state's "each scan adds"
    would be untrue of scans that download inline. So there's no section, as
    there was none before the queue. Kills the section's condition taking
    `unreadable`."""
    queue.cfg.queue = QueueSpec(enabled=False)
    queue.path.parent.mkdir(parents=True, exist_ok=True)
    queue.path.write_text("x", encoding="utf-8")

    body = _page(queue.client, "/grab")

    assert 'id="downloads"' not in body


def test_a_hostile_report_is_never_a_500_and_draws_no_percentage(queue):
    """A report is a child's, in a directory the web can write too. Percent as
    markup, a byte count past reason, a phase nobody knows: the pages answer,
    and nothing from it reaches the page as a number it isn't."""
    running = _entry(state="running")
    _write_queue(queue, running)
    _raw_report(queue, running, percent='"><script>x</script>', downloaded_bytes=10 ** 4000)

    for url in ("/", "/grab", "/progress.json"):
        assert queue.client.get(url).status_code == 200, url
    body = _page(queue.client, "/grab")
    assert "<script>x" not in _rendered(body)
    [row] = _table(body, DOWNLOADING)
    assert '<div class="bar">' not in row[3] and "%" not in _words(row[3]), "no percentage drawn"


# ── W3: the strip ────────────────────────────────────────────────────────


def test_one_download_is_one_meter_with_its_series_and_percent(queue):
    """W3. Exactly one fresh child: its line, one meter, and what's queued
    behind it. Kills the branch missing, and a meter drawn twice."""
    running = _entry(state="running", series="Mr. Men")
    _write_queue(queue, running, _entry("81189:2:6"), _entry("81189:2:7", video="other1"))
    _report(queue, running, percent=43.2)

    body = _page(queue.client, "/")

    state, mark, segments = _strip(body)
    assert (state, mark) == ("state live", "down")
    assert segments[0] == "Mr. Men S02E05 43.2%"
    assert len(segments) == 2 and _lead(segments[1]) == 2, "and the two waiting behind it"
    assert _strip_html(body).count('class="meter"') == 1
    assert 'style="width: 43.2%"' in _strip_html(body)


def test_two_downloads_are_no_meter_and_a_count_that_links_to_the_list(queue):
    """W3. A meter over two unrelated downloads measures nothing, so there
    isn't one. Kills the meter branch taking any number of children."""
    first = _entry(state="running")
    second = _entry("81189:2:6", state="running", video="other1", source="youtube")
    _write_queue(queue, first, second, _entry("81189:2:7", video="other2"))
    _report(queue, first)
    _report(queue, second)

    body = _page(queue.client, "/")

    state, mark, segments = _strip(body)
    assert (state, mark) == ("state live", "down")
    assert [_lead(s) for s in segments] == [2, 1], "two at once, one waiting"
    assert 'class="meter"' not in _strip_html(body)
    assert re.search(r'<a href="/grab#downloads">2\b', _strip_html(body))
    assert queue.client.get("/progress.json").get_json()["downloads"]["one"] is None


def test_the_strips_meter_is_decided_by_the_count_not_by_one_being_there(queue):
    """The template's own gate, rendered with a dict the server never builds:
    a `one` beside a count of two is still no meter. The same rule the tick's
    test holds the script to."""
    from flask import render_template

    app = queue.client.application
    shell = {"running": 2, "importing": 0, "waiting": 0, "next_start": None, "holding": "",
             "one": {"series": "S", "ident": "S01E01", "percent": 5.0, "no_data_for": "",
                     "stale": False}}
    with app.test_request_context("/"):
        out = render_template("_strip.html", shell_downloads=shell, shell_progress=None,
                              shell_schedule=None, shell_unknown=False)

    assert 'class="meter"' not in out
    assert re.search(r'<a href="/grab#downloads">2\b', out), "the count, linked to the list"


def test_only_waiting_says_when_the_next_can_start(queue):
    """W3, the waiting branch. youtube's last start was three minutes ago and
    its gap is ten, so the next start is in seven. Kills the branch missing,
    and the time not being the gap's."""
    last = _ago(minutes=3) + dt.timedelta(seconds=10)
    _write_queue(queue, _entry(), _entry("81189:2:6", video="other1"),
                 last_start={"youtube": last})

    body = _page(queue.client, "/")

    state, mark, segments = _strip(body)
    assert (state, mark) == ("state", "clock")
    assert len(segments) == 2 and _lead(segments[0]) == 2
    assert _close(_when(_strip_html(body)), last + dt.timedelta(minutes=10)), "the gap after the last start"


def test_only_waiting_and_free_to_start_is_due_now(queue):
    _write_queue(queue, _entry())

    body = _page(queue.client, "/")

    state, mark, segments = _strip(body)
    assert (state, mark) == ("state", "clock")
    assert len(segments) == 2 and _lead(segments[0]) == 1
    assert _when(_strip_html(body)) <= _now(), "a start that is already due"


def test_a_holding_queue_says_why_instead_of_when(queue):
    _write_queue(queue, _entry(), holding="yt-dlp update")

    body = _page(queue.client, "/")

    state, mark, segments = _strip(body)
    assert (state, mark) == ("state", "clock")
    assert len(segments) == 2 and _lead(segments[0]) == 1
    assert "yt-dlp update" in segments[1]
    assert "<time" not in _strip_html(body), "why, instead of when"


def test_a_child_whose_report_went_quiet_is_not_downloading(queue):
    """W3. A report more than 90 s old is a child that died, most likely with
    its loop. It isn't counted in the strip, and the list says how long it has
    been quiet. Kills the freshness check."""
    running = _entry(state="running")
    _write_queue(queue, running)
    _report(queue, running, updated=_ago(minutes=5, seconds=10))

    assert _strip(_page(queue.client, "/"))[0] == "state", "not live"
    [row] = _table(_page(queue.client, "/grab"), DOWNLOADING)
    [quiet] = _hints(row[3])
    assert "5m" in quiet, "how long it has been quiet"
    assert queue.client.get("/progress.json").get_json()["downloads"]["running"] == 0


def test_a_child_with_no_report_at_all_has_not_reported_yet(queue):
    running = _entry(state="running")
    _write_queue(queue, running)

    [row] = _table(_page(queue.client, "/grab"), DOWNLOADING)
    [note] = _hints(row[3])
    assert not re.search(r"\d", note), "no report, so no time since one"
    assert _strip(_page(queue.client, "/"))[0] == "state", "not live"


def test_an_overdue_schedule_wins_over_a_dead_child_and_over_waiting(queue, tmp_path):
    """W3. A dead loop takes its children with it, so an overdue schedule and
    fresh children can't both be true: with the child's report gone quiet,
    the strip is the overdue line, not the child and not the queue behind it.
    Kills the waiting branch put ahead of the schedule's."""
    running = _entry(state="running")
    _write_queue(queue, running, _entry("81189:2:6", video="other1"))
    _report(queue, running, updated=_ago(minutes=10))
    _write_schedule(tmp_path / "schedule.json", next_run=downloads.iso(_ago(minutes=30)))

    assert _strip(_page(queue.client, "/"))[:2] == ("state late", "alert")


def test_a_run_downloading_inline_counts_the_queues_children_beside_it(queue, tmp_path):
    """Branch 1: the inline download is the Run's (the queue off and
    draining), and the queue's children are still going. Kills the count
    missing from the Run's line."""
    running = _entry(state="running")
    _write_queue(queue, running)
    _report(queue, running)
    _write_progress(tmp_path / "progress.json")

    state, mark, segments = _strip(_page(queue.client, "/"))

    assert (state, mark) == ("state live", "down")
    assert segments[0].startswith("Planet America S2026E23")
    # the Run's budget, then the queue's child beside it
    assert [_lead(s) for s in segments[1:]] == [12, 1]


def test_a_run_listing_counts_the_queues_children_beside_it(queue, tmp_path):
    running = _entry(state="running")
    _write_queue(queue, running)
    _report(queue, running)
    _write_progress(tmp_path / "progress.json", state="running", current=None,
                    series="Bluey", stage="listing youtube")

    state, mark, segments = _strip(_page(queue.client, "/"))

    assert (state, mark) == ("state live", "play")
    assert segments[:2] == ["Bluey", "Listing youtube"]
    assert len(segments) == 3 and _lead(segments[2]) == 1


def test_a_download_with_no_new_bytes_for_minutes_says_so(queue):
    """The Mr Uppity shape: the report is fresh (the child's heartbeat) and
    the bytes stopped. Kills measuring from `updated` rather than
    last_bytes_at, and the 120 s floor."""
    running = _entry(state="running")
    _write_queue(queue, running)
    _report(queue, running, last_bytes_at=_ago(minutes=4, seconds=10))

    segments = _strip(_page(queue.client, "/"))[2]
    assert len(segments) == 2 and "4m" in segments[1]
    [row] = _table(_page(queue.client, "/grab"), DOWNLOADING)
    assert ["4m" in note for note in _hints(row[3])] == [True]


def test_a_quiet_minute_is_not_yet_no_data(queue):
    running = _entry(state="running")
    _write_queue(queue, running)
    _report(queue, running, last_bytes_at=_ago(seconds=100))

    assert len(_strip(_page(queue.client, "/"))[2]) == 1, "the download's line and nothing beside it"
    [row] = _table(_page(queue.client, "/grab"), DOWNLOADING)
    assert _hints(row[3]) == []


def test_an_importing_child_is_not_downloading(queue):
    """Sonarr moving the file is not a download: it's counted as importing,
    and the list draws both the same way, with no percentage. Kills importing
    counted as running."""
    running = _entry(state="running")
    _write_queue(queue, running, _entry("81189:2:6", state="importing", video="other1"))
    _report(queue, running, phase="importing")

    payload = queue.client.get("/progress.json").get_json()["downloads"]

    assert (payload["running"], payload["importing"]) == (0, 1)
    rows = _table(_page(queue.client, "/grab"), DOWNLOADING)
    assert len(rows) == 2
    progress = [_words(r[3].split("<div")[0]) for r in rows]
    assert progress[0] == progress[1] and "%" not in progress[0], "both said as importing"
    assert all('<div class="bar">' not in r[3] for r in rows)


# ── W4: /progress.json ───────────────────────────────────────────────────


def test_progress_json_carries_the_queue_only_while_it_has_something(queue):
    """W4. The strip's own dict, beside today's snapshot, never in place of it."""
    running = _entry(state="running", series="Mr. Men")
    _write_queue(queue, running, _entry("81189:2:6", video="other1"))
    _report(queue, running, percent=12.5)

    payload = queue.client.get("/progress.json").get_json()

    assert payload["state"] == "idle"
    assert payload["downloads"] == {
        "running": 1, "importing": 0, "waiting": 1,
        "one": {"series": "Mr. Men", "ident": "S02E05", "percent": 12.5,
                "no_data_for": "", "stale": False},
        "next_start": payload["downloads"]["next_start"], "holding": ""}


@pytest.mark.parametrize("percent, expected", [
    ('"><script>alert(1)</script>', None), (250, 100.0), (-3, 0.0), (1e400, None),
    ("43", None), (True, None), (42.26, 42.3)])
def test_progress_json_holds_the_percent_to_a_number_from_0_to_100(queue, percent, expected):
    """W4. The value goes into a style attribute on the tick's side, so what
    leaves here is a number in range or null, whatever the report said. 1e400
    is what json reads "1e400" as: infinity."""
    running = _entry(state="running")
    _write_queue(queue, running)
    if percent == 1e400:
        queue.child_dir.mkdir(parents=True, exist_ok=True)
        (queue.child_dir / f"{running.token}.json").write_text(
            '{"token": "%s", "phase": "downloading", "updated": "%s", "percent": 1e400}'
            % (running.token, downloads.iso(_now())), encoding="utf-8")
    else:
        _raw_report(queue, running, percent=percent)

    one = queue.client.get("/progress.json").get_json()["downloads"]["one"]

    assert one["percent"] == expected


def test_percent_out_rounds_clamps_and_refuses():
    """The web's own hold on the value, apart from read_report's: rounded to
    a place, clamped, and anything not a finite number is None. Kills each of
    the three."""
    assert web_module._percent_out(42.26) == 42.3
    assert web_module._percent_out(10 ** 400) == 100.0
    assert web_module._percent_out(-1) == 0.0
    assert web_module._percent_out(float("nan")) is None
    assert web_module._percent_out(float("inf")) is None
    assert web_module._percent_out("50") is None
    assert web_module._percent_out(True) is None


def test_series_titles_travel_as_json_strings_and_render_escaped(queue):
    """W4. A title is whatever a hand edit put there. JSON carries it as a
    string, and the server-rendered strip escapes it."""
    running = _entry(state="running", series='<img src=x onerror="alert(1)">')
    _write_queue(queue, running)
    _report(queue, running)

    one = queue.client.get("/progress.json").get_json()["downloads"]["one"]
    body = _page(queue.client, "/")

    assert one["series"] == '<img src=x onerror="alert(1)">'
    assert "<img src=x" not in _rendered(body)
    assert "&lt;img src=x" in _rendered(body)


# ── the tick, run in node against a stub of the strip ────────────────────
#
# The strip's JavaScript is lifted out of the rendered page (so url_for has
# filled in what it fills in) and run against a stub of as much browser as it
# touches: one element, a fetch that answers with the JSON given, and a
# setInterval that hands the callback back. Skipped without node, the way
# test_filter_script.py is.

_NODE = shutil.which("node")

_HARNESS = r"""
import { readFileSync } from 'node:fs'
const input = JSON.parse(readFileSync(0, 'utf8'))
const blocks = [...input.html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1])
const marker = 'getElementById("strip")'
const block = blocks.find(s => s.includes(marker))
const start = block.lastIndexOf('(function ()', block.indexOf(marker))
const end = block.indexOf('})();', start) + 5
const script = block.slice(start, end)
const right = { outerHTML: '<span class="right">R</span>' }
const box = {
  innerHTML: input.start,
  querySelector (sel) {
    if (sel === '.right') return right
    if (sel === '.state.live') return this.innerHTML.includes('state live') ? {} : null
    return null
  }
}
globalThis.document = {
  getElementById: id => (id === 'strip' ? box : null),
  createElement: () => {
    let text = ''
    return {
      set textContent (v) { text = v },
      get innerHTML () { return text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;') }
    }
  }
}
let tick = null
globalThis.setInterval = fn => { tick = fn }
globalThis.fetch = async () => ({ json: async () => input.payload })
new Function(script)()
tick()
await new Promise(resolve => setTimeout(resolve, 30))
console.log(JSON.stringify({ html: box.innerHTML }))
"""


@pytest.fixture
def paint(queue, tmp_path):
    """Run the page's own strip script over one /progress.json answer; the
    strip's HTML after the tick. `start` is what the server had drawn."""
    if _NODE is None:
        pytest.skip("node isn't installed here")
    harness = tmp_path / "strip_harness.mjs"
    harness.write_text(_HARNESS, encoding="utf-8")
    page = queue.client.get("/").get_data(as_text=True)

    def run(payload, start="<span class=\"state\">Idle</span>"):
        done = subprocess.run([_NODE, str(harness)],
                              input=json.dumps({"html": page, "payload": payload, "start": start}),
                              capture_output=True, text=True, encoding="utf-8", timeout=60)
        assert done.returncode == 0, done.stderr[-2000:]
        return json.loads(done.stdout)["html"]

    return run


def _downloading(percent):
    return {"state": "downloading", "current": {"series": "S", "ident": "S01E01", "percent": percent}}


@pytest.mark.parametrize("percent, width, words", [
    (43.2, "43.2", "43.2%"), (0, "0", "0%"), (None, "0", "?%"), ("43.2", "43.2", "43.2%"),
    ('"><script>', "0", "?%"), (250, "100", "100%"), (-5, "0", "0%")])
def test_the_ticks_percent_is_a_clamped_number_for_todays_download_too(paint, percent, width, words):
    """K.2. Today's pct went into the style attribute as it came. Number() and
    a clamp now, and for every real value the output is what it was. Kills
    the Number() and each half of the clamp."""
    out = paint(_downloading(percent))

    assert f'style="width:{width}%"' in out
    assert f"<span>{words}</span>" in out
    assert "<script>" not in out


def _painted(out: str) -> tuple[str, str, list[str]]:
    """_strip, of what the tick painted, less the right-hand span it keeps."""
    return _strip_parts(out.split('<span class="right">')[0])


def test_the_tick_paints_one_queue_download_with_one_meter(paint):
    out = paint({"state": "idle", "downloads": {
        "running": 1, "importing": 0, "waiting": 3, "next_start": None, "holding": "",
        "one": {"series": "<b>Mr</b>", "ident": "S02E05", "percent": 250, "no_data_for": "4m",
                "stale": True}}})

    assert out.count('class="meter"') == 1
    assert 'style="width:100%"' in out
    assert "&lt;b&gt;Mr&lt;/b&gt;" in out
    state, mark, segments = _painted(out)
    assert (state, mark) == ("state live", "down")
    assert len(segments) == 3 and _lead(segments[1]) == 3 and "4m" in segments[2], \
        "three waiting, and no data for 4m"


def test_the_tick_paints_two_downloads_with_no_meter(paint):
    """The count decides, not whether `one` came with it: a `one` beside a
    count of two (which the server never sends) still draws no meter."""
    out = paint({"state": "idle", "downloads": {
        "running": 2, "importing": 0, "waiting": 1, "next_start": None, "holding": "",
        "one": {"series": "S", "ident": "S01E01", "percent": 5, "no_data_for": "",
                "stale": False}}})

    assert 'class="meter"' not in out
    assert re.search(r'<a href="/grab#downloads">2\b', out)
    assert [_lead(seg) for seg in _painted(out)[2]] == [2, 1]


def test_the_tick_adds_the_queues_count_to_the_runs_line(paint):
    downloads_half = {"running": 2, "importing": 0, "waiting": 0, "one": None,
                      "next_start": None, "holding": ""}
    inline = paint({**_downloading(10), "downloads": downloads_half})
    listing = paint({"state": "running", "series": "Bluey", "stage": "probing",
                     "downloads": downloads_half})

    assert inline.count('class="meter"') == 1
    state, mark, segments = _painted(inline)
    assert (state, mark) == ("state live", "down")
    assert len(segments) == 2 and _lead(segments[1]) == 2
    state, mark, segments = _painted(listing)
    assert (state, mark) == ("state live", "play")
    assert segments[:2] == ["Bluey", "Probing"] and _lead(segments[2]) == 2


def test_the_tick_clears_a_finished_download_to_whats_still_queued(paint):
    """The last child finishing with work still queued isn't Idle."""
    live = '<span class="state live">Downloading now</span>'
    waiting = paint({"state": "idle", "downloads": {
        "running": 0, "importing": 0, "waiting": 2, "one": None, "next_start": None,
        "holding": "held for the yt-dlp update"}}, start=live)
    idle = paint({"state": "idle"}, start=live)

    state, mark, segments = _painted(waiting)
    assert (state, mark) == ("state", "clock")
    assert _lead(segments[0]) == 2 and segments[1] == "held for the yt-dlp update"
    assert _painted(idle)[:2] == ("state", "clock") and _painted(idle)[2] == [], "nothing queued"
    assert _painted(idle) != _painted(waiting)


def test_the_tick_leaves_a_server_drawn_waiting_line_alone(paint):
    start = '<span class="state">Waiting to download</span> 3 queued'
    out = paint({"state": "idle", "downloads": {
        "running": 0, "importing": 0, "waiting": 3, "one": None, "next_start": None,
        "holding": ""}}, start=start)

    assert out == start


# ── W5 and W6: cancel and forgive ────────────────────────────────────────


@pytest.mark.parametrize("ident", ["../x", "0123456789abcde", "0123456789abcdef0",
                                   "0123456789ABCDEF", "", "0123456789abcdef\n"])
def test_a_cancel_that_isnt_an_id_is_a_400_and_writes_nothing(queue, ident):
    """W5. Held to the inbox's rule before anything is read or written, and
    answered on the grab page with the rail still on it. Kills the check
    missing (ask() would then refuse it itself, and the answer would be the
    500 for an unwritable inbox, not this)."""
    resp = queue.client.post("/grab/downloads/cancel", data={"id": ident})
    body = resp.get_data(as_text=True)

    assert resp.status_code == 400
    assert _kinds(body) == ["error"]
    assert _marked_pages(body) == ["/grab"]
    assert not queue.asks.exists()


def test_a_cancel_writes_the_ask_and_comes_back_to_the_list(queue):
    """W5. A valid id is asked for, and the redirect lands on the section with
    the id to check the banner against."""
    waiting = _entry()
    _write_queue(queue, waiting)

    resp = queue.client.post("/grab/downloads/cancel", data={"id": waiting.id})

    assert resp.status_code == 302
    assert resp.headers["Location"].endswith(f"/grab?cancelling={waiting.id}#downloads")
    assert downloads.pending_asks(queue.asks).cancel == {waiting.id}


def test_a_cancel_with_no_queue_at_all_is_a_404(web_client):
    client, _, _ = web_client
    assert client.post("/grab/downloads/cancel", data={"id": "0123456789abcdef"}).status_code == 404


def test_with_the_queue_off_and_empty_an_ask_is_a_404_and_writes_nothing(queue):
    """A real Config always has a downloads_file, so that alone isn't a queue.
    Switched off with nothing in it, the loop has no pump, and an ask left in
    the inbox would never be taken: nothing is written, and no banner is drawn
    for an ask already sitting there, since it promises nothing. Switched off
    with entries still draining, there is a pump, and a cancel goes through.
    Kills the route and the banner not checking for a pump."""
    queue.cfg.queue = QueueSpec(enabled=False)
    killed = _entry("81189:2:6", video="other1")
    _write_queue(queue, dead=[_dead(killed)], admitting=False)

    for route, field, ident in (("cancel", "id", "0123456789abcdef"),
                                ("forgive", "video", killed.dead_key)):
        assert queue.client.post(f"/grab/downloads/{route}",
                                 data={field: ident}).status_code == 404, route
    assert not queue.asks.exists()

    # asks from before the switch was flipped, which nothing will take now
    assert downloads.ask(queue.asks, "cancel", "0123456789abcdef")
    assert downloads.ask(queue.asks, "forgive", killed.dead_key)
    for query in ("cancelling=0123456789abcdef", f"forgiving={killed.dead_key}"):
        assert _banners(_page(queue.client, f"/grab?{query}")) == [], query

    waiting = _entry()
    _write_queue(queue, waiting, admitting=False)
    assert queue.client.post("/grab/downloads/cancel", data={"id": waiting.id}).status_code == 302
    assert _kinds(_page(queue.client, f"/grab?cancelling={waiting.id}")) == ["banner"]


def test_a_cancel_the_inbox_cant_take_says_so(queue):
    """ask() answering False is a store that failed. A directory where the
    inbox goes is one way. Kills ignoring ask()'s answer."""
    queue.asks.mkdir(parents=True)

    resp = queue.client.post("/grab/downloads/cancel", data={"id": "0123456789abcdef"})

    assert resp.status_code == 500
    assert _kinds(resp.get_data(as_text=True)) == ["error"]


def test_the_cancel_banner_while_the_ask_is_in_the_inbox(queue):
    """W5, state one: asked, and the loop hasn't taken it. Once it has, and
    nothing came of it, there's nothing to say."""
    waiting = _entry()
    _write_queue(queue, waiting)
    queue.client.post("/grab/downloads/cancel", data={"id": waiting.id})

    assert _kinds(_page(queue.client, f"/grab?cancelling={waiting.id}")) == ["banner"]

    downloads.take_asks(queue.asks)
    assert _banners(_page(queue.client, f"/grab?cancelling={waiting.id}")) == []


def test_the_cancel_banner_once_a_scheduled_entry_is_skipped(queue):
    """W5, state two: the loop took it, the event is in `recent`, and the
    video is in the dead memory until a date the banner gives."""
    gone = _entry()
    until = _now() + dt.timedelta(days=6, hours=1)
    _write_queue(queue, recent=[_event(gone, "cancelled")], dead=[_dead(gone, "cancelled", until)])

    [(kind, said)] = _banners(_page(queue.client, f"/grab?cancelling={gone.id}"))

    assert kind == "banner"
    assert web_module._day(until) in said


@pytest.mark.parametrize("record", ["none", "expired"])
def test_a_skip_with_no_live_record_behind_it_promises_no_date(queue, record):
    """`recent` is kept by count, not age, so a cancel can be older than the
    skip it made, and a forgive removes the record while the event stays.
    With no live record the files can't back a date, and after a forgive any
    date would be false outright. So the banner says what happened and no
    more. Kills a date worked out from the event instead."""
    gone = _entry()
    dead = [_dead(gone, "cancelled", _ago(days=3))] if record == "expired" else []
    _write_queue(queue, recent=[_event(gone, "cancelled", at=_ago(days=10))], dead=dead)

    [(kind, said)] = _banners(_page(queue.client, f"/grab?cancelling={gone.id}"))

    assert kind == "banner"
    assert not re.search(r"\d", said), "no date"


def test_a_huge_skip_window_is_still_a_page_that_reads(queue):
    """probe_retry_days is any int to the loader, and a huge one is a fair way
    to tell the probe cache "never again". As date arithmetic it's past what a
    datetime holds: read_view would turn the overflow into "can't be read"
    while a download ran, and a skip's banner would be a 500. Kills
    _retry_days without its ceiling."""
    queue.cfg.probe_retry_days = 100_000_000
    running = _entry(state="running")
    skipped, cancelled = _entry("81189:2:6", video="other1"), _entry("81189:2:7", video="other2")
    _write_queue(queue, running, recent=[_event(skipped, "cancelled"), _event(cancelled, "cancelled")],
                 dead=[_dead(skipped, "cancelled")])
    _report(queue, running)

    for url in ("/", "/grab", "/progress.json", f"/grab?cancelling={cancelled.id}",
                f"/grab?cancelling={skipped.id}"):
        assert queue.client.get(url).status_code == 200, url
    body = _page(queue.client, "/grab")
    assert _notes(body) == [], "the list was read"
    assert "youtube:other1" in _section(body)
    assert queue.client.get("/progress.json").get_json()["downloads"]["running"] == 1


def test_the_cancel_banner_once_a_manual_grab_is_dropped(queue):
    """A pasted grab cancelled is dropped, not skipped: said otherwise than a
    scan's entry cancelled with no record behind it."""
    gone = _entry(origin="manual", source="youtube")
    scanned = _entry("81189:2:6", video="other1")
    _write_queue(queue, recent=[_event(gone, "cancelled"), _event(scanned, "cancelled")])

    dropped = _banners(_page(queue.client, f"/grab?cancelling={gone.id}"))
    skipped = _banners(_page(queue.client, f"/grab?cancelling={scanned.id}"))

    assert [kind for kind, _ in dropped] == ["banner"]
    assert dropped != skipped


def test_the_cancel_banner_for_a_download_that_had_already_started(queue):
    """W5, state three: nothing cancels a running download, and the page says
    so, as a note rather than a banner, with the cap that will."""
    running = _entry(state="running")
    _write_queue(queue, running)
    _report(queue, running)

    [(kind, said)] = _banners(_page(queue.client, f"/grab?cancelling={running.id}"))

    assert kind == "note"
    assert "24h" in said


def test_the_cancel_banner_says_nothing_about_anything_else(queue):
    """W5, state four: an id nothing knows, a waiting entry whose ask was lost,
    a cancelled event for a different id, and a query that isn't an id. Kills
    the unconditional banner grab_forget has."""
    waiting, other = _entry(), _entry("81189:2:6", video="other1")
    _write_queue(queue, waiting, recent=[_event(other, "cancelled")])

    for ident in ("0123456789abcdef", waiting.id, "../x"):
        assert _banners(_page(queue.client, f"/grab?cancelling={ident}")) == [], ident


def test_a_forgiving_query_that_isnt_a_video_says_nothing(queue):
    """Nothing in the dead memory is named "../x", so without the ident check
    the banner would say it was done. Kills the banner skipping the check."""
    _write_queue(queue, dead=[_dead(_entry())])

    assert _banners(_page(queue.client, "/grab?forgiving=../x")) == []


def test_a_cancelled_event_under_an_old_id_never_answers_for_a_newer_entry(queue):
    """The id is per admission, so the banner for the new entry's id isn't
    answered by the old one's cancel: it is the note for one already started."""
    old = _entry()
    new = _entry(state="running")
    _write_queue(queue, new, recent=[_event(old, "cancelled")])
    _report(queue, new)

    assert _kinds(_page(queue.client, f"/grab?cancelling={new.id}")) == ["note"]


@pytest.mark.parametrize("video", ["a:b c", "YouTube:abc", "../x", "youtube", "",
                                   "youtube:" + "a" * 129, "youtube:abc\n"])
def test_a_forgive_that_isnt_a_video_is_a_400_and_writes_nothing(queue, video):
    """W6. The dead key's own rule, before any write."""
    resp = queue.client.post("/grab/downloads/forgive", data={"video": video})

    assert resp.status_code == 400
    assert _kinds(resp.get_data(as_text=True)) == ["error"]
    assert _marked_pages(resp.get_data(as_text=True)) == ["/grab"]
    assert not queue.asks.exists()


def test_a_forgive_is_asked_and_its_banner_follows_the_files(queue):
    """W6. Asked: the inbox has it. Done: the record is gone, which is said
    otherwise than the ask. Still there and not asked (a lost ask): nothing."""
    killed = _entry()
    _write_queue(queue, dead=[_dead(killed)])

    resp = queue.client.post("/grab/downloads/forgive", data={"video": killed.dead_key})
    assert resp.headers["Location"].endswith(f"/grab?forgiving={killed.dead_key}#downloads")
    assert downloads.pending_asks(queue.asks).forgive == {killed.dead_key}
    asked = _banners(_page(queue.client, resp.headers["Location"].split("#")[0]))
    assert [kind for kind, _ in asked] == ["banner"]

    downloads.take_asks(queue.asks)
    assert _banners(_page(queue.client, f"/grab?forgiving={killed.dead_key}")) == []

    _write_queue(queue)
    done = _banners(_page(queue.client, f"/grab?forgiving={killed.dead_key}"))
    assert [kind for kind, _ in done] == ["banner"]
    assert done != asked


def test_no_banner_is_checked_against_a_file_that_cant_be_read(queue):
    """An unreadable file has no dead records in it as read, which the forgive
    banner would take for "done", beside the notice saying the list can't be
    read. Nothing in it can be checked, so no banner says anything. Kills the
    banner not looking at `unreadable`."""
    queue.path.parent.mkdir(parents=True, exist_ok=True)
    queue.path.write_text("x", encoding="utf-8")

    body = _page(queue.client, "/grab?forgiving=youtube:jMC66Cq9Hd4")

    assert len(_notes(body)) == 1, "the list can't be read"
    assert _banners(body) == []


def test_with_the_queue_never_used_a_forgive_url_is_the_page_from_before(queue):
    """No file and no pump: nothing can have been forgiven, and "Done" for
    any id that looks like one was a claim the page from before the queue
    never made. A bookmark or a hand-typed URL is all that reaches it. Kills
    the "Done" branch reading a view of no file as a file with no records."""
    queue.cfg.queue = QueueSpec(enabled=False)
    assert not queue.path.exists()

    for query in ("?forgiving=youtube:dQw4w9WgXcQ", "?cancelling=0123456789abcdef"):
        assert _page(queue.client, "/grab" + query) == _page(queue.client, "/grab"), query


def test_a_forgive_the_loop_took_says_done_with_the_queue_off_since(queue):
    """What the files say already happened is said whether or not there's a
    pump now: a file a pump wrote, with the video's record gone from it."""
    queue.cfg.queue = QueueSpec(enabled=False)
    _write_queue(queue, admitting=False)

    assert _kinds(_page(queue.client, "/grab?forgiving=youtube:jMC66Cq9Hd4")) == ["banner"]


# ── the Downloads section ────────────────────────────────────────────────


def test_the_downloading_table(queue):
    """Progress in figures and a rule, the cap as the time used of it, and a
    note under that for a second try and for a resume."""
    first = _entry(state="running", kills=1, interrupted=2)
    second = _entry("81189:2:6", state="running", video="other1")
    _write_queue(queue, first, second)
    _report(queue, first, percent=43.2)
    _report(queue, second, percent=None)

    body = _page(queue.client, "/grab")
    one, two = _table(body, DOWNLOADING)

    assert _words(one[0]) == "Mr. Men"
    assert "S02E05" in _words(one[1]) and "Mr. Uppity" in _words(one[1])
    assert "jMC66Cq9Hd4" in _words(one[2])
    assert _words(one[3]).startswith("43%")
    assert 'class="bar"' in one[3] and 'style="width: 43.2%"' in one[3]
    assert 'role="progressbar"' in one[3] and 'aria-valuenow="43.2"' in one[3], "the rule carries its value"
    assert "3h" in _words(one[4]) and "24h" in _words(one[4]), "the time it has had of the cap"
    assert len(_hints(one[4])) == 2, "a second try, and resumed"
    assert 'class="bar"' not in two[3] and "%" not in _words(two[3]), "no size yet"
    assert _hints(two[4]) == []
    assert 'href="https://www.youtube.com/watch?v=jMC66Cq9Hd4" target="_blank" ' \
           'rel="noreferrer noopener"' in body


def test_the_next_up_table_says_who_asked_and_when_each_starts(queue):
    """In start order, each with who asked for it and its start: next, a time
    behind the gap, a provider's slot, and the off switch. Kills each start
    and each origin said alike, and the pass-local gap (the second youtube one
    would be next)."""
    queue.cfg.provider = lambda name: (ProviderSpec(max_per_run=0) if name == "iview"
                                       else ProviderSpec())
    cs_running = _entry("5:1:1", state="running", source="curiositystream", video="cs1",
                        url="https://curiositystream.com/video/1")
    manual = _entry("1:1:1", origin="manual", video="m1", title="Pasted")
    run_now = _entry("2:1:1", origin="run-now", video="r1", title="Pressed")
    cycle = _entry("3:1:1", video="c1", title="Scanned")
    cs = _entry("4:1:1", source="curiositystream", video="cs2", title="Paid",
                url="https://curiositystream.com/video/2")
    off = _entry("6:1:1", source="iview", video="i1", title="Off",
                 url="https://iview.abc.net.au/video/i1")
    _write_queue(queue, cs_running, manual, run_now, cycle, cs, off)
    _report(queue, cs_running)

    rows = _table(_page(queue.client, "/grab"), NEXT_UP)
    titles = [_words(r[1]) for r in rows]
    pasted, pressed, scanned = (_row(rows, t) for t in ("Pasted", "Pressed", "Scanned"))

    assert titles.index(_words(pasted[1])) < titles.index(_words(pressed[1])) \
        < titles.index(_words(scanned[1]))
    assert ["m1" in _words(pasted[2]), "r1" in _words(pressed[2]), "c1" in _words(scanned[2])] == [True] * 3
    assert len({_words(r[3]) for r in (pasted, pressed, scanned)}) == 3, "who asked, for each"
    next_at, next_says = _starts(pasted)
    assert next_at is None and next_says
    gap_at, _ = _starts(pressed)
    assert gap_at is not None and _now() + dt.timedelta(minutes=9) - dt.timedelta(seconds=5) \
        <= gap_at <= _now() + dt.timedelta(minutes=10, seconds=5), "one youtube gap after the first"
    slot_at, slot_says = _starts(_row(rows, "Paid"))
    held_at, held_says = _starts(_row(rows, "Off"))
    assert slot_at is None and "curiositystream" in slot_says
    assert held_at is None and "iview" in held_says
    reasons = {next_says, slot_says.replace("curiositystream", ""), held_says.replace("iview", "")}
    assert len(reasons) == 3, "next, a slot and the off switch are three different things"


def test_an_importing_child_holds_no_slot(queue):
    """curiositystream's built-in cap is one at a time, and a child that has
    reported importing has stopped talking to it, so the next can start.
    While it is still downloading, the next waits for the slot. Kills counting
    importing against max_concurrent."""
    importing = _entry("5:1:1", state="running", source="curiositystream", video="cs1",
                       url="https://curiositystream.com/video/1")
    waiting = _entry("4:1:1", source="curiositystream", video="cs2",
                     url="https://curiositystream.com/video/2")
    _write_queue(queue, importing, waiting)
    _report(queue, importing, phase="importing")

    [row] = _table(_page(queue.client, "/grab"), NEXT_UP)
    _report(queue, importing, phase="downloading")
    [held] = _table(_page(queue.client, "/grab"), NEXT_UP)

    assert _starts(row)[0] is None and "curiositystream" not in _starts(row)[1], "next"
    assert "curiositystream" in _starts(held)[1], "the control: waiting for the slot"


@pytest.mark.parametrize("gap", [None, 0])
def test_an_entry_the_walk_picks_takes_a_slot(queue, gap):
    """curiositystream's one slot, nothing running, two waiting. The pump
    starts the first and counts it (spec §E.3), so the second waits for the
    slot: it can't start one gap later while the first, hours long, is still
    downloading, and with no gap it can't start beside it either. Kills the
    walk not counting its own picks against max_concurrent."""
    queue.cfg.provider = lambda name: ProviderSpec(gap_minutes=gap, max_concurrent=1)
    first = _entry("4:1:1", source="curiositystream", video="cs1", title="First",
                   url="https://curiositystream.com/video/1")
    second = _entry("4:1:2", source="curiositystream", video="cs2", title="Second",
                    url="https://curiositystream.com/video/2")
    _write_queue(queue, first, second)

    rows = _table(_page(queue.client, "/grab"), NEXT_UP)

    assert _starts(_row(rows, "First"))[0] is None
    assert "curiositystream" not in _starts(_row(rows, "First"))[1], "next"
    assert _starts(_row(rows, "Second"))[0] is None
    assert "curiositystream" in _starts(_row(rows, "Second"))[1], "waiting for the slot"
    body = _page(queue.client, "/")
    state, mark, segments = _strip(body)
    assert (state, mark) == ("state", "clock") and _lead(segments[0]) == 2
    assert _when(_strip_html(body)) <= _now(), "the first is due now"


def test_two_episodes_from_one_video_never_start_together(queue):
    """Rule 5 of §E.3: one .part per video. Behind a running download of the
    same video, and behind one the walk has just picked, an entry waits for
    it, with no time. Kills the walk ignoring temp stems, running and picked."""
    queue.cfg.provider = lambda name: ProviderSpec(gap_minutes=0)
    running = _entry("1:1:1", state="running", video="same1")
    behind_running = _entry("1:1:2", video="same1", title="Alpha")
    picked = _entry("1:1:3", video="same2", title="Bravo")
    behind_picked = _entry("1:1:4", video="same2", title="Charlie")
    _write_queue(queue, running, behind_running, picked, behind_picked)
    _report(queue, running)

    rows = _table(_page(queue.client, "/grab"), NEXT_UP)
    alpha, bravo, charlie = (_starts(_row(rows, t)) for t in ("Alpha", "Bravo", "Charlie"))

    assert alpha[0] is None and bravo[0] is None and charlie[0] is None
    assert alpha == charlie, "both wait for their video's download"
    assert bravo != alpha, "and the one between them is next"


def test_a_manual_grab_is_not_held_by_the_off_switch(queue):
    """The off switch names its provider where it holds an entry: a scan's is
    held, a pasted one isn't."""
    queue.cfg.provider = lambda name: ProviderSpec(max_per_run=0)
    _write_queue(queue, _entry(origin="manual"))
    [pasted] = _table(_page(queue.client, "/grab"), NEXT_UP)
    _write_queue(queue, _entry())
    [scanned] = _table(_page(queue.client, "/grab"), NEXT_UP)

    assert "youtube" not in _starts(pasted)[1]
    assert "youtube" in _starts(scanned)[1], "the control: held by the switch"


def test_not_before_holds_an_entry_until_then(queue):
    then = _now() + dt.timedelta(minutes=4, seconds=10)
    _write_queue(queue, _entry(not_before=then))

    [row] = _table(_page(queue.client, "/grab"), NEXT_UP)

    assert _close(_starts(row)[0], then)


def test_a_holding_queue_holds_every_waiting_entry_and_says_why(queue):
    _write_queue(queue, _entry(), _entry("81189:2:6", video="other1"),
                 holding="low disk: 3.1 GB free in staging")

    body = _page(queue.client, "/grab")

    [note] = _notes(body)
    assert "low disk: 3.1 GB free in staging" in note
    rows = _table(body, NEXT_UP)
    assert len(rows) == 2
    assert all("low disk: 3.1 GB free in staging" in _starts(r)[1] for r in rows)


def test_the_skip_and_drop_buttons_post_the_entry_id(queue):
    """Skip for a scan's entry, which lasts retry_days and so has its line;
    Drop for a pasted one, a different button. The line's days are the
    config's."""
    queue.cfg.probe_retry_days = 9
    scanned = _entry()
    pasted = _entry("81189:2:6", origin="manual", video="other1")
    _write_queue(queue, scanned, pasted)

    body = _page(queue.client, "/grab")

    lines = [_words(h) for h in re.findall(r'<p class="hint">(.*?)</p>', _section_html(body), re.S)
             if "<time" not in h]
    assert [re.findall(r"\d+", line) for line in lines] == [["9"]], "the skip's line, with its days"
    rows = _table(body, NEXT_UP)
    buttons = {_words(r[6]) for r in rows}
    assert len(buttons) == 2, "Skip and Drop are two buttons"
    for entry in (scanned, pasted):
        assert f'<input type="hidden" name="id" value="{entry.id}">' in body
    assert body.count('action="/grab/downloads/cancel"') == 2


def test_no_skip_line_when_nothing_can_be_skipped(queue):
    _write_queue(queue, _entry(origin="manual"))

    lines = [h for h in re.findall(r'<p class="hint">(.*?)</p>', _section_html(_page(queue.client, "/grab")),
                                   re.S) if "<time" not in h]
    assert lines == [], "only the Updated line"


def test_the_finished_table_marks_every_result_with_a_mark_and_a_word(queue):
    """Every state has both a mark and a word."""
    e = _entry()
    events = [_event(e, s, f"detail {s}") for s in downloads.EVENTS]
    _write_queue(queue, recent=events)

    body = _page(queue.client, "/grab")

    for state, icon in {"grabbed": "check", "unimported": "x", "failed": "x", "refused": "x",
                        "killed": "x", "cancelled": "minus"}.items():
        assert re.search(f'<span class="pill pill-{state}"><svg class="i"><use href="#i-{icon}"></use>'
                         r'</svg>[^<]*\w[^<]*</span>', body)
        assert f"Detail {state}" in _section(body)


def test_the_skipped_videos_table(queue):
    killed, cancelled = _entry(), _entry("81189:2:6", video="other1")
    until = _now() + dt.timedelta(days=3, hours=1)
    _write_queue(queue, dead=[_dead(killed, "killed", until), _dead(cancelled, "cancelled")])

    body = _page(queue.client, "/grab")
    rows = _table(body, SKIPPED)

    by_video = {_words(r[0]): r for r in rows}
    assert set(by_video) == {"youtube:jMC66Cq9Hd4", "youtube:other1"}
    first, second = by_video["youtube:jMC66Cq9Hd4"], by_video["youtube:other1"]
    assert _words(first[1]) == "Mr. Men S02E05" and _words(second[1]) == "Mr. Men S02E06"
    assert "24h" in _words(first[2]), "killed at the cap"
    assert _words(first[2]) != _words(second[2]), "and the other skipped by hand"
    assert _words(first[3]) == web_module._day(until)
    assert '<input type="hidden" name="video" value="youtube:jMC66Cq9Hd4">' in body
    assert body.count('action="/grab/downloads/forgive"') == 2


def test_an_expired_skip_is_not_listed(queue):
    killed = _entry()
    queue.path.parent.mkdir(parents=True, exist_ok=True)
    _write_queue(queue, dead=[_dead(killed, until=_now() + dt.timedelta(days=1))])
    raw = json.loads(queue.path.read_text(encoding="utf-8"))
    raw["dead"][killed.dead_key]["until"] = downloads.iso(_ago(minutes=1))
    queue.path.write_text(json.dumps(raw), encoding="utf-8")

    assert _table(_page(queue.client, "/grab"), SKIPPED) == []


def test_the_section_says_when_the_list_was_last_written(queue):
    _write_queue(queue, _entry())

    updated = _section_html(_page(queue.client, "/grab")).split("<table>")[0]

    assert _close(_when(updated), _ago(minutes=2))


def test_the_queued_banner_says_where_to_watch_it_when_the_queue_is_on(queue):
    """With the queue on, a grab doesn't finish inside the poll that claims
    it, so the banner says something else than with it off."""
    on = _banners(_page(queue.client, "/grab?queued=1"))
    queue.cfg.queue = QueueSpec(enabled=False)
    off = _banners(_page(queue.client, "/grab?queued=1"))

    assert [kind for kind, _ in on] == [kind for kind, _ in off] == ["banner"]
    assert on != off


def test_the_section_sits_before_todays_tables(queue, tmp_path):
    from reefarr import manualgrab
    _write_queue(queue, _entry())
    manualgrab.queue(queue.cfg.manual_file, {
        "url": "https://www.youtube.com/watch?v=abc", "tvdb_id": 1, "season": 1, "episode": 1,
        "series_title": "S", "episode_title": "E"})

    body = _rendered(_page(queue.client, "/grab"))

    # the Waiting list is where the Drop buttons for pasted grabs are
    assert body.index('id="downloads"') < body.index('action="/grab/forget"')


def test_a_config_that_wont_load_still_shows_the_queue_from_its_default_file(queue, monkeypatch):
    """K.1. The loop carries on with its last good config, and its children
    with it, so the grab page and the strip still say what they're doing,
    from the file where the default config.yml would put it."""
    running = _entry(state="running")
    # a skipped video too: its `until` is clamped to the dead window, which
    # has to be Config's own default here, there being no config to ask
    _write_queue(queue, running, dead=[_dead(_entry("81189:2:6", video="other1"))])
    _report(queue, running)
    monkeypatch.setattr(web_module, "_DOWNLOADS_FILE", queue.path)

    def refuse(path):
        raise SystemExit("series 1 has no sources")

    # manual_file too: _manual_file falls back to Config's, which is this
    monkeypatch.setattr(web_module, "Config", types.SimpleNamespace(
        load=refuse, manual_file=queue.cfg.manual_file))

    body = _page(queue.client, "/grab")

    state, mark, segments = _strip(body)
    assert (state, mark) == ("state live", "down")
    assert segments[0].startswith("Mr. Men S02E05")
    assert "Mr. Uppity" in _section(body)
    assert "youtube:other1" in _section(body)


# ── W7: the tracked-series rows ──────────────────────────────────────────


def _counts(body: str) -> list[tuple[str, str, str, str]]:
    """The tracked-series status cell's counts, as (tone, mark, count, word):
    each state's mark in the colour of its kind, then how many, then its word."""
    return re.findall(r'<span(?: class="soft")?><svg class="i (\w+)" aria-hidden="true">'
                      r'<use href="#i-([\w-]+)"></use></svg>(\d+) ([^<]*)</span>', _rendered(body))


def _said(body: str, kind: str) -> list[str]:
    """The text of each `<p class="{kind}">` on the page: the Settings page
    draws its errors and its saved banners under its heading."""
    return [_words(inner) for inner in
            re.findall(rf'<p class="{kind}">(.*?)</p>', _rendered(body), re.S)]


def _marks(body: str) -> list[tuple[str, str, str]]:
    """_counts without the words."""
    return [(tone, mark, count) for tone, mark, count, _ in _counts(body)]


def _status(q, *results, last_run=None):
    store = StatusStore(q.status_path)
    store.record(1, [_result(status=s, season=2, number=n, detail=f"was {s}") for s, n in results])
    store.save()
    if last_run is not None:
        raw = json.loads(q.status_path.read_text(encoding="utf-8"))
        raw["1"]["last_run"] = downloads.iso(last_run)
        q.status_path.write_text(json.dumps(raw), encoding="utf-8")


def test_the_queues_statuses_wait_and_killed_is_a_problem():
    """W7. Kills a misfiled status."""
    summary = web_module._summarize({"last_run": None, "results": [
        {"season": 1, "number": n, "episode_title": "", "status": s, "detail": ""}
        for n, s in enumerate(["queued", "downloading", "queue-full", "killed"], 1)]})

    assert summary["waiting_count"] == 3
    assert summary["problem_count"] == 1
    assert summary["problem_seasons"][0]["rows"][0]["status"] == "killed"


def test_the_queues_statuses_each_have_a_mark_and_a_word(queue):
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]
    _status(queue, ("queued", 1), ("downloading", 2), ("queue-full", 3), ("killed", 4))

    counts = _counts(_page(queue.client, "/"))

    # each in the colour of its kind: a kill red with the failures, a download
    # moving the accent, and a wait amber; in the order the cell lists them
    assert [(tone, mark, n) for tone, mark, n, _ in counts] == [
        ("bad", "x", "1"), ("live", "down", "1"), ("warn", "clock", "1"), ("warn", "clock", "1")]
    words = [word for *_, word in counts]
    assert all(words) and len(set(words)) == 4, "and each with a word of its own"


def test_a_queued_row_whose_download_since_landed_shows_what_it_became(queue):
    """W7, the overlay. The Run recorded queued an hour ago; the queue grabbed
    it ten minutes ago. Until the next Run the row counts it as landed, not
    as waiting. Kills no overlay."""
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]
    done = _entry("1:2:1")
    _status(queue, ("queued", 1), last_run=_ago(hours=1))
    _write_queue(queue, recent=[_event(done, "grabbed", at=_ago(minutes=10))])

    assert _marks(_page(queue.client, "/")) == [("ok", "check", "1")]


def test_the_overlay_from_the_files():
    """Each branch of it, against a view read from nothing but its arguments."""
    now = _now()
    waiting, running = _entry("1:2:1"), _entry("1:2:2", state="running")
    failed, refused, old = _entry("1:2:3"), _entry("1:2:4"), _entry("1:2:5")
    view = downloads.ViewModel(
        entries=[downloads.EntryView(waiting, "youtube", None),
                 downloads.EntryView(running, "youtube", None)],
        recent=[_event(failed, "failed", "boom", now - dt.timedelta(minutes=5)),
                _event(refused, "refused", "", now - dt.timedelta(minutes=5)),
                _event(old, "killed", "", now - dt.timedelta(hours=3))])
    overlay = web_module._queue_overlay(view, 1)
    ran = downloads.iso(now - dt.timedelta(hours=1))

    def row(number, status="queued"):
        return {"season": 2, "number": number, "status": status, "detail": "d"}

    assert overlay(row(1, "downloading"), ran)["status"] == "queued"
    assert overlay(row(1, "queued"), ran) is None
    assert overlay(row(2), ran)["status"] == "downloading"
    assert overlay(row(3), ran) == {"season": 2, "number": 3, "status": "failed", "detail": "boom",
                                    "since": downloads.iso(now - dt.timedelta(minutes=5))}
    assert overlay(row(4), ran) is None
    assert overlay(row(5), ran) is None, "an event older than the Run that wrote the row"
    assert overlay(row(9), ran) is None
    assert overlay({"season": "2", "number": 3, "status": "queued"}, ran) is None
    assert web_module._queue_overlay(None, 1) is None


def test_an_overlaid_row_says_what_the_queue_has_it_doing():
    """The Run's words were written for the status it gave the row. Moved
    on to another, they'd contradict it: "downloading" beside "in the
    download queue (1 waiting, 0 downloading)", or "queued" beside
    "downloading since 3h ago" after a kill put it back to waiting. So each
    overlaid row has words of the queue's in place of the Run's, and each of
    the four things the queue can have it doing has its own."""
    waiting, running = _entry("1:2:1"), _entry("1:2:2", state="running")
    importing, retry = _entry("1:2:3", state="importing"), _entry("1:2:4", kills=1)
    view = downloads.ViewModel(entries=[downloads.EntryView(e, "youtube", None)
                                        for e in (waiting, running, importing, retry)])
    overlay = web_module._queue_overlay(view, 1)
    ran = downloads.iso(_ago(hours=1))
    queued = "in the download queue (1 waiting, 0 downloading)"
    downloading = "downloading since 3h ago (of 24h)"

    def says(number, status, detail):
        now = overlay({"season": 2, "number": number, "status": status, "detail": detail}, ran)
        return now["status"], now["detail"]

    said = [says(1, "downloading", downloading), says(2, "queued", queued),
            says(3, "queued", queued), says(4, "downloading", downloading)]

    assert [status for status, _ in said] == ["queued", "downloading", "downloading", "queued"]
    details = [detail for _, detail in said]
    assert all(detail and detail not in (queued, downloading) for detail in details)
    assert len(set(details)) == 4


def test_a_failure_queued_again_shows_its_retrys_ending_and_not_its_waiting(queue):
    """runner._enqueue records a failure it queued again as failed, so a
    download that fails every hour stays in the problem pile. While the
    retry waits or runs that holds. Once it's been grabbed, the row isn't a
    problem any more, and the Run that said so can be an hour away."""
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]
    retry = _entry("1:2:1")
    store = StatusStore(queue.status_path)
    store.record(1, [_result(status="failed", season=2, number=1,
                             detail="last try failed 00:05: boom; queued again", requeued=True)])
    store.save()
    stamped = json.loads(queue.status_path.read_text(encoding="utf-8"))
    stamped["1"]["last_run"] = downloads.iso(_ago(hours=1))
    queue.status_path.write_text(json.dumps(stamped), encoding="utf-8")

    _write_queue(queue, retry)
    # the row's own count, not the strip's, which counts the retry as queued
    assert _marks(_page(queue.client, "/")) == [("bad", "x", "1")], "still a failure while its retry waits"

    _write_queue(queue, recent=[_event(retry, "grabbed", "fine", at=_ago(minutes=10))])
    assert _marks(_page(queue.client, "/")) == [("ok", "check", "1")]


def test_the_overlay_leaves_every_other_status_alone(queue):
    """Only queued and downloading are the queue's to answer for, and a
    failure the Run queued again; a failure like this one, which the Run
    didn't hand to the queue, is the Run's word however the episode was
    got since."""
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]
    done = _entry("1:2:1")
    _status(queue, ("failed", 1), last_run=_ago(hours=1))
    _write_queue(queue, recent=[_event(done, "grabbed", at=_ago(minutes=10))])

    assert _marks(_page(queue.client, "/")) == [("bad", "x", "1")]


# ── W9: the rail ─────────────────────────────────────────────────────────


def test_the_queues_routes_say_which_rail_link_they_are():
    """W9, beside test_nav's check of the whole map against the app."""
    assert web_module._NAV_PAGE["grab_cancel"] == "grab"
    assert web_module._NAV_PAGE["grab_forgive"] == "grab"
    assert web_module._NAV_PAGE["save_queue_settings"] == "settings"


# ── W8: the Settings page ────────────────────────────────────────────────
#
# Through the real loader and the real writer, on a config.yml with a comment
# in every block a save touches, since every save has to come back with it.

_SETTINGS_BASE = """\
sonarr:
  url: http://sonarr.invalid

series:
  - tvdb_id: 1
    sources:
      - type: iview
        show: already-configured
"""


def _settings_file(settings_client, extra=""):
    client, config_path = settings_client
    config_path.write_text(_SETTINGS_BASE + extra, encoding="utf-8")
    return client, config_path


def _yaml(config_path) -> dict:
    return ruamel.yaml.YAML(typ="safe").load(config_path.read_text(encoding="utf-8"))


def _form(body: str, action: str, provider: str | None = None) -> dict:
    """What a browser would post from one form on the page, as it was drawn:
    every text, number, hidden and password field with its value (a password
    field has none), and each checkbox only when it's ticked. Read off the
    rendered page, because "the form posts back every key" is a claim about
    the page, not about a dict a test wrote."""
    for form in re.findall(r'<form method="post" action="([^"]*)">(.*?)</form>', body, re.S):
        if form[0] != action:
            continue
        if provider is not None and f'name="provider" value="{provider}"' not in form[1]:
            continue
        data = {}
        for tag in re.findall(r"<input[^>]*>", form[1]):
            name = re.search(r'name="([^"]+)"', tag)
            if name is None:
                continue
            kind = re.search(r'type="([^"]+)"', tag).group(1)
            value = re.search(r'value="([^"]*)"', tag)
            if kind == "checkbox":
                if " checked" in tag:
                    data[name.group(1)] = value.group(1)
                continue
            data[name.group(1)] = html.unescape(value.group(1)) if value else ""
        return data
    raise AssertionError(f"no form posting to {action} for {provider}")


def test_a_login_save_keeps_a_hand_set_gap_and_cap(settings_client):
    """W8, J.3. Somebody sets gap_minutes and max_concurrent by hand, then
    comes to the page to save a login. The provider save removes every key the
    form leaves out, so the form has to draw these and post them back. Kills
    either field missing from the form."""
    client, config_path = _settings_file(settings_client, """
providers:
  curiositystream:
    gap_minutes: 7        # one paid account: go easy
    max_concurrent: 2
""")
    data = _form(client.get("/settings").get_data(as_text=True), "/settings", "curiositystream")
    data.update(username="me@example.invalid", password="pw")

    resp = client.post("/settings", data=data)

    assert resp.status_code == 302
    assert _yaml(config_path)["providers"] == {
        "curiositystream": {"gap_minutes": 7, "max_concurrent": 2}}
    assert "# one paid account: go easy" in config_path.read_text(encoding="utf-8")


def test_blank_gap_and_cap_are_removed(settings_client):
    """W8. Blank is absent, which is the built-in value; a block with nothing
    left in it goes too."""
    client, config_path = _settings_file(settings_client, """
providers:
  youtube:
    gap_minutes: 7
    max_concurrent: 2
""")
    data = _form(client.get("/settings").get_data(as_text=True), "/settings", "youtube")
    data.update(gap_minutes="", max_concurrent="")

    assert client.post("/settings", data=data).status_code == 302
    assert "providers" not in _yaml(config_path)


@pytest.mark.parametrize("gap, cap, stored", [
    ("0", "", {"gap_minutes": 0}), ("30", "3", {"gap_minutes": 30, "max_concurrent": 3}),
    ("2.5", "", {"gap_minutes": 2.5}), (" 1440 ", "50.0", {"gap_minutes": 1440, "max_concurrent": 50})])
def test_a_gap_and_cap_are_written_as_the_numbers_they_are(settings_client, gap, cap, stored):
    """0 is allowed and means no gap; whole numbers are written without a .0,
    and what's written is what the loader reads back."""
    client, config_path = _settings_file(settings_client)

    resp = client.post("/settings", data={"provider": "youtube", "gap_minutes": gap,
                                          "max_concurrent": cap})

    assert resp.status_code == 302
    assert _yaml(config_path)["providers"]["youtube"] == stored
    assert ".0" not in config_path.read_text(encoding="utf-8").split("providers:")[1]
    loaded = config_mod.Config.load(config_path).provider("youtube")
    assert (loaded.gap_minutes, loaded.max_concurrent) == (stored.get("gap_minutes"),
                                                           stored.get("max_concurrent"))


@pytest.mark.parametrize("field, value, said", [
    ("max_concurrent", "0", "providers.youtube.max_concurrent has to be a whole number from 1 to 50"),
    ("max_concurrent", "1.5", "providers.youtube.max_concurrent has to be a whole number from 1 to 50"),
    ("max_concurrent", "51", "providers.youtube.max_concurrent has to be a whole number from 1 to 50"),
    ("gap_minutes", "-1", "providers.youtube.gap_minutes has to be a number from 0 to 1440"),
    ("gap_minutes", "1441", "providers.youtube.gap_minutes has to be a number from 0 to 1440"),
    ("gap_minutes", "nan", "providers.youtube.gap_minutes has to be a number from 0 to 1440, "
                           "and infinity and NaN aren't"),
    ("gap_minutes", "inf", "providers.youtube.gap_minutes has to be a number from 0 to 1440, "
                           "and infinity and NaN aren't"),
    ("gap_minutes", "soon", "providers.youtube.gap_minutes has to be a number from 0 to 1440"),
    # digits past a float's range: float() alone makes them inf, and the
    # sentence would be about infinity, which nobody typed
    ("gap_minutes", "9" * 400, "providers.youtube.gap_minutes has to be a number from 0 to 1440"),
    ("max_concurrent", "1" * 400,
     "providers.youtube.max_concurrent has to be a whole number from 1 to 50"),
])
def test_a_gap_or_cap_the_loader_would_refuse_is_refused_in_its_words(settings_client, field,
                                                                      value, said):
    """W8. The loader's own check and its own sentence (not the page's: what
    follows it is), and nothing written: not config.yml, and not a login
    posted with it. Kills a second validator, and a refusal checked after the
    login is saved."""
    client, config_path = _settings_file(settings_client)
    before = config_path.read_text(encoding="utf-8")
    credentials_file = config_mod.Config.load(config_path).credentials_file

    resp = client.post("/settings", data={"provider": "curiositystream", field: value,
                                          "username": "me", "password": "pw"})

    assert resp.status_code == 400
    [refused] = _said(resp.get_data(as_text=True), "error")
    assert said.replace("youtube", "curiositystream") in refused
    assert config_path.read_text(encoding="utf-8") == before
    assert not credentials_file.exists()


def test_the_provider_forms_draw_the_built_ins_and_no_browser_bound(settings_client):
    """The placeholders are downloads.py's built-ins, and the two inputs carry
    no min: a bound the browser enforces refuses the whole form over a hand
    edit. Max per run's own min="0" is left as it was."""
    client, _ = _settings_file(settings_client)
    body = client.get("/settings").get_data(as_text=True)

    def tag(provider, name):
        return re.search(rf'<input[^>]*id="{provider}_{name}"[^>]*>', body).group(0)

    def shown(provider, name):
        """The numbers in the field's placeholder."""
        return re.findall(r"\d+", re.search(r'placeholder="([^"]*)"', tag(provider, name)).group(1))

    assert shown("youtube", "gap_minutes") == ["10"]
    assert shown("curiositystream", "gap_minutes") == ["30"]
    assert shown("iview", "gap_minutes") == ["5"]
    assert shown("youtube", "max_concurrent") == [], "no built-in cap"
    assert shown("curiositystream", "max_concurrent") == ["1"]
    for provider in ("youtube", "curiositystream", "iview"):
        for name in ("gap_minutes", "max_concurrent"):
            assert "min=" not in tag(provider, name) and "max=" not in tag(provider, name)
            assert 'type="number"' in tag(provider, name) and 'step="any"' in tag(provider, name)
    assert 'min="0"' in tag("youtube", "max_per_run")
    assert "min=" not in re.search(r'<input[^>]*id="queue_limit"[^>]*>', body).group(0)
    assert "min=" not in re.search(r'<input[^>]*id="queue_max_hours"[^>]*>', body).group(0)


def test_a_fractional_gap_is_drawn_as_it_is_and_a_whole_one_without_a_point(settings_client):
    client, _ = _settings_file(settings_client, """
providers:
  youtube:
    gap_minutes: 2.5
  iview:
    gap_minutes: 30.0
""")
    body = client.get("/settings").get_data(as_text=True)

    assert re.search(r'id="youtube_gap_minutes"[^>]*value="2.5"', body)
    assert re.search(r'id="iview_gap_minutes"[^>]*value="30"', body)


def test_the_queue_form_saved_unchanged_writes_nothing(settings_client):
    """W8. update_settings against _QUEUE_DEFAULTS: a form nobody changed
    leaves config.yml byte for byte, and never adds `enabled: false`. Kills
    the defaults not being passed, and the hours drawn as 24.0 (which the
    loader reads the same and a save would write as a change)."""
    client, config_path = _settings_file(settings_client)
    before = config_path.read_text(encoding="utf-8")
    data = _form(client.get("/settings").get_data(as_text=True), "/settings/queue")

    resp = client.post("/settings/queue", data=data)

    assert resp.status_code == 302
    assert data == {"limit": "5", "max_hours": "24"}
    assert config_path.read_text(encoding="utf-8") == before


def test_the_queue_form_writes_what_was_changed_and_the_loader_reads_it(settings_client):
    client, config_path = _settings_file(settings_client)

    resp = client.post("/settings/queue", data={"queue_enabled": "1", "limit": "7",
                                                "max_hours": "48"})

    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/settings?block=queue")
    assert _yaml(config_path)["queue"] == {"enabled": True, "limit": 7, "max_hours": 48}
    assert config_mod.Config.load(config_path).queue == QueueSpec(enabled=True, limit=7,
                                                                  max_hours=48.0)
    assert len(_said(client.get(resp.headers["Location"]).get_data(as_text=True), "banner")) == 1
    assert _said(client.get("/settings").get_data(as_text=True), "banner") == [], "only after a save"


def test_the_queue_form_draws_the_file_and_unticking_writes_false(settings_client):
    """The box is ticked because config.yml says so, the hours without .0,
    and an explicit false for a key that's there is a real change."""
    client, config_path = _settings_file(settings_client, """
queue:
  enabled: true     # switched on after one restart under tini
  limit: 3
  max_hours: 12.5
""")
    data = _form(client.get("/settings").get_data(as_text=True), "/settings/queue")
    assert data == {"queue_enabled": "1", "limit": "3", "max_hours": "12.5"}

    del data["queue_enabled"]
    client.post("/settings/queue", data=data)

    assert _yaml(config_path)["queue"] == {"enabled": False, "limit": 3, "max_hours": 12.5}
    assert "# switched on after one restart under tini" in config_path.read_text(encoding="utf-8")


def test_the_cap_hint_gives_the_skip_window_the_config_has(settings_client):
    """Killed twice, skipped for probe_retry_days: the config's, not a number
    written into the page. The kill cap's hint ends with it."""
    client, _ = _settings_file(settings_client, "\nprobe_retry_days: 9\n")

    body = client.get("/settings").get_data(as_text=True)

    hint = re.search(r'<label for="queue_max_hours">.*?<span class="hint">(.*?)</span>', body, re.S)
    assert re.findall(r"\d+", hint.group(1))[-1] == "9"


def test_blank_queue_numbers_are_the_defaults(settings_client):
    client, config_path = _settings_file(settings_client, "\nqueue:\n  limit: 3\n  max_hours: 12\n")

    client.post("/settings/queue", data={"limit": "", "max_hours": ""})

    assert _yaml(config_path)["queue"] == {"limit": 5, "max_hours": 24}


@pytest.mark.parametrize("field, value, said", [
    ("max_hours", "nan", "queue.max_hours has to be a number from 1 to 336, and infinity and "
                         "NaN aren't"),
    ("max_hours", "0.5", "queue.max_hours has to be a number from 1 to 336"),
    ("max_hours", "337", "queue.max_hours has to be a number from 1 to 336"),
    ("limit", "0", "queue.limit has to be a whole number from 1 to 50"),
    ("limit", "2.5", "queue.limit has to be a whole number from 1 to 50"),
    ("limit", "five", "queue.limit has to be a whole number from 1 to 50"),
    # the loader's sentence for the same digits in config.yml, an int there:
    # not the one about infinity that float() alone would lead to
    ("limit", "1" * 400, "queue.limit has to be a whole number from 1 to 50"),
    ("max_hours", "9" * 400, "queue.max_hours has to be a number from 1 to 336"),
])
def test_a_queue_number_the_loader_would_refuse_is_refused_in_its_words(settings_client, field,
                                                                        value, said):
    """W8. The loader's sentence (not the page's: what follows it is), a 400,
    Settings still marked in the rail, and nothing written, the box
    included."""
    client, config_path = _settings_file(settings_client)
    before = config_path.read_text(encoding="utf-8")
    data = {"queue_enabled": "1", "limit": "5", "max_hours": "24", field: value}

    resp = client.post("/settings/queue", data=data)
    body = resp.get_data(as_text=True)

    assert resp.status_code == 400
    [refused] = _said(body, "error")
    assert said in refused
    assert _marked_pages(body) == ["/settings"]
    assert config_path.read_text(encoding="utf-8") == before


def test_max_per_run_says_what_it_counts_once_the_queue_is_on(settings_client):
    """With the queue on, a scan hands its downloads over rather than making
    them, so what Max per run counts is said differently."""
    def hint(body):
        found = re.search(r'<label for="youtube_max_per_run">.*?<span class="hint">(.*?)</span>', body, re.S)
        return _words(found.group(1))

    client, _ = _settings_file(settings_client, "\nqueue:\n  enabled: true\n")
    on = hint(client.get("/settings").get_data(as_text=True))
    _settings_file(settings_client)
    off = hint(client.get("/settings").get_data(as_text=True))

    assert on and off and on != off
