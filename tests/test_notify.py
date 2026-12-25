"""Being told when a file gets stuck in staging, instead of having to go and look.

The stuck-file note on the tracked-series page was opened once in its first two
days, and the incident behind it — a 685MB file sitting in staging for five days —
was never something anybody went looking for. What's pinned here: it is off
unless both halves are set, it says each thing once, it can't cost a run
anything, and the address (a bearer secret) never reaches a log line.

No test here can reach a network. conftest's requests stub has no `post`, so an
unpatched send is an AttributeError that notify.py swallows; every test gets the
recording fake below instead. The few redact tests handed the installed requests
only ask it how it would spell an address, and never send anything.
"""

from __future__ import annotations

import functools
import importlib
import itertools
import json
import logging
import os
import sys
import threading
import time
import types
from pathlib import Path

import pytest

from helpers import candidate, episode
from test_probecache import make_cfg
from test_staging import OURS, _FakeSource, _Sonarr, _touch
from reefarr import __main__ as cli
from reefarr import notify, progress, runrequest, staging, statefile
from reefarr.config import Config, NotifySpec, SeriesSpec, SourceSpec
from reefarr.probecache import ProbeCache
from reefarr.runner import Runner
from reefarr.statuscache import StatusStore

URL = "http://ha.local:8123/api/webhook/SECRETWEBHOOKID"
SECRET = "SECRETWEBHOOKID"
ON = NotifySpec(enabled=True, url=URL)

ROOT = Path(__file__).resolve().parent.parent

# the release name _fulfil writes for the one episode the fake Sonarr wants
GRABBED = "A Show - S2026E23 - A Real Episode [WEBDL-720p][AAC 2.0][h264]-youtube.mkv"

REFUSED = ("Sonarr didn't import it after 2 scan(s) — Sonarr says: Not an upgrade for "
           "existing episode file(s); it's still in staging")


def _stuck(detail: str = REFUSED) -> staging.Import:
    return staging.Import("stuck", detail)


class _Answer:
    """What the fake post hands back: a status code, and whether it was closed."""

    def __init__(self, status_code):
        self.status_code = status_code
        self.closed = False

    def close(self):
        self.closed = True


class _Post:
    """Stands in for requests.post. Each call takes the next item off `script`: an
    int (or None) is the status code to answer with, an exception is raised.
    An empty script answers 200.

    Never asserts: notify.py swallows everything, AssertionError included, so a
    failed assert in here would read as a failed send rather than a failed test.
    `during`, if set, is called on every POST and what it returns is kept in
    `seen`, for asserting on afterwards. Every answer handed back is kept in
    `answers`.
    """

    def __init__(self):
        self.calls: list[dict] = []
        self.script: list = []
        self.during = None
        self.seen: list = []
        self.answers: list[_Answer] = []

    def __call__(self, url, **kw):
        self.calls.append({"url": url, **kw})
        if self.during is not None:
            self.seen.append(self.during())
        step = self.script.pop(0) if self.script else 200
        if isinstance(step, BaseException):
            raise step
        self.answers.append(_Answer(step))
        return self.answers[-1]

    def bodies(self, event=None) -> list[dict]:
        return [c["json"] for c in self.calls if event is None or c["json"]["event"] == event]


@pytest.fixture(autouse=True)
def post(monkeypatch):
    monkeypatch.delenv("NOTIFY_WEBHOOK_URL", raising=False)
    monkeypatch.setattr(notify, "_warned_no_url", False)
    monkeypatch.setattr(notify, "_stalled", None)
    fake = _Post()
    monkeypatch.setattr(notify.requests, "post", fake, raising=False)
    yield fake
    for name in notify._URLLIB3_LOGGERS:
        logger = logging.getLogger(name)
        for f in [f for f in logger.filters if isinstance(f, notify._RedactFilter)]:
            logger.removeFilter(f)


def _cfg(tmp_path, spec: NotifySpec | None = None, **kw) -> Config:
    # every state path named, under tmp_path. conftest would move the ones
    # make_cfg leaves at their /config default anyway, but .notified.json is
    # derived from status_cache, and _notified() below has to know where it is
    kw.setdefault("series", [])
    cfg = make_cfg(tmp_path, max_per_run=20,
                   status_cache=tmp_path / "status.json",
                   progress_file=tmp_path / "progress.json",
                   catalogue_cache=tmp_path / "catalogue-cache.json",
                   notify=spec or NotifySpec(), **kw)
    cfg.staging_dir.mkdir(parents=True, exist_ok=True)
    return cfg


def _notified(tmp_path) -> Path:
    return tmp_path / ".notified.json"


def _stuck_leftover(cfg) -> Path:
    """A file of ours the sweep will pick up: finished, and an hour old."""
    return _touch(cfg.staging_dir, f"{OURS}.mkv", age_seconds=3600)


# ── through a whole Runner ───────────────────────────────────────────────────


class _WholeSonarr(_Sonarr):
    """test_staging's import-side fake, plus just enough for a whole run: one
    monitored series with one missing episode."""

    def series_by_tvdb(self, tvdb_id):
        return {"id": 1, "tvdbId": 1, "title": "A Show", "monitored": True}

    def wanted(self, series_id, seasons=None, seasons_from=None, ignore_air_date=False, ended=False):
        return [episode(title="A Real Episode", air="2026-08-17")]


SERIES = [SeriesSpec(tvdb_id=1, sources=[SourceSpec(type="youtube", options={"url": "u"})])]

# a distinct mtime per fake download, the way a real one gets one. A coarse
# filesystem clock could otherwise give two quick downloads the same stamp, and
# the mtime is what tells a re-download from the file it replaced.
_STAMPS = itertools.count()


def _runner(tmp_path, monkeypatch, spec: NotifySpec | None = ON, dry_run=False, series=SERIES,
            sonarr_cls=_WholeSonarr, cfg=None, downloads=None, **sonarr_kw) -> Runner:
    import reefarr.runner as runner_mod

    cfg = cfg or _cfg(tmp_path, spec, series=list(series))
    cand = candidate(source="youtube", ident="v1", title="A Real Episode", air="2026-08-17", resolved=True)

    def fake_download(cand, staging_dir, stem, cfg, progress_hook=None):
        if downloads is not None:
            downloads.append(stem)
        path = _touch(staging_dir, f"{stem}.mkv")
        # young enough that the next cycle's sweep leaves it to _fulfil
        then = time.time() - 100 + next(_STAMPS)
        os.utime(path, (then, then))
        return path

    monkeypatch.setattr(runner_mod, "build", lambda *a, **k: _FakeSource([cand]))
    monkeypatch.setattr(runner_mod, "download", fake_download)
    return Runner(cfg, sonarr_cls(cfg.staging_dir, **sonarr_kw), dry_run=dry_run, verify_parse=False)


# ── off unless both halves are set ───────────────────────────────────────────


def _load(raw, tmp_path, monkeypatch):
    import reefarr.config as config_mod

    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: raw)
    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")
    return config_mod.Config.load(path)


def test_a_default_config_has_notify_off(tmp_path, monkeypatch):
    assert _cfg(tmp_path).notify == NotifySpec(enabled=False, url="")
    assert _load({"sonarr": {}}, tmp_path, monkeypatch).notify.enabled is False


def test_off_by_default_sends_nothing_and_writes_nothing(tmp_path, monkeypatch, post):
    runner = _runner(tmp_path, monkeypatch, spec=None, takes_on=())
    _stuck_leftover(runner.cfg)

    results = runner.run()

    assert [r.status for r in results] == ["unimported"]
    assert len(StatusStore(runner.cfg.status_cache).staging()) == 1
    assert post.calls == []
    assert not _notified(tmp_path).exists()


def test_a_url_without_enabled_sends_nothing(tmp_path, monkeypatch, post, caplog):
    runner = _runner(tmp_path, monkeypatch, spec=NotifySpec(enabled=False, url=URL), takes_on=())
    _stuck_leftover(runner.cfg)

    with caplog.at_level(logging.WARNING, logger="reefarr.notify"):
        runner.run()

    assert post.calls == []
    assert not [r for r in caplog.records if r.name == "reefarr.notify"]


def test_enabled_without_a_url_sends_nothing_and_warns_once(tmp_path, post, caplog):
    cfg = _cfg(tmp_path, NotifySpec(enabled=True, url=""))
    _stuck_leftover(cfg)

    with caplog.at_level(logging.WARNING, logger="reefarr.notify"):
        for _ in range(2):   # two cycles
            notifier = notify.Notifier(cfg)
            notifier.saw(f"{OURS}.mkv", _stuck(), found_by="import")
            notifier.flush()

    warned = [r.getMessage() for r in caplog.records if r.name == "reefarr.notify"]
    assert len(warned) == 1
    assert "NOTIFY_WEBHOOK_URL" in warned[0] and ".env" in warned[0]
    assert "docker compose up -d" in warned[0]
    assert post.calls == []


@pytest.mark.parametrize("raw, on", [
    ({"notify": {"enabled": "false"}}, False),   # a quoted "false" is a truthy string
    ({"notify": {"enabled": "true"}}, False),    # and so is this: only a real yaml true
    ({"notify": {"enabled": 1}}, False),
    ({"notify": True}, False),                   # a scalar, not a block
    ({"notify": None}, False),
    ({"notify": {}}, False),
    ({"notify": {"enabled": True}}, True),
])
def test_only_a_real_true_turns_it_on(tmp_path, monkeypatch, raw, on):
    assert _load(raw, tmp_path, monkeypatch).notify.enabled is on


def test_the_url_comes_from_the_environment_never_the_yaml(tmp_path, monkeypatch):
    raw = {"notify": {"enabled": True, "url": "http://from.the.yaml/api/webhook/NOPE"}}
    assert _load(raw, tmp_path, monkeypatch).notify.url == ""

    monkeypatch.setenv("NOTIFY_WEBHOOK_URL", f"  {URL}\n")
    assert _load(raw, tmp_path, monkeypatch).notify.url == URL

    monkeypatch.setenv("NOTIFY_WEBHOOK_URL", "   ")
    assert _load(raw, tmp_path, monkeypatch).notify.url == ""


def test_the_url_is_not_in_the_configs_repr(tmp_path):
    cfg = _cfg(tmp_path, ON)
    assert SECRET not in repr(cfg)
    assert SECRET not in repr(cfg.notify)


def test_toggling_enabled_takes_effect_on_the_next_runner(tmp_path, monkeypatch, post):
    runner = _runner(tmp_path, monkeypatch, spec=None, series=[], takes_on=())
    _stuck_leftover(runner.cfg)
    runner.run()
    assert post.calls == []

    # what _reload hands the next cycle after somebody edits config.yml
    runner.cfg.notify = ON
    _runner(tmp_path, monkeypatch, cfg=runner.cfg, takes_on=()).run()
    assert len(post.calls) == 1


def test_a_runner_built_from_a_cfg_with_no_notify_at_all_still_runs(tmp_path, post):
    # test_cli builds a Runner from a SimpleNamespace like this one: no notify,
    # no staging_dir. Building the notifier must not be what breaks it.
    cfg = types.SimpleNamespace(
        series=[], max_per_run=5, dry_run=False,
        probe_cache=tmp_path / "p.json", catalogue_cache=tmp_path / "c.json",
        status_cache=tmp_path / "s.json", progress_file=tmp_path / "g.json",
        providers={},
    )
    runner = Runner(cfg, sonarr=None, dry_run=False, verify_parse=False)
    assert runner.notifier.active is False
    runner.notifier.saw("x.mkv", _stuck("stuck"), found_by="sweep")
    runner.notifier.flush()
    assert post.calls == []


# ── what counts as stuck, and when ───────────────────────────────────────────


def test_a_dry_run_sends_nothing(tmp_path, monkeypatch, post):
    runner = _runner(tmp_path, monkeypatch, dry_run=True, takes_on=())
    _stuck_leftover(runner.cfg)
    # a file already notified about that has since left: even "cleared" waits
    before = json.dumps({"gone.mkv": {"series": "A Show", "mtime_ns": 1}})
    _notified(tmp_path).write_text(before, encoding="utf-8")

    results = runner.run()

    assert [r.status for r in results] == ["dry-run"]
    assert post.calls == []
    assert _notified(tmp_path).read_text(encoding="utf-8") == before


def test_an_unimported_grab_notifies_on_a_single_series_run(tmp_path, monkeypatch, post):
    runner = _runner(tmp_path, monkeypatch, takes_on=())
    _stuck_leftover(runner.cfg)   # a single-series run doesn't sweep, so this waits

    results = runner.run(only_tvdb=1)

    assert [r.status for r in results] == ["unimported"]
    assert [b["file"] for b in post.bodies()] == [GRABBED]
    body = post.bodies()[0]
    assert (body["found_by"], body["series"], body["episode"], body["tvdb_id"]) == \
        ("import", "A Show", "S2026E23", 1)


class _WantsS01E03(_WholeSonarr):
    def wanted(self, series_id, seasons=None, seasons_from=None, ignore_air_date=False, ended=False):
        return [episode(season=1, number=3, title="A Real Episode", air="2026-08-17")]


def test_the_episode_is_zero_padded_the_way_sonarr_writes_it(tmp_path, monkeypatch, post):
    """S01E03, not S1E3: a receiver's automation matches on the string, and
    S2026E23 above can't tell the two apart."""
    runner = _runner(tmp_path, monkeypatch, takes_on=(), sonarr_cls=_WantsS01E03)

    assert [r.status for r in runner.run(only_tvdb=1)] == ["unimported"]

    assert [b["episode"] for b in post.bodies("stuck")] == ["S01E03"]


def test_a_file_the_sweep_leaves_stuck_is_notified(tmp_path, monkeypatch, post):
    runner = _runner(tmp_path, monkeypatch, series=[], takes_on=())
    leftover = _stuck_leftover(runner.cfg)

    runner.run()

    assert [(b["file"], b["found_by"], b["series"]) for b in post.bodies()] == \
        [(leftover.name, "sweep", None)]


def test_a_slow_import_is_not_stuck(tmp_path, monkeypatch, post):
    runner = _runner(tmp_path, monkeypatch, takes_on=(), running=True)

    results = runner.run()

    assert [r.status for r in results] == ["grabbed"]
    assert "not confirmed yet" in results[0].detail
    assert post.calls == []


class _SlowAfter(_WholeSonarr):
    """Finishes its first `finished` scans without taking the file. Every scan
    after that is an import still running when the wait gives up, the way a big
    file still on its way to the NAS is."""

    def __init__(self, staging_dir, finished=1, **kw):
        super().__init__(staging_dir, takes_on=(), **kw)
        self.finished = finished

    def wait_for_command(self, command_id, timeout, sleep=time.sleep, **kw):
        if command_id is not None and command_id > self.finished:
            return None
        return super().wait_for_command(command_id, timeout, sleep=sleep, **kw)


@pytest.mark.parametrize("told", [False, True], ids=["new", "already-told"])
@pytest.mark.parametrize("reused", [True, False], ids=["reused", "downloaded-over"])
def test_the_sweep_finding_it_stuck_is_overruled_by_a_later_slow_import(tmp_path, monkeypatch, post,
                                                                         reused, told):
    # the sweep's one scan finishes without taking the leftover, so it's stuck.
    # Then _fulfil hands the same name over again (the leftover itself, through
    # the ledger, or a fresh download over it when the ledger doesn't match) and
    # that import is still running when the wait gives up. That's a slow import,
    # whatever the sweep made of the file that was there before it.
    runner = _runner(tmp_path, monkeypatch, sonarr_cls=_SlowAfter, finished=1)
    leftover = _touch(runner.cfg.staging_dir, GRABBED, age_seconds=3600)
    if reused:
        runner.ledger.record(GRABBED, "youtube:v1")
    before = json.dumps({GRABBED: {"at": "2026-09-21T01:00:00+00:00",
                                   "mtime_ns": leftover.stat().st_mtime_ns,
                                   "series": "A Show", "episode": "S2026E23", "tvdb_id": 1}})
    if told:
        _notified(tmp_path).write_text(before, encoding="utf-8")

    results = runner.run()

    assert [r.status for r in results] == ["grabbed"]
    assert "not confirmed yet" in results[0].detail
    assert post.calls == []
    # the tracked-series page still lists it: those rows are the sweep's, as ever
    assert [r["file"] for r in StatusStore(runner.cfg.status_cache).staging()] == [GRABBED]
    if told:
        # still the record of the copy that was announced, not rewritten as the new one
        assert _notified(tmp_path).read_text(encoding="utf-8") == before


def test_a_stuck_file_imported_later_in_the_run_leaves_the_page_as_well_as_the_webhook(
        tmp_path, monkeypatch, post):
    """The other ending of the run above: the sweep's two scans leave the
    leftover where it is, then _fulfil hands the same file back and Sonarr takes
    it, so it is gone by the end of the cycle.

    The sweep's rows are written at the end of the run (Runner._save_status) and
    only the ones whose file is still in staging — or the tracked-series page
    names a file that isn't there and sends the reader to Sonarr's manual import
    to look for it, until the next full cycle's sweep rewrites the list. The
    webhook's side of exactly this is pinned by the test above; nothing held the
    page to the same answer, and the two would disagree the moment that filter
    was lost in a refactor.
    """
    runner = _runner(tmp_path, monkeypatch, takes_on=(3,))
    leftover = _touch(runner.cfg.staging_dir, GRABBED, age_seconds=3600)
    runner.ledger.record(GRABBED, "youtube:v1")   # so _fulfil reuses it rather than re-downloading

    results = runner.run()

    # the sweep did call it stuck — otherwise there'd be no row to leave off
    assert [row["file"] for row in runner.stuck_in_staging] == [GRABBED]
    assert [r.status for r in results] == ["grabbed"]
    assert not leftover.exists()
    assert StatusStore(runner.cfg.status_cache).staging() == []
    assert post.calls == []


def test_a_later_look_in_the_same_run_overrules_an_earlier_stuck(tmp_path, monkeypatch, post):
    # Run now pressed for a series mid-run runs it again in the same Runner. The
    # first pass ends stuck after two finished scans; the second reuses the file
    # and finds Sonarr's import of it still running. The latest look is the one
    # that counts.
    runner = _runner(tmp_path, monkeypatch, sonarr_cls=_SlowAfter, finished=2)
    asked = [[1]]

    results = runner.run(only_tvdb=1, pending=lambda: asked.pop() if asked else [])

    assert [r.status for r in results] == ["unimported", "grabbed"]
    assert "not confirmed yet" in results[1].detail
    assert post.calls == []


def test_a_run_that_falls_over_still_sends_what_it_found(tmp_path, monkeypatch, post):
    class _Down(_WholeSonarr):
        def series_by_tvdb(self, tvdb_id):
            raise ConnectionError("sonarr went away")

    runner = _runner(tmp_path, monkeypatch, sonarr_cls=_Down, takes_on=())
    leftover = _stuck_leftover(runner.cfg)

    with pytest.raises(ConnectionError):
        runner.run()

    assert [b["file"] for b in post.bodies()] == [leftover.name]
    # ...and it saved what it found, as well as sending it. A stuck message
    # about a file the tracked-series page doesn't list, and a strip still on
    # the last grab, are what a run that saved only when it finished leaves
    assert [r["file"] for r in StatusStore(runner.cfg.status_cache).staging()] == [leftover.name]
    assert progress.read(runner.cfg.progress_file)["state"] == "idle"


class _GoesAway(_WholeSonarr):
    """Drops at the import, so the run has already listed, probed and downloaded
    by the time it raises — every one of run()'s end-of-run saves has something
    in it to lose."""

    def scan(self, path, import_mode="Move"):
        raise ConnectionError("sonarr went away")


def test_a_run_that_falls_over_after_probing_keeps_the_probe(tmp_path, monkeypatch, post):
    """A probe is the request that costs something, and a run that throws its
    probes away when Sonarr drops is how the storm of them restarts."""
    import reefarr.runner as runner_mod
    from reefarr.probecache import cache_key

    runner = _runner(tmp_path, monkeypatch, sonarr_cls=_GoesAway, takes_on=())
    unprobed = candidate(source="youtube", ident="v1", title="A Real Episode", air="2026-08-17",
                         resolved=False)
    monkeypatch.setattr(runner_mod, "build", lambda *a, **k: _FakeSource([unprobed]))
    probed = []
    monkeypatch.setattr(runner_mod, "probe_or_reason", lambda url, opts=None: (probed.append(url) or {
        "duration": 1800, "height": 720, "vcodec": "h264", "acodec": "aac",
        "upload_date": "20260817"}, None))

    with pytest.raises(ConnectionError):
        runner.run()

    assert len(probed) == 1
    kept = ProbeCache(runner.cfg.probe_cache).lookup(cache_key("youtube", "v1", {}),
                                                    runner.cfg.probe_retry_days)
    assert kept is not None and not kept.get("failed")


def test_a_run_that_falls_over_keeps_the_listing_and_where_the_file_came_from(
        tmp_path, monkeypatch, post):
    """The finally's other two saves. Neither can cause a wrong import, which is
    why each shrugs its own failure off — but both are work already paid for. A
    listing is a whole walk of the channel, and without the ledger the file in
    staging isn't this candidate's as far as the next run can tell, so it
    downloads over it instead of handing it to Sonarr."""
    cfg = _cfg(tmp_path, ON, series=[SeriesSpec(tvdb_id=1, sources=[
        SourceSpec(type="youtube", options={"url": "u", "catalogue_ttl_hours": 6})])])
    runner = _runner(tmp_path, monkeypatch, cfg=cfg, sonarr_cls=_GoesAway, takes_on=())

    with pytest.raises(ConnectionError):
        runner.run()

    listed = json.loads(Path(cfg.catalogue_cache).read_text(encoding="utf-8"))
    assert [c["id"] for c in listed["1:youtube"]["candidates"]] == ["v1"]
    ledger = Path(cfg.status_cache).with_name(".staging-ledger.json")
    assert json.loads(ledger.read_text(encoding="utf-8")) == {GRABBED: "youtube:v1"}


def test_one_file_found_twice_in_a_run_is_one_message(tmp_path, post):
    # the sweep finds it stuck, then _fulfil does too: one message, and it's
    # _fulfil's, which knows whose episode the file is
    cfg = _cfg(tmp_path, ON)
    _touch(cfg.staging_dir, GRABBED)
    notifier = notify.Notifier(cfg)

    notifier.saw(GRABBED, _stuck("Sonarr didn't import it after 1 scan(s)"), found_by="sweep")
    notifier.saw(GRABBED, _stuck(), found_by="import", series="A Show", episode="S2026E23", tvdb_id=1)
    notifier.flush()

    assert [(b["file"], b["found_by"], b["series"]) for b in post.bodies()] == \
        [(GRABBED, "import", "A Show")]


def test_a_file_gone_by_the_end_of_the_run_is_not_notified(tmp_path, post):
    cfg = _cfg(tmp_path, ON)
    path = _stuck_leftover(cfg)
    notifier = notify.Notifier(cfg)
    notifier.saw(path.name, _stuck(), found_by="sweep")
    path.unlink()   # Sonarr's import finished after all

    notifier.flush()

    assert post.calls == []


def test_a_different_file_under_the_name_by_the_end_of_the_run_is_not_notified(tmp_path, post):
    # what was found stuck is the file that's announced, or nothing is: the
    # mtime is taken when it's found, not at flush()
    cfg = _cfg(tmp_path, ON)
    path = _stuck_leftover(cfg)
    notifier = notify.Notifier(cfg)
    notifier.saw(path.name, _stuck(), found_by="sweep")
    then = time.time() - 60
    os.utime(path, (then, then))   # a fresh download over it, that nothing said anything about

    notifier.flush()

    assert post.calls == []
    assert json.loads(_notified(tmp_path).read_text(encoding="utf-8")) == {}


def test_each_new_stuck_file_is_its_own_message(tmp_path, post):
    cfg = _cfg(tmp_path, ON)
    names = [f"{OURS}.mkv", GRABBED]
    for name in names:
        _touch(cfg.staging_dir, name)

    _cycle(cfg, *names)

    assert sorted(b["file"] for b in post.bodies()) == sorted(names)


# ── once, and only once ──────────────────────────────────────────────────────


def _cycle(cfg, *names, detail=REFUSED):
    """One run's worth of notifier: these names found stuck by the sweep."""
    notifier = notify.Notifier(cfg)
    for name in names:
        notifier.saw(name, _stuck(detail), found_by="sweep")
    notifier.flush()


def test_a_stuck_file_is_notified_once_across_cycles(tmp_path, post):
    cfg = _cfg(tmp_path, ON)
    _stuck_leftover(cfg)
    for _ in range(3):
        _cycle(cfg, f"{OURS}.mkv")
    assert len(post.calls) == 1
    assert f"{OURS}.mkv" in json.loads(_notified(tmp_path).read_text(encoding="utf-8"))


def test_a_file_reused_through_the_ledger_is_one_message_over_two_cycles(tmp_path, monkeypatch, post):
    # the second cycle imports the same staged file again rather than
    # downloading it, and Sonarr refuses it again: same file, same mtime
    downloads: list = []
    runner = _runner(tmp_path, monkeypatch, takes_on=(), downloads=downloads)
    assert [r.status for r in runner.run()] == ["unimported"]
    second = _runner(tmp_path, monkeypatch, cfg=runner.cfg, takes_on=(), downloads=downloads)
    results = second.run()

    assert [r.status for r in results] == ["unimported"]
    assert len(downloads) == 1, "the second cycle should reuse the staged file, not fetch it"
    assert len(post.calls) == 1, "same file, same mtime: already said"


def test_a_file_removed_by_hand_and_downloaded_again_is_news(tmp_path, monkeypatch, post):
    # the origin incident again: somebody takes the stuck message's advice and
    # deletes the file, the episode is still wanted, the next cycle downloads it
    # under the very same name, and Sonarr refuses that one too. The name was
    # never absent at a save, so only the mtime says it's a different file.
    runner = _runner(tmp_path, monkeypatch, takes_on=())
    runner.run()
    (runner.cfg.staging_dir / GRABBED).unlink()

    _runner(tmp_path, monkeypatch, cfg=runner.cfg, takes_on=()).run()

    assert [(b["event"], b["file"]) for b in post.bodies()] == [("stuck", GRABBED), ("stuck", GRABBED)]


def test_the_same_name_with_a_new_mtime_is_a_new_stuck_file(tmp_path, post):
    cfg = _cfg(tmp_path, ON)
    path = _stuck_leftover(cfg)
    _cycle(cfg, path.name)
    then = time.time() - 60
    os.utime(path, (then, then))   # what a re-download under the same name looks like

    _cycle(cfg, path.name)
    _cycle(cfg, path.name)

    assert [b["event"] for b in post.bodies()] == ["stuck", "stuck"]


def test_a_file_with_no_mtime_is_never_already_told(tmp_path):
    """told()'s own guard, which its one caller short-circuits past.

    _flush asks `mtime is None or mtime != found or told.told(name, mtime)`, so
    told() is never entered with None and no test through the runner can tell
    the clause from its absence. Pinned rather than dropped, because it is the
    store's rule about a file that has gone and an entry with no mtime_ns is a
    real shape on disk — an old-format or hand-edited .notified.json. Without
    the clause {}.get() is None too, so a second caller would be told a
    vanished file had already been announced and would suppress its "stuck".
    """
    _notified(tmp_path).write_text(json.dumps({
        "legacy.mkv": {"at": "2026-09-21T01:00:00+00:00", "series": "A Show"},
        "fresh.mkv": {"mtime_ns": 7},
    }), encoding="utf-8")
    store = notify.Notified(_notified(tmp_path))

    assert store.told("legacy.mkv", None) is False
    assert store.told("never-seen.mkv", None) is False
    # and the question it is actually there to answer still works
    assert store.told("fresh.mkv", 7) is True
    assert store.told("fresh.mkv", 8) is False


def test_cleared_is_sent_once_when_a_notified_file_leaves(tmp_path, post):
    cfg = _cfg(tmp_path, ON)
    _touch(cfg.staging_dir, GRABBED)
    first = notify.Notifier(cfg)
    first.saw(GRABBED, _stuck(), found_by="import", series="A Show", episode="S2026E23", tvdb_id=1)
    first.flush()
    (cfg.staging_dir / GRABBED).unlink()   # Sonarr finally took it

    _cycle(cfg)
    _cycle(cfg)

    assert [b["event"] for b in post.bodies()] == ["stuck", "cleared"]
    cleared = post.bodies("cleared")[0]
    assert (cleared["file"], cleared["series"], cleared["episode"], cleared["tvdb_id"]) == \
        (GRABBED, "A Show", "S2026E23", 1)
    assert json.loads(_notified(tmp_path).read_text(encoding="utf-8")) == {}


@pytest.mark.parametrize("off", [
    NotifySpec(enabled=False, url=URL),   # switched off in config.yml
    NotifySpec(enabled=True, url=""),     # or the address dropped out of .env
])
def test_a_file_that_leaves_while_notify_is_off_gets_no_late_cleared(tmp_path, post, caplog, off):
    # .notified.json forgets what has left staging while it's off too, the way
    # the staging ledger does whatever happens. Otherwise turning it back on
    # sends a "cleared" for everything that left in the meantime, weeks late.
    cfg = _cfg(tmp_path, ON)
    path = _stuck_leftover(cfg)
    _cycle(cfg, path.name)
    path.unlink()

    cfg.notify = off
    with caplog.at_level(logging.DEBUG, logger="reefarr.notify"):
        for _ in range(3):
            _cycle(cfg)
    assert json.loads(_notified(tmp_path).read_text(encoding="utf-8")) == {}
    warned = [r for r in caplog.records if r.levelno >= logging.WARNING]
    # silent while off, bar the one enabled-without-an-address warning
    assert len(warned) == (1 if off.enabled else 0)

    cfg.notify = ON
    _cycle(cfg)
    assert [b["event"] for b in post.bodies()] == ["stuck"]


def test_pruning_while_off_stays_quiet_when_the_save_fails(tmp_path, monkeypatch, post, caplog):
    cfg = _cfg(tmp_path, NotifySpec(enabled=False, url=URL))
    _notified(tmp_path).write_text(json.dumps({"gone.mkv": {"mtime_ns": 1}}), encoding="utf-8")

    def refuse(*a):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(notify.os, "replace", refuse)
    with caplog.at_level(logging.WARNING):
        _cycle(cfg)

    assert post.calls == []
    assert not caplog.records


def test_a_file_still_stuck_while_notify_was_off_is_not_told_again(tmp_path, post):
    # the other half: what's still in staging stays on record while it's off,
    # even while the one that left beside it is being forgotten
    cfg = _cfg(tmp_path, ON)
    path = _stuck_leftover(cfg)
    other = _touch(cfg.staging_dir, GRABBED)
    _cycle(cfg, path.name, other.name)
    other.unlink()

    cfg.notify = NotifySpec(enabled=False, url=URL)
    _cycle(cfg, path.name)
    assert list(json.loads(_notified(tmp_path).read_text(encoding="utf-8"))) == [path.name]
    cfg.notify = ON
    _cycle(cfg, path.name)

    # the first cycle's two, and nothing since: no repeat, no late "cleared"
    assert [(b["event"], b["file"]) for b in post.bodies()] == [("stuck", path.name), ("stuck", GRABBED)]


def test_a_missing_staging_dir_sends_no_cleared(tmp_path, post, caplog):
    # missing, not empty: an empty one is what Sonarr taking the last stuck file
    # leaves (see test_cleared_is_sent_once_when_a_notified_file_leaves), and
    # also what a bind mount over a disk that didn't mount looks like. The
    # README says so; nothing here can tell them apart.
    cfg = _cfg(tmp_path, ON)
    entries = {"a.mkv": {"series": "A Show", "mtime_ns": 1}, "b.mkv": {"mtime_ns": 2}}
    _notified(tmp_path).write_text(json.dumps(entries), encoding="utf-8")
    cfg.staging_dir.rmdir()

    with caplog.at_level(logging.WARNING, logger="reefarr.notify"):
        _cycle(cfg)

    assert post.calls == []
    assert json.loads(_notified(tmp_path).read_text(encoding="utf-8")) == entries
    # handled, not survived: the catch-all in flush() would also send nothing
    assert not caplog.records


def test_a_staging_dir_that_cant_be_listed_sends_no_cleared(tmp_path, monkeypatch, post):
    # there, but unreadable (a permissions slip on the mount): that says nothing
    # about whether anything left, so nothing is "cleared" and nothing forgotten
    cfg = _cfg(tmp_path, ON)
    entries = {"a.mkv": {"series": "A Show", "mtime_ns": 1}}
    _notified(tmp_path).write_text(json.dumps(entries), encoding="utf-8")

    def refuse(self):
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr(type(cfg.staging_dir), "iterdir", refuse)
    _cycle(cfg)

    assert post.calls == []
    assert json.loads(_notified(tmp_path).read_text(encoding="utf-8")) == entries


def test_a_failed_send_is_not_marked_and_goes_again_next_cycle(tmp_path, post):
    cfg = _cfg(tmp_path, ON)
    _stuck_leftover(cfg)
    post.script = [ConnectionError("receiver is down")]

    _cycle(cfg, f"{OURS}.mkv")
    assert len(post.calls) == 1
    _cycle(cfg, f"{OURS}.mkv")
    assert len(post.calls) == 2
    _cycle(cfg, f"{OURS}.mkv")
    assert len(post.calls) == 2


@pytest.mark.parametrize("status, counts", [
    (200, True), (204, True), (299, True),
    (199, False), (300, False), (301, False), (302, False), (404, False), (500, False), (None, False),
])
def test_only_a_2xx_counts_as_sent(tmp_path, post, status, counts):
    cfg = _cfg(tmp_path, ON)
    _stuck_leftover(cfg)
    post.script = [status]

    _cycle(cfg, f"{OURS}.mkv")
    _cycle(cfg, f"{OURS}.mkv")

    assert len(post.calls) == (1 if counts else 2)


def test_a_dead_endpoint_costs_one_attempt_per_run(tmp_path, post):
    cfg = _cfg(tmp_path, ON)
    names = [f"{OURS}.mkv", GRABBED, "Tom Scott - S2026E26 [WEBDL-2160p][Opus][AV1]-youtube.mkv"]
    for name in names:
        _touch(cfg.staging_dir, name)
    # and one that has left staging, due a "cleared"
    _notified(tmp_path).write_text(json.dumps({"gone.mkv": {"mtime_ns": 1}}), encoding="utf-8")
    post.script = [TimeoutError("timed out")]

    _cycle(cfg, *names)

    assert len(post.calls) == 1
    # none of the three is marked, so they all go next time. The "cleared" is
    # pruned unsent, the way the staging ledger prunes: it's news, not a problem
    assert json.loads(_notified(tmp_path).read_text(encoding="utf-8")) == {}
    _cycle(cfg, *names)
    assert len(post.bodies("stuck")) == 1 + 3


def test_a_dead_endpoint_costs_one_attempt_for_many_cleared(tmp_path, post):
    # the "cleared" loop is where many sends come together: a batch import, or a
    # staging share that comes up empty. A dead endpoint still costs one timeout.
    cfg = _cfg(tmp_path, ON)
    gone = {f"gone-{i}.mkv": {"mtime_ns": i} for i in range(3)}
    _notified(tmp_path).write_text(json.dumps(gone), encoding="utf-8")
    post.script = [TimeoutError("timed out")] * 3

    _cycle(cfg)

    assert len(post.calls) == 1
    assert json.loads(_notified(tmp_path).read_text(encoding="utf-8")) == {}


def test_the_two_wall_clocks_are_the_figures_the_readme_works_its_worst_case_out_from():
    """How long a flush can hold the single-threaded fetch loop, in seconds.

    The mechanism each one drives is covered by the two tests below, but both
    of them supply their own number, so the figures themselves were free to
    move: FLUSH_SECONDS at 600 passed the whole suite while README went on
    saying twenty, and a receiver answering each POST just inside its own limit
    would hold the loop for ten minutes a cycle with nothing failing to say so.
    Same shape as the socket timeout's in test_validate_probe.
    """
    assert (notify.SEND_SECONDS, notify.FLUSH_SECONDS) == (10, 20), \
        "the figures README works the worst case out from"
    assert notify.SEND_SECONDS == 2 * notify.TIMEOUT_SECONDS, \
        "a connect and a read at the request timeout each, and no more"


def test_a_receiver_that_never_finishes_answering_costs_one_deadline(tmp_path, monkeypatch, post,
                                                                     caplog):
    # requests' timeout is per connect and per read, so a receiver that answers
    # a byte at a time never trips it. Each POST gets a wall clock of its own,
    # and running out is a failure like any other: the stuck files left wait for next run.
    monkeypatch.setattr(notify, "SEND_SECONDS", 0.2)
    release = threading.Event()
    post.during = lambda: release.wait(3)
    cfg = _cfg(tmp_path, ON)
    names = [f"{OURS}.mkv", GRABBED]
    for name in names:
        _touch(cfg.staging_dir, name)
    try:
        with caplog.at_level(logging.WARNING, logger="reefarr.notify"):
            start = time.monotonic()
            _cycle(cfg, *names)
            took = time.monotonic() - start
        assert took < 2
        assert len(post.calls) == 1
        assert json.loads(_notified(tmp_path).read_text(encoding="utf-8")) == {}, "nothing marked"
        assert "didn't answer within" in caplog.text
        assert SECRET not in caplog.text

        # and while that one is still hanging, the next run doesn't start another
        _cycle(cfg, *names)
        assert len(post.calls) == 1
    finally:
        release.set()
    notify._stalled.join(5)

    # answered at last: the next run sends both
    _cycle(cfg, *names)
    assert len(post.calls) == 1 + 2


def test_a_slow_receiver_costs_a_run_no_more_than_the_flush_budget(tmp_path, monkeypatch, post):
    # alive but slow, every POST answered just inside its own limit. Once the
    # run's sends have taken FLUSH_SECONDS they stop, and the rest go next run.
    now = [0.0]
    monkeypatch.setattr(notify, "_clock", lambda: now[0])
    monkeypatch.setattr(notify, "FLUSH_SECONDS", 20)

    def slow():
        now[0] += 8

    post.during = slow
    cfg = _cfg(tmp_path, ON)
    names = [f"file-{i}.mkv" for i in range(5)]
    for name in names:
        _touch(cfg.staging_dir, name)

    _cycle(cfg, *names)
    assert len(post.calls) == 3, "at 0s, 8s and 16s, and not at 24s"
    _cycle(cfg, *names)
    assert sorted(b["file"] for b in post.bodies()) == names, "each of them once"


@pytest.mark.parametrize("stuck, gone, each, sent_first, sent_next", [
    # it runs out among the "cleared", and gone-2 is never tried
    ((), 3, 15, [("cleared", "gone-0.mkv"), ("cleared", "gone-1.mkv")], []),
    # it runs out among the stuck files, so the "cleared" loop never starts
    (("file-0.mkv", "file-1.mkv"), 1, 25, [("stuck", "file-0.mkv")], [("stuck", "file-1.mkv")]),
], ids=["among-cleared", "among-stuck"])
def test_a_flush_budget_that_runs_out_promises_next_run_only_to_stuck_files(
        tmp_path, monkeypatch, post, caplog, stuck, gone, each, sent_first, sent_next):
    # running out of budget is a failure like the others: a stuck file not yet
    # sent goes next run, and a "cleared" not yet sent is pruned with the rest,
    # untried, so it gets one go at most. The warning used to say "the rest wait
    # for next run", which only the stuck files do.
    now = [0.0]
    monkeypatch.setattr(notify, "_clock", lambda: now[0])
    monkeypatch.setattr(notify, "FLUSH_SECONDS", 20)
    post.during = lambda: now.__setitem__(0, now[0] + each)
    cfg = _cfg(tmp_path, ON)
    for name in stuck:
        _touch(cfg.staging_dir, name)
    _notified(tmp_path).write_text(
        json.dumps({f"gone-{i}.mkv": {"mtime_ns": i} for i in range(gone)}), encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="reefarr.notify"):
        _cycle(cfg, *stuck)
    assert [(b["event"], b["file"]) for b in post.bodies()] == sent_first
    assert "have taken 20s between them" in caplog.text
    assert "a stuck file that wasn't sent is tried again next run" in caplog.text
    assert "the rest wait" not in caplog.text

    _cycle(cfg, *stuck)
    assert [(b["event"], b["file"]) for b in post.bodies()] == sent_first + sent_next


def test_the_answer_is_never_read_only_its_status(tmp_path, post):
    # stream=True, then close(): the status code is all that's used, and a body
    # that never ends (a camera's URL pasted by mistake) would otherwise be read
    # into memory, all of it, before requests.post returned
    cfg = _cfg(tmp_path, ON)
    _stuck_leftover(cfg)
    _cycle(cfg, f"{OURS}.mkv")
    assert post.calls[0]["stream"] is True
    assert [a.closed for a in post.answers] == [True]


def test_a_failed_cleared_is_not_retried(tmp_path, post):
    # the trade-off, pinned: .notified.json prunes like the staging ledger, so a
    # "cleared" gets one go. A stuck message is the one that must not be lost.
    cfg = _cfg(tmp_path, ON)
    _notified(tmp_path).write_text(json.dumps({"gone.mkv": {"mtime_ns": 1}}), encoding="utf-8")
    post.script = [500]

    _cycle(cfg)
    _cycle(cfg)

    assert [b["event"] for b in post.bodies()] == ["cleared"]


def _refuse_replace(*a):
    raise PermissionError(13, "Permission denied")


def test_a_cleared_waits_for_a_save_that_forgets_the_file(tmp_path, monkeypatch, post):
    """.notified.json that reads but won't save. Here that's only its own swap
    refused; /config full or read-only fails the run's other saves as well,
    and that's the next test. The save is what forgets a file that has left,
    so sending its "cleared" before the save meant sending the same one every
    hour for as long as the save kept failing. Now it waits for a save that
    works, and goes once."""
    cfg = _cfg(tmp_path, ON)
    _notified(tmp_path).write_text(json.dumps({"gone.mkv": {"mtime_ns": 1}}), encoding="utf-8")

    with monkeypatch.context() as m:
        m.setattr(notify.os, "replace", _refuse_replace)
        for _ in range(3):
            _cycle(cfg)
    assert post.calls == []

    _cycle(cfg)
    _cycle(cfg)
    assert [(b["event"], b["file"]) for b in post.bodies()] == [("cleared", "gone.mkv")]


def _no_space(write_text):
    """Path.write_text for a /config that's full. The run's savers write through
    statefile.replace (_no_space_to_replace, below); this covers anything that
    still writes a .tmp of its own. A read-only mount fails the same writes with EROFS. A file being
    read-only doesn't, for root: os.replace over one succeeds while its
    directory can be written, and the image has no USER."""

    def full(self, *args, **kwargs):
        if self.name.endswith(".tmp"):
            raise OSError(28, "No space left on device", str(self))
        return write_text(self, *args, **kwargs)

    return full


def _no_space_to_replace(path, data):
    """statefile.replace for the same full /config. The files two processes write (the
    run requests among them) go through it and not through Path.write_text."""
    raise OSError(28, "No space left on device", str(path))


def test_a_config_dir_that_cant_be_written_still_sends_stuck(tmp_path, monkeypatch, post, caplog):
    """The probe cache is the first of the run's saves, and it doesn't catch
    OSError. Raised there, it ended the finally before anything after it, the
    flush included, so with /config full or read-only no stuck message ever
    went: exactly while staging fills and nobody is looking. The only trace
    was the loop's "run failed" traceback, which blames Sonarr."""
    runner = _runner(tmp_path, monkeypatch, takes_on=())
    leftover = _stuck_leftover(runner.cfg)
    _notified(tmp_path).write_text(json.dumps({"gone.mkv": {"mtime_ns": 1}}), encoding="utf-8")
    monkeypatch.setattr(Path, "write_text", _no_space(Path.write_text))
    monkeypatch.setattr(statefile, "replace", _no_space_to_replace)

    with caplog.at_level(logging.ERROR, logger="reefarr.runner"):
        with pytest.raises(OSError, match="No space left"):
            runner.run()   # it still fails, the way it did, so the loop backs off

    assert [(b["event"], b["file"]) for b in post.bodies()] == \
        [("stuck", leftover.name), ("stuck", GRABBED)]
    # and "cleared" waits for a save that forgets the file (the test above)
    for what in ("the probe cache", "the catalogue cache", "the status cache"):
        assert f"couldn't save {what}" in caplog.text


def test_with_config_unwritable_a_stuck_message_goes_again_each_run(tmp_path, monkeypatch, post):
    """The trade-off, pinned. A stuck file is marked sent only after a 2xx, and
    with nowhere to keep the mark, the next run sends it again. That's one a run
    while /config can't be written, against none at all, and the loop backs off
    on the failed run meanwhile. Runners built with no memory of their own, as
    these are and as a one-shot run's is; the fetch loop has one, and says it
    once a restart instead (test_notify_unsaved.py)."""
    cfg = _runner(tmp_path, monkeypatch, takes_on=()).cfg
    leftover = _stuck_leftover(cfg)
    monkeypatch.setattr(Path, "write_text", _no_space(Path.write_text))
    monkeypatch.setattr(statefile, "replace", _no_space_to_replace)

    for _ in range(2):
        with pytest.raises(OSError):
            _runner(tmp_path, monkeypatch, cfg=cfg, takes_on=()).run()

    assert [b["file"] for b in post.bodies()].count(leftover.name) == 2


def test_with_config_unwritable_a_run_now_request_doesnt_keep_the_run_going(
        tmp_path, monkeypatch, post):
    """Run now pressed mid-cycle, and then /config fills. The request couldn't
    be cleared, came back from every take(), and was run again after every run
    of it, so the cycle never ended: nothing saved, and no stuck message, the
    one thing that says so to somebody who isn't looking. It stays asked for
    instead, and runs once the file can be written."""
    class _Counting(_WholeSonarr):
        asked = 0

        def series_by_tvdb(self, tvdb_id):
            type(self).asked += 1
            if type(self).asked > 5:
                raise AssertionError("the same series, run over and over")
            return super().series_by_tvdb(tvdb_id)

    runner = _runner(tmp_path, monkeypatch, sonarr_cls=_Counting, takes_on=())
    cfg = runner.cfg
    leftover = _stuck_leftover(cfg)
    runrequest.request(cfg.request_file, 1, "A Show")
    monkeypatch.setattr(Path, "write_text", _no_space(Path.write_text))
    monkeypatch.setattr(statefile, "replace", _no_space_to_replace)

    with pytest.raises(OSError, match="No space left"):
        runner.run(pending=lambda: cli._claim(cfg))

    assert _Counting.asked == 1
    assert [(b["event"], b["file"]) for b in post.bodies()] == \
        [("stuck", leftover.name), ("stuck", GRABBED)]
    assert [r["tvdb_id"] for r in runrequest.pending(cfg.request_file)] == [1]


def test_a_save_that_fails_doesnt_skip_the_ones_after_it(tmp_path, monkeypatch, post, caplog):
    runner = _runner(tmp_path, monkeypatch, takes_on=())
    leftover = _stuck_leftover(runner.cfg)
    ledger = Path(runner.cfg.status_cache).with_name(".staging-ledger.json")

    def full(self):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(ProbeCache, "save", full)
    with caplog.at_level(logging.ERROR, logger="reefarr.runner"):
        with pytest.raises(OSError):
            runner.run()

    store = StatusStore(runner.cfg.status_cache)
    assert [r["status"] for r in store.get(1)["results"]] == ["unimported"]
    assert [r["file"] for r in store.staging()] == [leftover.name]
    assert sorted(json.loads(ledger.read_text(encoding="utf-8"))) == [GRABBED]
    assert progress.read(runner.cfg.progress_file)["state"] == "idle"
    assert len(post.bodies("stuck")) == 2
    assert "couldn't save the probe cache: [Errno 28] No space left on device" in caplog.text


def test_a_save_that_fails_on_something_other_than_disk_doesnt_skip_the_ones_after_it(
        tmp_path, monkeypatch, post, caplog):
    """_saving catches Exception, not OSError, and this is what needs the rest.

    Every other test of this block fails a save with OSError(28), so narrowing
    the catch to OSError passed the whole suite — and a full disk is not the
    only way a saver falls over. ProbeCache.save and StatusStore.save both
    json.dumps with no `default=`, so a value that isn't JSON raises TypeError
    before a file is touched. Under a narrowed catch that ends the finally
    where it stands: no ledger, the strip left on the last grab until the
    staleness window expires, and no flush, so a stuck file goes unannounced —
    the combination this block exists to prevent, and the one nobody notices,
    because the only trace is the loop's "run failed" traceback, which blames
    Sonarr."""
    runner = _runner(tmp_path, monkeypatch, takes_on=())
    leftover = _stuck_leftover(runner.cfg)
    ledger = Path(runner.cfg.status_cache).with_name(".staging-ledger.json")

    def not_json(self):
        raise TypeError("Object of type set is not JSON serializable")

    monkeypatch.setattr(ProbeCache, "save", not_json)
    with caplog.at_level(logging.ERROR, logger="reefarr.runner"):
        with pytest.raises(TypeError):
            runner.run()

    store = StatusStore(runner.cfg.status_cache)
    assert [r["status"] for r in store.get(1)["results"]] == ["unimported"]
    assert [r["file"] for r in store.staging()] == [leftover.name]
    assert sorted(json.loads(ledger.read_text(encoding="utf-8"))) == [GRABBED]
    assert progress.read(runner.cfg.progress_file)["state"] == "idle"
    assert len(post.bodies("stuck")) == 2
    assert "couldn't save the probe cache: Object of type set is not JSON serializable" \
        in caplog.text


def test_a_save_that_fails_after_the_run_fell_over_doesnt_hide_why(tmp_path, monkeypatch, post):
    """The run's own error is the one that says what went wrong. The save's is
    logged, and goes no further."""
    class _Down(_WholeSonarr):
        def series_by_tvdb(self, tvdb_id):
            raise ConnectionError("sonarr went away")

    runner = _runner(tmp_path, monkeypatch, sonarr_cls=_Down, takes_on=())
    leftover = _stuck_leftover(runner.cfg)

    def full(self):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(ProbeCache, "save", full)
    with pytest.raises(ConnectionError):
        runner.run()

    assert [b["file"] for b in post.bodies()] == [leftover.name]


def test_a_save_that_cant_be_swapped_in_leaves_no_temp_file(tmp_path, monkeypatch, post):
    cfg = _cfg(tmp_path, ON)
    _stuck_leftover(cfg)
    monkeypatch.setattr(notify.os, "replace", _refuse_replace)

    _cycle(cfg, f"{OURS}.mkv")

    assert not _notified(tmp_path).with_name(".notified.json.tmp").exists()


def test_every_post_has_a_five_second_timeout_and_follows_no_redirect(tmp_path, post):
    cfg = _cfg(tmp_path, ON)
    _stuck_leftover(cfg)
    _cycle(cfg, f"{OURS}.mkv")
    assert post.calls[0]["timeout"] == 5
    assert post.calls[0]["allow_redirects"] is False


@pytest.mark.parametrize("exc", [ConnectionError("refused"), TimeoutError("read timed out")])
def test_a_raising_or_timing_out_webhook_does_not_stop_the_run(tmp_path, monkeypatch, post, exc):
    runner = _runner(tmp_path, monkeypatch, takes_on=())
    leftover = _stuck_leftover(runner.cfg)
    post.script = [exc]
    post.during = lambda: (progress.read(runner.cfg.progress_file) or {}).get("state")

    results = runner.run()

    assert [r.status for r in results] == ["unimported"]
    assert [r["file"] for r in StatusStore(runner.cfg.status_cache).staging()] == [leftover.name]
    assert progress.read(runner.cfg.progress_file)["state"] == "idle"
    assert len(post.calls) == 1
    # sent after the progress strip went idle, so the web UI doesn't sit on the
    # last grab while a dead webhook times out
    assert post.seen == ["idle"]


def test_nothing_is_sent_until_the_run_has_saved_everything_else(tmp_path, monkeypatch, post):
    """A receiver that takes its time can hold a run up for half a minute. A
    container recreated in that half minute, with the run's results and the
    staging ledger not yet written, lost both, and the next cycle downloaded
    again what was already in staging. So both are on disk before the first
    POST goes, and the order is pinned here, not only the progress strip's."""
    runner = _runner(tmp_path, monkeypatch, takes_on=())
    leftover = _stuck_leftover(runner.cfg)
    ledger = Path(runner.cfg.status_cache).with_name(".staging-ledger.json")

    def on_disk():
        store = StatusStore(runner.cfg.status_cache)
        return ([r["status"] for r in (store.get(1) or {}).get("results", [])],
                [r["file"] for r in store.staging()],
                sorted(json.loads(ledger.read_text(encoding="utf-8"))) if ledger.exists() else None)

    post.during = on_disk
    runner.run()

    assert len(post.calls) == 2, "the leftover the sweep found, and the grab Sonarr refused"
    assert post.seen == [(["unimported"], [leftover.name], [GRABBED])] * 2


def test_bookkeeping_that_blows_up_does_not_stop_the_run(tmp_path, monkeypatch, post, caplog):
    runner = _runner(tmp_path, monkeypatch, takes_on=())

    def boom(self, present):
        raise RuntimeError(f"disk on fire at {URL}")

    monkeypatch.setattr(notify.Notified, "save", boom)
    with caplog.at_level(logging.WARNING, logger="reefarr.notify"):
        results = runner.run()

    assert [r.status for r in results] == ["unimported"]
    assert "stopped on an error" in caplog.text
    assert SECRET not in caplog.text


def test_noting_a_stuck_file_never_raises_into_the_grab(tmp_path, post, caplog):
    # stuck() runs inside _fulfil, between Sonarr refusing a file and the
    # result that says so; anything it raised there would fail that series
    # and the run, over a message
    notifier = notify.Notifier(_cfg(tmp_path, ON))
    with caplog.at_level(logging.WARNING, logger="reefarr.notify"):
        notifier.saw(GRABBED, _stuck(object()), found_by="import")   # a detail that isn't a str
    assert "couldn't queue" in caplog.text


def test_a_stuck_message_that_cant_be_built_does_not_stop_the_run(tmp_path, monkeypatch, post, caplog):
    runner = _runner(tmp_path, monkeypatch, takes_on=())

    def boom(*a, **k):
        raise RuntimeError(f"body on fire at {URL}")

    monkeypatch.setattr(notify, "stuck_body", boom)
    with caplog.at_level(logging.WARNING, logger="reefarr.notify"):
        results = runner.run()

    assert [r.status for r in results] == ["unimported"]
    assert "couldn't queue" in caplog.text
    assert SECRET not in caplog.text


@pytest.mark.parametrize("contents", [
    None, "", '{"x": ', "[1, 2]", "null", "\x00\xff", "dir",
    "deep",     # too deep for json to decode: RecursionError, not ValueError
])
def test_an_unusable_notified_file_is_treated_as_empty(tmp_path, post, caplog, contents):
    cfg = _cfg(tmp_path, ON)
    _stuck_leftover(cfg)
    if contents == "dir":
        _notified(tmp_path).mkdir()
    elif contents == "deep":
        _notified(tmp_path).write_text("[" * 100000, encoding="utf-8")
    elif contents is not None:
        _notified(tmp_path).write_bytes(contents.encode("latin-1"))

    with caplog.at_level(logging.WARNING, logger="reefarr.notify"):
        _cycle(cfg, f"{OURS}.mkv")

    assert len(post.calls) == 1
    if contents == "dir":
        assert "couldn't save .notified.json" in caplog.text
    else:
        assert f"{OURS}.mkv" in json.loads(_notified(tmp_path).read_text(encoding="utf-8"))


def test_a_prune_that_blows_up_while_off_does_not_end_the_run(tmp_path, monkeypatch, post):
    # off, flush() only prunes, and it runs in the run's finally: nothing it
    # meets there may escape, or every cycle ends in a traceback instead of
    # the run's report
    runner = _runner(tmp_path, monkeypatch, spec=NotifySpec(enabled=False, url=URL), takes_on=())
    _notified(tmp_path).write_text(json.dumps({"gone.mkv": {"mtime_ns": 1}}), encoding="utf-8")

    def boom(staging_dir):
        raise RuntimeError("anything at all")

    monkeypatch.setattr(notify, "_listing", boom)

    assert [r.status for r in runner.run()] == ["unimported"]
    assert post.calls == []


def test_a_save_that_fails_partway_keeps_the_last_record(tmp_path, monkeypatch, post):
    # /config full, or the container killed mid-write. The save is written
    # beside the file and swapped in, so a torn write costs nothing. Written in
    # place, it would leave a stub that loads as empty, and every stuck file
    # would be announced again every cycle for as long as the disk stayed full.
    cfg = _cfg(tmp_path, ON)
    _stuck_leftover(cfg)
    _cycle(cfg, f"{OURS}.mkv")

    def torn(self, data, *a, **k):
        with open(self, "w", encoding="utf-8") as fh:
            fh.write(data[:3])
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as m:
        m.setattr(Path, "write_text", torn)
        _cycle(cfg, f"{OURS}.mkv")
    _cycle(cfg, f"{OURS}.mkv")

    assert len(post.bodies("stuck")) == 1


def test_a_garbage_entry_is_not_a_record_of_anything(tmp_path, post):
    cfg = _cfg(tmp_path, ON)
    _stuck_leftover(cfg)
    _notified(tmp_path).write_text(json.dumps({"gone.mkv": 5, f"{OURS}.mkv": "yes"}), encoding="utf-8")

    _cycle(cfg, f"{OURS}.mkv")

    # the stuck file wasn't really recorded, so it's news; the gone one still clears
    assert sorted((b["event"], b["file"], b["series"]) for b in post.bodies()) == \
        [("cleared", "gone.mkv", None), ("stuck", f"{OURS}.mkv", None)]


# ── the address never reaches a log line ─────────────────────────────────────


def _fail_with(tmp_path, post, caplog, exc, url=URL):
    cfg = _cfg(tmp_path, NotifySpec(enabled=True, url=url))
    _stuck_leftover(cfg)
    post.script = [exc]
    with caplog.at_level(logging.WARNING):
        _cycle(cfg, f"{OURS}.mkv")
    assert len(post.calls) == 1
    return caplog.text


def test_the_full_url_is_redacted_from_the_log(tmp_path, post, caplog):
    text = _fail_with(tmp_path, post, caplog, Exception(f"404 Client Error: Not Found for url: {URL}"))
    assert SECRET not in text
    assert "<webhook>" in text
    assert "couldn't send to NOTIFY_WEBHOOK_URL" in text


def test_the_path_only_form_is_redacted_from_the_log(tmp_path, post, caplog):
    # urllib3's own words: the host, which is harmless, and the path, which isn't
    exc = ConnectionError(
        "HTTPConnectionPool(host='ha.local', port=8123): Max retries exceeded with url: "
        "/api/webhook/SECRETWEBHOOKID (Caused by NewConnectionError('<urllib3.connection."
        "HTTPConnection object at 0x7f>: Failed to establish a new connection: [Errno 111] "
        "Connection refused'))")
    text = _fail_with(tmp_path, post, caplog, exc)
    assert SECRET not in text
    assert "host='ha.local'" in text, "the host is what says where to look — keep it"


def test_an_ntfy_token_in_the_query_is_redacted(tmp_path, post, caplog):
    # ?auth= is base64 of the whole Authorization value — here "Bearer tk"
    url = "https://ntfy.example/tvg-alerts?auth=QmVhcmVyIHRr"
    text = _fail_with(tmp_path, post, caplog,
                      ConnectionError("Max retries exceeded with url: /tvg-alerts?auth=QmVhcmVyIHRr"), url=url)
    assert "tvg-alerts" not in text
    assert "QmVhcmVyIHRr" not in text


@pytest.mark.parametrize("url, message", [
    # requests' real texts for the two ways to leave the scheme off. With a port,
    # the colon makes it pass for a scheme and no adapter wants it...
    ("ha.local:8123/api/webhook/SECRETWEBHOOKID",
     "No connection adapters were found for 'ha.local:8123/api/webhook/SECRETWEBHOOKID'"),
    # ...and without one, it's MissingSchema, which says the URL twice
    ("ha.local/api/webhook/SECRETWEBHOOKID",
     "Invalid URL 'ha.local/api/webhook/SECRETWEBHOOKID': No scheme supplied. "
     "Perhaps you meant https://ha.local/api/webhook/SECRETWEBHOOKID?"),
])
def test_a_url_with_no_scheme_is_redacted(tmp_path, post, caplog, url, message):
    text = _fail_with(tmp_path, post, caplog, ValueError(message), url=url)
    assert SECRET not in text


PIECES = [
    ("url: /api/webhook/SECRETWEBHOOKID", URL),                              # the path alone
    ("url: /SECRETWEBHOOKID", "https://ntfy.example/SECRETWEBHOOKID?auth=QmVhcmVyIHRr"),  # ...when there's a query
    ("params SECRETWEBHOOKID=1", "https://ntfy.example/t?SECRETWEBHOOKID=1"),  # the query alone
    (f"for url: {URL}", URL),                                                # the lot
    ("pool: https://user:SECRETWEBHOOKID@ntfy.example", "https://user:SECRETWEBHOOKID@ntfy.example/t"),
    # the other half of a basic-auth login, on its own
    ("login SECRETUSER refused", "https://SECRETUSER:pw@ntfy.example/alerts"),
    # requests re-quotes a path before urllib3 sees it, so that's the form it quotes back
    ("url: /api/webhook/SECRET%20WEBHOOKID", "http://ha.local:8123/api/webhook/SECRET WEBHOOKID"),
    # ...and requests and urllib3 normalise an address that isn't in canonical
    # form, so what they quote back isn't what was typed. Each text is what
    # requests 2.31 and urllib3 2.7 put after "Max retries exceeded with url: ".
    ("url: /tvg?auth=SECRET%2BTOKEN", "http://ha.local:8123/tvg?auth=SECRET%2bTOKEN"),   # escapes upper-cased
    ("url: /api/webhook/abc_SECRETid", "http://ha.local:8123/api/webhook/abc%5FSECRETid"),  # unreserved decoded
    ("url: /api/webhook/SECRETid", "http://ha.local:8123/api/x/../webhook/SECRETid"),       # dot segments resolved
    ("url: /api/webhook/SECRETid", "http://ha.local:8123/api/./webhook/SECRETid"),
    ("url: /SECRETTOPIC/publish", "https://ntfy.example/x/../SECRETTOPIC/publish"),   # not the last segment
    # through an HTTP proxy urllib3 quotes back the whole URL, parsed again after
    # requests has decoded %2e to ".", so escaped dot segments are resolved too
    ("url: http://ha.local:8123/api/webhook/SECRETid", "http://ha.local:8123/api/x/%2e%2e/webhook/SECRETid"),
    ("url: http://ha.local:8123/api/webhook/SECRETid", "http://ha.local:8123/api/x/.%2E/webhook/SECRETid"),
    ("url: http://ha.local:8123/api/webhook/SECRETid", "http://ha.local:8123/api/%2e/webhook/SECRETid"),
    # ...and decoded once only: decoded twice, the %25 here would become a "%"
    # and then "%41" an "A", and neither is what goes over the wire
    ("url: http://ha.local:8123/api/webhook/SECRET%2541id", "http://ha.local:8123/api/x/%2e%2e/webhook/SECRET%2541id"),
    ("url: /api/webhook/SECRET%5Bx%5Did", "http://ha.local:8123/api/webhook/SECRET[x]id"),   # [ and ] escaped
    ("url: /api/webhook/SECRET%25zzid", "http://ha.local:8123/api/webhook/SECRET%zzid"),    # a stray % escaped
    ("url: /api/webhook/SECR%C3%89Tid", "http://ha.local:8123/api/webhook/SECRÉTid"),        # non-ASCII as UTF-8
    # while requests' own MissingSchema message has it just as typed, lower case and all
    ("Invalid URL 'ha.local/tvg?auth=SECRET%2bTOKEN': No scheme supplied.", "ha.local/tvg?auth=SECRET%2bTOKEN"),
    # overlapping pieces: a user name that is the start of the topic mustn't split it
    ("url: /tvg-SECRETTOPIC", "https://tvg:pw@ntfy.example/tvg-SECRETTOPIC"),
    ("url: /api/webhook/SECRETID", "https://api:pw@ha.local/api/webhook/SECRETID"),
]

# ...and spellings no rule about escapes predicts, so only requests' and
# urllib3's own code can say them. A "%" that isn't an escape makes urllib3
# escape every "%" in that piece, the real escapes too; through a proxy, a dot
# segment glued to an escaped slash is left half-resolved. The same texts from
# requests 2.31 and 2.34, urllib3 2.7.
AS_SENT = [
    ("url: /api/webhook/SECRET%25zz%252Bid", "http://ha.local:8123/api/webhook/SECRET%zz%2Bid"),
    ("url: /tvg?auth=SECRET%252Btok%25", "https://ntfy.example/tvg?auth=SECRET%2btok%"),
    ("url: http://ha.local:8123/api/y%2F../webhook/SECRETid",
     "http://ha.local:8123/api/x/%2e%2e/y%2F%2e%2e/webhook/SECRETid"),
    # through a proxy this goes as "http://ha.local:8123/api/webhook/", the start
    # of the direct request's line: replaced first, it would break that one's
    # match. The login keeps the address as typed from matching the line whole
    ("Failed to parse headers (url=http://ha.local:8123/api/webhook/SECRETid/..): x",
     "http://tvg:pw@ha.local:8123/api/webhook/SECRETid/%2e%2e"),
]


@functools.cache
def _installed_requests():
    """The requests that's really installed, if there is one — conftest's stub
    has no idea how an address is spelt on the wire."""
    stub = sys.modules.pop("requests", None)
    try:
        return importlib.import_module("requests")
    except ImportError:
        return None
    finally:
        # every other test goes on getting the stub
        if stub is not None:
            sys.modules["requests"] = stub


@pytest.fixture
def installed_requests(monkeypatch):
    real = _installed_requests()
    if real is None:
        pytest.skip("requests isn't installed here: it's a runtime dependency, not a test one")
    monkeypatch.setattr(notify, "requests", real)
    # the patterns are cached per address, and ones worked out under the stub
    # would be handed straight back
    notify._patterns.cache_clear()
    yield real
    notify._patterns.cache_clear()


@pytest.mark.parametrize("text, url", PIECES)
def test_redact_covers_each_piece(text, url):
    assert "SECRET" not in notify.redact(text, url)


@pytest.mark.parametrize("text, url", PIECES + AS_SENT)
def test_redact_covers_what_requests_and_urllib3_really_send(installed_requests, text, url):
    # PIECES too: asking the real requests must add to what's covered, never
    # take away — it can't prepare "ha.local/..." at all, for one
    assert "SECRET" not in notify.redact(text, url)


def test_redact_leaves_a_bare_slash_and_an_unparseable_url_alone():
    assert notify.redact("a/b/c", "https://ntfy.example/") == "a/b/c"
    assert notify.redact("hello", "") == "hello"
    # urlsplit refuses this one; the whole string still goes
    assert notify.redact("bad http://[SECRET/x here", "http://[SECRET/x") == "bad <webhook> here"


@pytest.mark.parametrize("status, says", [(404, "HTTP 404"), (301, "a redirect")])
def test_an_http_error_logs_the_code_and_the_fix_not_the_url(tmp_path, post, caplog, status, says):
    cfg = _cfg(tmp_path, ON)
    _stuck_leftover(cfg)
    post.script = [status]
    with caplog.at_level(logging.WARNING):
        _cycle(cfg, f"{OURS}.mkv")
    assert says in caplog.text
    assert "NOTIFY_WEBHOOK_URL" in caplog.text
    assert SECRET not in caplog.text


@pytest.mark.parametrize("answer", [
    200, 204, 301, 302, 400, 401, 404, 413, 422, 429, 500, 503, None,
    ConnectionError("Max retries exceeded with url: /api/webhook/SECRETWEBHOOKID"),
    TimeoutError("read timed out"),
])
def test_no_answer_puts_the_address_in_the_log(tmp_path, post, caplog, answer):
    # every branch of _send logs something, the INFO line on a 2xx included, and
    # none of them may carry the address. A "cleared" is due too, so a 2xx logs twice.
    caplog.set_level(logging.DEBUG)
    cfg = _cfg(tmp_path, ON)
    _stuck_leftover(cfg)
    _notified(tmp_path).write_text(json.dumps({"gone.mkv": {"mtime_ns": 1}}), encoding="utf-8")
    post.script = [answer, answer]

    _cycle(cfg, f"{OURS}.mkv")

    assert [r for r in caplog.records if r.name == "reefarr.notify"], "every answer is logged"
    assert SECRET not in caplog.text
    assert URL not in caplog.text


@pytest.mark.parametrize("logger, level, fmt, args", [
    # connectionpool's request line, DEBUG, so only under -v
    ("urllib3.connectionpool", logging.DEBUG, '%s://%s:%s "%s %s %s" %s %s',
     ("http", "ha.local", 8123, "POST", "/api/webhook/SECRETWEBHOOKID", "HTTP/1.1", 200, None)),
    # connection's, at WARNING, so even without -v
    ("urllib3.connection", logging.WARNING, "Failed to parse headers (url=%s): %s",
     (URL, "missing header")),
])
def test_urllib3s_own_log_lines_are_redacted(tmp_path, caplog, logger, level, fmt, args):
    caplog.set_level(logging.DEBUG)
    cfg = _cfg(tmp_path, ON)
    notify.Notifier(cfg)
    notify.Notifier(cfg)    # a second cycle's: still one filter, not two

    logging.getLogger(logger).log(level, fmt, *args)

    assert SECRET not in caplog.text
    assert "<webhook>" in caplog.text
    for name in notify._URLLIB3_LOGGERS:
        filters = [f for f in logging.getLogger(name).filters if isinstance(f, notify._RedactFilter)]
        assert len(filters) == 1


def test_nothing_is_filtered_while_notify_is_off(tmp_path):
    notify.Notifier(_cfg(tmp_path, NotifySpec(enabled=False, url=URL)))
    assert not any(isinstance(f, notify._RedactFilter)
                   for f in logging.getLogger("urllib3.connectionpool").filters)


@pytest.mark.parametrize("spec, line", [
    (NotifySpec(enabled=True, url=URL), "notify    : on — NOTIFY_WEBHOOK_URL is set"),
    # said of this container only, and printed by both of them: reefarr-web
    # always lands here, because that one is never given the address while the
    # fetch loop can be sending fine — and so does the fetch loop itself, which
    # is where README says to run this. So it leads with the fix, which is the
    # fetch-loop reader's to make, and keeps the web container as the qualifier
    (NotifySpec(enabled=True, url=""),
     "notify    : on, but NOTIFY_WEBHOOK_URL is not set in this container. Add it to the "
     ".env beside docker-compose.yml, then docker compose up -d. Only the fetch loop "
     "(reefarr) is given the address, so asked in reefarr-web this line says nothing "
     "about whether anything is being sent"),
    (NotifySpec(enabled=False, url=URL),
     "notify    : off (notify.enabled in config.yml); NOTIFY_WEBHOOK_URL is set"),
    (NotifySpec(enabled=False, url=""), "notify    : off (notify.enabled in config.yml)"),
])
def test_check_says_on_or_off_and_never_the_url(tmp_path, capsys, post, spec, line):
    sonarr = types.SimpleNamespace(quality_profiles=lambda: [])

    assert cli.cmd_check(_cfg(tmp_path, spec), sonarr, None) == 0

    out = capsys.readouterr().out
    assert line in out.splitlines()
    assert SECRET not in out and URL not in out
    assert post.calls == [], "check reports; it doesn't send a test message"


# ── what arrives ─────────────────────────────────────────────────────────────


def test_the_stuck_payload(tmp_path, post):
    cfg = _cfg(tmp_path, ON)
    _touch(cfg.staging_dir, GRABBED)
    leftover = _stuck_leftover(cfg)
    notifier = notify.Notifier(cfg)
    # in a run's own order: the sweep, then _fulfil
    notifier.saw(leftover.name, _stuck("Sonarr didn't import it after 1 scan(s)"), found_by="sweep")
    notifier.saw(GRABBED, _stuck(), found_by="import", series="A Show", episode="S2026E23", tvdb_id=1)
    notifier.flush()

    assert [c["url"] for c in post.calls] == [URL, URL]
    assert all("data" not in c for c in post.calls), "a JSON body, not a form"
    assert post.bodies() == [
        {
            "event": "stuck",
            "file": leftover.name,
            "detail": "Sonarr didn't import it after 1 scan(s)",
            "found_by": "sweep",
            "series": None,
            "episode": None,
            "tvdb_id": None,
            "title": "Reefarr: Sonarr won't import a file",
            "message": f"{leftover.name}: Sonarr didn't import it after 1 scan(s). Nothing deletes "
                       "it — look at it in Sonarr's manual import, or remove it by hand.",
        },
        {
            "event": "stuck",
            "file": GRABBED,
            "detail": REFUSED,
            "found_by": "import",
            "series": "A Show",
            "episode": "S2026E23",
            "tvdb_id": 1,
            "title": "Reefarr: Sonarr won't import a file",
            "message": f"{GRABBED}: {REFUSED}. Nothing deletes it — look at it in Sonarr's "
                       "manual import, or remove it by hand.",
        },
    ]


def test_the_cleared_payload():
    entry = {"at": "2026-09-21T01:00:00+00:00", "mtime_ns": 1,
             "series": "A Show", "episode": "S2026E23", "tvdb_id": 1}
    assert notify.cleared_body(GRABBED, entry) == {
        "event": "cleared",
        "file": GRABBED,
        "detail": "",
        "found_by": None,
        "series": "A Show",
        "episode": "S2026E23",
        "tvdb_id": 1,
        "title": "Reefarr: a stuck file has left staging",
        "message": f"{GRABBED} has left staging: Sonarr imported it, or somebody removed it.",
    }


def test_the_headers_give_ntfy_a_title_and_a_templated_message(tmp_path, post):
    cfg = _cfg(tmp_path, ON)
    _stuck_leftover(cfg)
    _cycle(cfg, f"{OURS}.mkv")

    body = post.calls[0]["json"]
    assert post.calls[0]["headers"] == {"X-Title": body["title"], "X-Template": "yes",
                                        "X-Message": "{{.message}}"}
    for title in (notify.TITLE_STUCK, notify.TITLE_CLEARED):
        # requests sends headers as latin-1, and ntfy templates the title too
        assert title.isascii() and "{{" not in title


def test_a_cleared_post_has_the_cleared_title_in_its_header(tmp_path, post):
    # ntfy takes the title from X-Title, not the body: the all-clear mustn't
    # arrive on somebody's phone saying "won't import"
    cfg = _cfg(tmp_path, ON)
    _notified(tmp_path).write_text(json.dumps({GRABBED: {"mtime_ns": 1}}), encoding="utf-8")

    _cycle(cfg)

    assert [c["json"]["event"] for c in post.calls] == ["cleared"]
    assert post.calls[0]["headers"] == {"X-Title": notify.TITLE_CLEARED, "X-Template": "yes",
                                        "X-Message": "{{.message}}"}


def test_the_message_names_the_problem_and_the_recovery():
    stuck = notify.stuck_body(GRABBED, REFUSED, found_by="import")["message"]
    assert GRABBED in stuck and "Not an upgrade" in stuck
    assert "manual import" in stuck and "remove it by hand" in stuck
    assert "left staging" in notify.cleared_body(GRABBED, {})["message"]


def test_a_huge_reason_is_capped_and_the_recovery_survives():
    # Sonarr's reasons are joined with no cap (staging.import_file), and a
    # receiver that refuses one oversized message every time would, with
    # _flush's stop at the first failure, block everything queued behind it for
    # good — and retry the same oversized message first, every cycle.
    #
    # 4,096 bytes is ntfy's message limit, which is the number MAX_TEXT exists
    # to stay well short of, so that is what this is measured against. Against
    # the constant it only said a clip happened: both assertions scaled with it,
    # and raising MAX_TEXT to 100,000 passed the whole suite.
    body = notify.stuck_body(GRABBED, "Sonarr says: " + "x" * 20000, found_by="sweep")
    assert len(body["detail"]) <= notify.MAX_TEXT
    assert len(json.dumps(body).encode("utf-8")) < 4096
    assert body["message"].endswith("remove it by hand.")


# ── the shipped files ────────────────────────────────────────────────────────


def test_compose_passes_the_url_to_the_fetch_loop_only():
    # read as text: the yaml module is stubbed in this suite
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    loop, web = compose.split("reefarr-web:", 1)
    assert "- NOTIFY_WEBHOOK_URL=${NOTIFY_WEBHOOK_URL:-}" in loop
    assert "NOTIFY_WEBHOOK_URL" not in web, "the web container never sends anything"
    assert "NOTIFY_WEBHOOK_URL:?" not in compose, "optional: most people won't set it"


def test_the_example_config_ships_notify_off():
    example = (ROOT / "config.example.yml").read_text(encoding="utf-8")
    assert "\nnotify:\n  enabled: false\n" in example
    block = example.split("\nnotify:\n", 1)[1].split("\n\n", 1)[0]
    assert "url" not in block
