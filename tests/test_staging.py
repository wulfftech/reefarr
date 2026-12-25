"""Confirming Sonarr actually took a file, and the sweep for the ones it didn't.

The case that started this: on 2026-09-08 a Tom Scott episode sat in staging for
five days. Sonarr parsed the name fine, the DownloadedEpisodesScan never took,
and the identical scan sent again imported it at once. The grab had been logged
as a success the moment the scan was sent.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from helpers import candidate, episode
from reefarr import naming, staging
from reefarr.__main__ import _report
from reefarr.config import SeriesSpec, SourceSpec
from reefarr.runner import Result
from reefarr.sonarr import Sonarr
from reefarr.statuscache import StatusStore

OURS = "Tom Scott - S2026E25 [WEBDL-2160p][Opus][AV1]-youtube"


def _touch(directory, name, age_seconds=0.0, content=b"x"):
    path = directory / name
    path.write_bytes(content)
    if age_seconds:
        then = time.time() - age_seconds
        os.utime(path, (then, then))
    return path


class _Sonarr:
    """Imports on the scan numbers listed in `takes_on` (1-based), by deleting the
    file the way a Move import would. `running=True` means commands never finish;
    `polls` is how many times the wait sleeps before it answers."""

    def __init__(self, staging_dir, takes_on=(1,), running=False, raises=False, message="",
                 no_id=False, rejections=None, polls=0):
        self.staging_dir = staging_dir
        self.takes_on = set(takes_on)
        self.running = running
        self.raises = raises
        self.message = message
        self.no_id = no_id
        self.rejections = rejections
        self.polls = polls
        self.scans: list[str] = []

    def scan(self, path, import_mode="Move"):
        self.scans.append(path)
        if len(self.scans) in self.takes_on:
            (self.staging_dir / path.rsplit("/", 1)[1]).unlink(missing_ok=True)
        return {} if self.no_id else {"id": len(self.scans)}

    def wait_for_command(self, command_id, timeout, sleep=time.sleep, **kw):
        for _ in range(self.polls):
            sleep(0)
        if self.raises:
            raise ConnectionError("sonarr went away mid-import")
        if self.running or command_id is None:
            return None
        return {"id": command_id, "status": "completed", "message": self.message}

    def import_rejections(self, path):
        if self.rejections is None:
            raise ConnectionError("no preview today")
        return self.rejections


# ── which files are ours ─────────────────────────────────────────────────────


def test_staged_finds_the_exact_release_and_nothing_else(tmp_path):
    _touch(tmp_path, ".tvg-youtube-abc.mkv")                   # downloader's temp
    _touch(tmp_path, f"{OURS}.mkv.part")                        # died mid-download
    _touch(tmp_path, "Tom Scott - S2026E24 [WEBDL-2160p][Opus][AV1]-youtube.mkv")  # a sibling
    wanted = _touch(tmp_path, f"{OURS}.mkv")
    assert staging.staged(tmp_path, OURS) == wanted


def test_staged_ignores_a_same_named_file_that_isnt_media(tmp_path):
    # same stem, so only the media filter can be what turns it away
    _touch(tmp_path, f"{OURS}.vtt")
    assert staging.staged(tmp_path, OURS) is None


def test_staged_is_none_when_absent_or_no_directory(tmp_path):
    assert staging.staged(tmp_path, OURS) is None
    assert staging.staged(tmp_path / "missing", OURS) is None


def test_leftovers_are_old_finished_files_of_ours_only(tmp_path):
    old = _touch(tmp_path, f"{OURS}.mkv", age_seconds=3600)
    _touch(tmp_path, "Tom Scott - S2026E24 [WEBDL-2160p][Opus][AV1]-youtube.mkv")  # too young
    _touch(tmp_path, "holiday-video.mkv", age_seconds=3600)    # not named by this project
    _touch(tmp_path, ".tvg-youtube-abc.mkv", age_seconds=3600)  # a temp, downloader.py's to clean
    _touch(tmp_path, f"{OURS}.nfo", age_seconds=3600)           # not media
    assert staging.leftovers(tmp_path, min_age=300) == [old]
    assert staging.leftovers(tmp_path / "missing") == []


def test_the_sweep_filter_matches_what_release_name_actually_writes(tmp_path):
    stem = naming.release_name("Planet America", 2026, 23, "Socialist States of America?",
                               720, "avc1", "mp4a", "iview")
    path = _touch(tmp_path, f"{stem}.mkv", age_seconds=3600)
    assert staging.leftovers(tmp_path) == [path]


# ── import_file ──────────────────────────────────────────────────────────────


def test_a_file_that_leaves_on_the_first_scan_is_imported(tmp_path):
    path = _touch(tmp_path, f"{OURS}.mkv")
    sonarr = _Sonarr(tmp_path, takes_on=(1,))
    outcome = staging.import_file(sonarr, path, "/downloads/reefarr/")
    assert outcome.state == "imported"
    assert sonarr.scans == [f"/downloads/reefarr/{OURS}.mkv"]  # the trailing slash doesn't double up


def test_the_tom_scott_case_takes_a_second_scan(tmp_path):
    path = _touch(tmp_path, f"{OURS}.mkv")
    sonarr = _Sonarr(tmp_path, takes_on=(2,))
    outcome = staging.import_file(sonarr, path, "/downloads/reefarr")
    assert outcome.state == "imported"
    assert "scan 2" in outcome.detail
    assert len(sonarr.scans) == 2


def test_a_file_sonarr_never_takes_is_stuck_and_left_alone(tmp_path):
    path = _touch(tmp_path, f"{OURS}.mkv")
    sonarr = _Sonarr(tmp_path, takes_on=(), message="Failed to import")
    outcome = staging.import_file(sonarr, path, "/downloads/reefarr")
    assert outcome.state == "stuck"
    assert "Failed to import" in outcome.detail  # no preview available: the command's own word
    assert len(sonarr.scans) == staging.IMPORT_ATTEMPTS
    assert path.exists(), "a refused file is evidence — nothing here deletes it"


def test_stuck_says_why_in_sonarrs_own_words(tmp_path):
    path = _touch(tmp_path, f"{OURS}.mkv")
    sonarr = _Sonarr(tmp_path, takes_on=(), message="Failed to import",
                     rejections=["Not an upgrade for existing episode file(s)"])
    outcome = staging.import_file(sonarr, path, "/downloads/reefarr")
    assert "Not an upgrade for existing episode file(s)" in outcome.detail


def test_a_running_import_is_pending_and_not_scanned_again(tmp_path):
    path = _touch(tmp_path, f"{OURS}.mkv")
    sonarr = _Sonarr(tmp_path, takes_on=(), running=True)
    outcome = staging.import_file(sonarr, path, "/downloads/reefarr", timeout=600)
    assert outcome.state == "pending"
    assert "after 600s" in outcome.detail
    assert len(sonarr.scans) == 1


@pytest.mark.parametrize("kw, says", [
    (dict(raises=True), "lost track"),          # Sonarr went away mid-wait
    (dict(no_id=True), "no command to follow"),  # nothing was ever waited on
])
def test_pending_says_what_actually_happened(tmp_path, kw, says):
    path = _touch(tmp_path, f"{OURS}.mkv")
    sonarr = _Sonarr(tmp_path, takes_on=(), **kw)
    outcome = staging.import_file(sonarr, path, "/downloads/reefarr")
    assert outcome.state == "pending"
    assert says in outcome.detail
    assert "600s" not in outcome.detail, "no ten-minute wait happened, so don't claim one"
    assert len(sonarr.scans) == 1


def test_the_wait_ticks_so_the_ui_can_see_it(tmp_path):
    path = _touch(tmp_path, f"{OURS}.mkv")
    ticks = []
    sonarr = _Sonarr(tmp_path, takes_on=(1,), polls=3)
    staging.import_file(sonarr, path, "/downloads/reefarr", tick=lambda: ticks.append(1))
    assert len(ticks) == 3


# ── the sweep ────────────────────────────────────────────────────────────────


def test_sweep_gives_each_leftover_one_scan(tmp_path):
    stuck = _touch(tmp_path, f"{OURS}.mkv", age_seconds=3600)
    fixed = _touch(tmp_path, "Tom Scott - S2026E24 [WEBDL-2160p][Opus][AV1]-youtube.mkv", age_seconds=3600)
    _touch(tmp_path, "Tom Scott - S2026E26 [WEBDL-2160p][Opus][AV1]-youtube.mkv")  # too young to touch

    class _Picky(_Sonarr):
        def scan(self, path, import_mode="Move"):
            self.scans.append(path)
            if fixed.name in path:
                fixed.unlink()
            return {"id": len(self.scans)}

    sonarr = _Picky(tmp_path, takes_on=())
    outcomes = dict(staging.sweep(sonarr, tmp_path, "/downloads/reefarr"))
    assert len(sonarr.scans) == 2
    assert outcomes[fixed].state == "imported"
    assert outcomes[stuck].state == "stuck"


OTHER = "Tom Scott - S2026E24 [WEBDL-2160p][Opus][AV1]-youtube"


def test_leftovers_leave_a_skipped_stem_out_and_nothing_else(tmp_path):
    """A file somebody else is still handing to Sonarr must not be scanned by
    the sweep as well — two scans, two reports, two notifications. Matched on
    the whole stem: the sibling beside it is an ordinary leftover still."""
    _touch(tmp_path, f"{OURS}.mkv", age_seconds=3600)
    other = _touch(tmp_path, f"{OTHER}.mkv", age_seconds=3600)
    assert staging.leftovers(tmp_path, skip=frozenset({OURS})) == [other]


def test_the_sweep_never_scans_a_skipped_file(tmp_path):
    """Through sweep(), so the skip has to be passed on to leftovers to count."""
    skipped = _touch(tmp_path, f"{OURS}.mkv", age_seconds=3600)
    other = _touch(tmp_path, f"{OTHER}.mkv", age_seconds=3600)
    sonarr = _Sonarr(tmp_path, takes_on=(1,))
    outcomes = dict(staging.sweep(sonarr, tmp_path, "/downloads/reefarr", skip=frozenset({OURS})))
    assert sonarr.scans == [f"/downloads/reefarr/{other.name}"]
    assert list(outcomes) == [other]
    assert skipped.exists()


def test_the_ledger_is_beside_the_status_cache_and_the_runner_opens_that_one(tmp_path):
    """One derivation of the path, used by the Runner and by anything else that
    records into the same ledger. A second copy that drifted would write a
    ledger nobody reads, which only shows as a re-download."""
    from test_probecache import make_runner

    runner = make_runner(tmp_path)
    assert staging.ledger_path(runner.cfg) == Path(runner.cfg.status_cache).with_name(".staging-ledger.json")
    assert runner.ledger.path == staging.ledger_path(runner.cfg)


# ── the ledger ───────────────────────────────────────────────────────────────


def test_ledger_round_trips_and_forgets_files_that_left(tmp_path):
    staged_dir = tmp_path / "staging"
    staged_dir.mkdir()
    _touch(staged_dir, f"{OURS}.mkv")
    ledger = staging.Ledger(tmp_path / "ledger.json")
    ledger.record(f"{OURS}.mkv", "youtube:v1")
    ledger.record("gone.mkv", "youtube:v0")
    ledger.save(staged_dir)

    again = staging.Ledger(tmp_path / "ledger.json")
    assert again.came_from(f"{OURS}.mkv", "youtube:v1")
    assert not again.came_from(f"{OURS}.mkv", "youtube:v2")
    assert json.loads((tmp_path / "ledger.json").read_text()) == {f"{OURS}.mkv": "youtube:v1"}


def test_a_corrupt_ledger_is_an_empty_one(tmp_path):
    (tmp_path / "ledger.json").write_text("{nope", encoding="utf-8")
    assert not staging.Ledger(tmp_path / "ledger.json").came_from("x.mkv", "youtube:v1")


# ── following a Sonarr command ───────────────────────────────────────────────


def _polling_sonarr(states):
    sonarr = Sonarr("http://sonarr.invalid", "key")
    seen = iter(states)
    sonarr.command = lambda command_id: {"id": command_id, "status": next(seen)}
    return sonarr


def test_wait_for_command_polls_until_finished():
    sonarr = _polling_sonarr(["queued", "started", "completed"])
    slept = []
    done = sonarr.wait_for_command(7, timeout=60, sleep=slept.append, clock=lambda: 0.0)
    assert done["status"] == "completed"
    assert len(slept) == 2


def test_wait_for_command_gives_up_at_the_timeout():
    sonarr = _polling_sonarr(["started"] * 10)
    ticks = iter(range(0, 1000, 30))
    assert sonarr.wait_for_command(7, timeout=60, sleep=lambda s: None, clock=lambda: next(ticks)) is None


def test_wait_for_command_with_no_id_has_nothing_to_follow():
    sonarr = _polling_sonarr([])
    assert sonarr.wait_for_command(None, timeout=60) is None


def test_import_rejections_reads_the_manual_import_preview(monkeypatch):
    sonarr = Sonarr("http://sonarr.invalid", "key")
    asked = {}

    def fake_get(path, **params):
        asked.update(path=path, **params)
        return [{"rejections": [{"reason": "Not an upgrade for existing episode file(s)", "type": "permanent"},
                                {"reason": "Not an upgrade for existing episode file(s)", "type": "permanent"}]}]

    monkeypatch.setattr(sonarr, "_get", fake_get)
    assert sonarr.import_rejections("/downloads/reefarr/x.mkv") == ["Not an upgrade for existing episode file(s)"]
    assert asked["path"] == "manualimport" and asked["folder"] == "/downloads/reefarr/x.mkv"


# ── through the runner ───────────────────────────────────────────────────────


class _FakeSource:
    name = "youtube"
    ytdl_opts: dict = {}

    def __init__(self, cands):
        self._cands = cands

    def enumerate(self, limit):
        return self._cands

    def resolve(self, cand):
        return cand


def _runner(tmp_path, monkeypatch, downloaded, ident="v1"):
    import reefarr.runner as runner_mod
    from test_probecache import make_runner

    cand = candidate(source="youtube", ident=ident, title="A Real Episode", air="2026-08-17", resolved=True)
    runner = make_runner(tmp_path, max_per_run=20)

    def fake_download(cand, staging_dir, stem, cfg, progress_hook=None):
        downloaded.append(cand.id)
        return _touch(staging_dir, f"{stem}.mkv", content=cand.id.encode())

    monkeypatch.setattr(runner_mod, "build", lambda *a, **k: _FakeSource([cand]))
    monkeypatch.setattr(runner_mod, "download", fake_download)
    runner.verify_parse = False
    runner.dry_run = False
    runner.cfg.staging_dir.mkdir(parents=True, exist_ok=True)
    return runner


def _episode_and_plan(runner):
    ep = episode(title="A Real Episode", air="2026-08-17")
    spec = SeriesSpec(tvdb_id=1, sources=[SourceSpec(type="youtube", options={"url": "u"})])
    plan = runner._plan(spec, [ep], "A Show")
    stem = naming.release_name("A Show", ep.season, ep.number, ep.title, 720, None, None, "youtube")
    return spec, ep, plan, stem


def test_a_leftover_from_this_same_video_is_imported_not_downloaded(tmp_path, monkeypatch):
    downloaded: list = []
    runner = _runner(tmp_path, monkeypatch, downloaded, ident="v1")
    spec, ep, plan, stem = _episode_and_plan(runner)
    staged = _touch(runner.cfg.staging_dir, f"{stem}.mkv")
    runner.ledger.record(staged.name, "youtube:v1")
    runner.sonarr = _Sonarr(runner.cfg.staging_dir, takes_on=(1,))

    result = runner._fulfil(spec, "A Show", ep, plan)

    assert result.status == "grabbed", result.detail
    assert downloaded == [], "the file was already there — nothing should be fetched"
    assert runner.budget == 20, "handing over a staged file costs no budget"
    assert not staged.exists()


@pytest.mark.parametrize("ledger_says", ["youtube:v0", None])
def test_a_same_named_leftover_from_another_video_is_downloaded_over(tmp_path, monkeypatch, ledger_says):
    # an earlier run fuzzy-matched a different upload under this exact name, and
    # the plan now points at the right one: fetching it is the fix, not a waste
    downloaded: list = []
    runner = _runner(tmp_path, monkeypatch, downloaded, ident="v1")
    spec, ep, plan, stem = _episode_and_plan(runner)
    _touch(runner.cfg.staging_dir, f"{stem}.mkv", content=b"v0")
    if ledger_says:
        runner.ledger.record(f"{stem}.mkv", ledger_says)
    seen = {}

    class _Watching(_Sonarr):
        def scan(self, path, import_mode="Move"):
            seen["bytes"] = (self.staging_dir / path.rsplit("/", 1)[1]).read_bytes()
            return super().scan(path, import_mode)

    runner.sonarr = _Watching(runner.cfg.staging_dir, takes_on=(1,))

    result = runner._fulfil(spec, "A Show", ep, plan)

    assert result.status == "grabbed", result.detail
    assert downloaded == ["v1"]
    assert seen["bytes"] == b"v1", "Sonarr must be handed the new match, not the stale file"


def test_a_file_sonarr_refuses_is_reported_unimported(tmp_path, monkeypatch):
    runner = _runner(tmp_path, monkeypatch, [])
    spec, ep, plan, stem = _episode_and_plan(runner)
    runner.sonarr = _Sonarr(runner.cfg.staging_dir, takes_on=(),
                            rejections=["Not an upgrade for existing episode file(s)"])

    result = runner._fulfil(spec, "A Show", ep, plan)

    assert result.status == "unimported"
    assert f"{stem}.mkv" in result.detail
    assert "Not an upgrade" in result.detail


@pytest.mark.parametrize("kw, says", [
    (dict(takes_on=(), running=True), "not confirmed yet"),
    (dict(takes_on=(2,)), "scan 2"),
])
def test_a_slow_or_second_try_import_is_still_a_grab_that_says_so(tmp_path, monkeypatch, kw, says):
    runner = _runner(tmp_path, monkeypatch, [])
    spec, ep, plan, stem = _episode_and_plan(runner)
    runner.sonarr = _Sonarr(runner.cfg.staging_dir, **kw)

    result = runner._fulfil(spec, "A Show", ep, plan)

    assert result.status == "grabbed"
    assert says in result.detail
    assert _report([result]) == 0


def test_only_a_full_real_cycle_sweeps(tmp_path, monkeypatch):
    runner = _runner(tmp_path, monkeypatch, [])
    calls = []
    monkeypatch.setattr(runner, "_sweep_staging", lambda: calls.append(1))
    # a real configured series, so only_tvdb=1 gets past run()'s "not configured"
    # early exit and actually reaches the guard under test
    runner.cfg.series = [SeriesSpec(tvdb_id=1, sources=[])]
    monkeypatch.setattr(runner, "_run_series", lambda spec: ([], None))

    runner.run()                      # a full cycle
    runner.run(only_tvdb=1)           # somebody pressed Run now on one series
    runner.dry_run = True
    runner.run()                      # a dry run sends nothing to Sonarr
    assert len(calls) == 1


def test_a_sweep_that_falls_over_doesnt_stop_the_run(tmp_path, monkeypatch):
    runner = _runner(tmp_path, monkeypatch, [])
    _touch(runner.cfg.staging_dir, f"{OURS}.mkv", age_seconds=3600)

    def boom(*a, **k):
        raise ConnectionError("sonarr is down")

    monkeypatch.setattr(staging, "sweep", boom)
    runner.cfg.series = []
    assert runner.run() == []


def test_what_the_sweep_leaves_is_recorded_for_the_web_ui(tmp_path, monkeypatch):
    runner = _runner(tmp_path, monkeypatch, [])
    stuck = _touch(runner.cfg.staging_dir, f"{OURS}.mkv", age_seconds=3600)
    runner.sonarr = _Sonarr(runner.cfg.staging_dir, takes_on=(),
                            rejections=["Not an upgrade for existing episode file(s)"])
    runner.cfg.series = []

    runner.run()

    rows = StatusStore(runner.cfg.status_cache).staging()
    assert [r["file"] for r in rows] == [stuck.name]
    assert "Not an upgrade" in rows[0]["detail"]


def test_unimported_makes_a_one_shot_run_exit_non_zero(capsys):
    row = Result(series="A Show", season=2026, number=25, episode_title="x", status="unimported",
                 detail="Sonarr didn't import it")
    assert _report([row]) == 1
    assert "unimported (1)" in capsys.readouterr().out


# ── sonarr.url's login, in what a failure says ───────────────────────────────
#
# A proxy with basic auth in front of Sonarr takes its user:password in
# sonarr.url, and requests keeps that in every URL it prepares. An HTTPError
# reads "503 Server Error: ... for url: <that URL>", so the login went into
# import_file's "lost track" detail, which the tracked-series page shows to
# anybody on the LAN, and into the fetch loop's log as a run's traceback every
# cycle Sonarr was failing.

_LOGIN_URL = "http://tvg:S3cretPassw0rd@sonarr.lan:8989"


@pytest.mark.parametrize("url, asks, login", [
    (_LOGIN_URL, "http://sonarr.lan:8989", ("tvg", "S3cretPassw0rd")),
    # unescaped the way requests unescapes it, so the header is what it was
    ("http://tvg:pa%40ss@sonarr.lan/sonarr", "http://sonarr.lan/sonarr", ("tvg", "pa@ss")),
    # an @ typed into the password as it is: the host is after the last one
    ("http://tvg:pa@ss@sonarr.lan", "http://sonarr.lan", ("tvg", "pa@ss")),
    # a user with no password, which requests sends no login for at all
    ("http://tvg@sonarr.lan", "http://sonarr.lan", None),
    ("http://sonarr:8989/", "http://sonarr:8989", None),
    # an IPv6 literal missing its "]", which urlsplit refuses outright
    # (ValueError: Invalid IPv6 URL). Handed on as typed, for requests to
    # refuse on the first call the way it always has: web._load builds the
    # client outside _read_config's try, and create_app handles ConfigRefused
    # and SonarrDown only, so a ValueError out of Sonarr.__init__ is a bare 500
    # on every page — the Sonarr-down and config-refused pages that exist to
    # explain exactly this kind of typo included — and a traceback in the log
    # at every 3-second /progress.json poll from an open tab.
    ("http://[::1:8989", "http://[::1:8989", None),
], ids=["login", "escaped", "at-in-password", "user-only", "none", "unsplittable"])
def test_the_client_asks_without_sonarr_urls_login_and_sends_it_apart(url, asks, login):
    import types

    sonarr = Sonarr(url, "key")
    asked = []
    sonarr.session.get = lambda u, **kw: asked.append(u) or types.SimpleNamespace(
        raise_for_status=lambda: None, json=lambda: [])

    sonarr.all_series()

    assert asked == [f"{asks}/api/v3/series"]
    assert getattr(sonarr.session, "auth", None) == login


@pytest.fixture
def installed_requests(monkeypatch):
    """The requests that's really installed, behind the client, with a
    transport that answers in-process: nothing here leaves the machine."""
    import reefarr.sonarr as sonarr_module
    from test_notify import _installed_requests

    real = _installed_requests()
    if real is None:
        pytest.skip("requests isn't installed here: it's a runtime dependency, not a test one")
    monkeypatch.setattr(sonarr_module, "requests", real)
    return real


def _answering(real, answers: dict):
    """A transport adapter for `real` answering {(method, path): (status, body)},
    keeping every request it was handed, the way HTTPAdapter builds a response."""
    from urllib.parse import urlsplit

    class _Adapter(real.adapters.BaseAdapter):
        seen: list = []

        def send(self, request, **kwargs):
            self.seen.append(request)
            status, body = answers[(request.method, urlsplit(request.url).path)]
            response = real.Response()
            response.status_code, response.reason = status, "Nope"
            response.url, response.request = request.url, request
            response._content = json.dumps(body).encode()
            return response

        def close(self):
            pass

    return _Adapter()


def test_a_lost_import_says_so_without_sonarr_urls_login(tmp_path, installed_requests):
    adapter = _answering(installed_requests, {
        ("POST", "/api/v3/command"): (201, {"id": 5}),
        ("GET", "/api/v3/command/5"): (503, {}),
    })
    sonarr = Sonarr(_LOGIN_URL, "key")
    sonarr.session.mount("http://", adapter)
    path = _touch(tmp_path, f"{OURS}.mkv")

    outcome = staging.import_file(sonarr, path, "/downloads/reefarr", timeout=1)

    assert outcome.state == "pending"
    assert "lost track of Sonarr's import (HTTPError: HTTP 503)" in outcome.detail
    assert "S3cretPassw0rd" not in outcome.detail and "tvg" not in outcome.detail
    # ...and the login still went, on every request, exactly as requests sent
    # it from the URL
    expected = installed_requests.Request("GET", f"{_LOGIN_URL}/api/v3/command/5").prepare()
    assert len(adapter.seen) == 2
    assert {r.headers["Authorization"] for r in adapter.seen} == {expected.headers["Authorization"]}


def test_a_failing_sonarr_is_a_message_without_its_login(installed_requests):
    """What the fetch loop's traceback quotes, every cycle Sonarr is down."""
    sonarr = Sonarr(_LOGIN_URL, "key")
    sonarr.session.mount("http://", _answering(installed_requests, {
        ("GET", "/api/v3/series"): (500, {})}))

    with pytest.raises(installed_requests.HTTPError) as raised:
        sonarr.series_by_tvdb(1)

    assert "for url: http://sonarr.lan:8989/api/v3/series" in str(raised.value)
    assert "S3cretPassw0rd" not in str(raised.value)
