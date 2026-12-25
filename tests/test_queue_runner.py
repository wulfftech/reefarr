"""The Runner with a download queue attached: what it offers, what it reports,
and what it leaves alone.

The queue here is FakeQueue, which implements downloads.Queue over a real
downloads.Snapshot and answers every question with downloads.py's own
functions, so partition, the exclusions and the dead memory are the real
rules. Only offer() is a stand-in: a small pump that admits through
downloads.entry_from_offer (so an offer the real queue would refuse as
unusable is refused here too), holds what's already running, and can be
scripted to answer anything else.

Everything that touches the world (the listing, the probe, the download and
the import) is stood in for, the way test_providers and test_manualgrab do;
everything between them is the real Runner.
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import re
import secrets
import types
from pathlib import Path

import pytest

from helpers import candidate, episode
from test_probecache import make_cfg
from reefarr import __main__ as cli
from reefarr import downloads, naming, staging
from reefarr import runner as runner_mod
from reefarr.config import ProviderSpec, SeriesSpec, SourceSpec
from reefarr.manualgrab import key_for
from reefarr.runner import Result, Runner

TVDB = 81189
SHOW = "Mr Men"
HOUR = dt.timedelta(hours=1)


def _stem(season, number, title, source="youtube"):
    return naming.release_name(SHOW, season, number, title, 480, "h264", "aac", source)


def entry(season=2, number=5, *, state="waiting", origin="cycle", video="old", source="youtube",
          kills=0, enqueued=None, started=None, tvdb=TVDB) -> downloads.Entry:
    """An entry as the queue would hold it. Its video is deliberately not one
    any listing below offers unless a test says so, so a test can tell a
    Result that came from the entry from one that came from a new match."""
    now = downloads.utcnow()
    return downloads.Entry(
        key=key_for(tvdb, season, number), id=secrets.token_hex(8), state=state, origin=origin,
        tvdb_id=tvdb, season=season, episode=number, series_title=SHOW, episode_title="x",
        source_type=None if origin == "manual" else source, source=source, video_id=video,
        url=f"https://example.invalid/{video}", stem=_stem(season, number, "x", source), ytdl={},
        enqueued_at=enqueued or now,
        started_at=started if started is not None or state == "waiting" else now,
        kills=kills, token=None if state == "waiting" else secrets.token_hex(8),
    )


def dead(video, season=2, number=5, *, reason="killed", until=None) -> downloads.DeadRecord:
    now = downloads.utcnow()
    return downloads.DeadRecord(
        video=video, until=until or now + dt.timedelta(days=7), reason=reason,
        key=key_for(TVDB, season, number), series_title=SHOW, ident=f"S{season:02d}E{number:02d}",
        at=now)


class FakeQueue:
    """downloads.Queue over a Snapshot. `admitting` is the switch; `verdicts`
    is a script of offer() answers, used in order, after which offer() plays
    a small pump (see the module docstring)."""

    def __init__(self, *, admitting=True, verdicts=(), limit=5):
        self.snap = downloads.Snapshot()
        self.now = downloads.utcnow()
        self._admitting = admitting
        self.verdicts = list(verdicts)
        self.limit = limit
        self.offers: list[downloads.Offer] = []
        self.promoted: list[tuple[str, str]] = []

    def add(self, *entries):
        for e in entries:
            self.snap.entries[e.key] = e
        return self

    def admitting(self, cfg):
        return self._admitting

    def partition(self, tvdb_id, wanted):
        return downloads.partition(self.snap, tvdb_id, wanted)

    def excluded_videos(self):
        return downloads.excluded_videos(self.snap, self.now)

    def dead_for(self, key):
        return downloads.dead_for(self.snap, key, self.now)

    def temp_stems(self):
        return downloads.temp_stems(self.snap)

    def owned_stems(self):
        return downloads.owned_stems(self.snap)

    def entry_for(self, key):
        return downloads.entry_for(self.snap, key)

    def last_failure(self, key):
        return downloads.last_failure(self.snap, key)

    def _counts(self):
        t = downloads.tally(self.snap)
        return dict(waiting=t["waiting"], downloading=t["running"] + t["importing"], limit=self.limit)

    def offer(self, cfg, offer):
        self.offers.append(offer)
        if self.verdicts:
            return downloads.Verdict(self.verdicts.pop(0), None, **self._counts())
        made = downloads.entry_from_offer(offer, self.now, secrets.token_hex(8))
        if made is None:
            return downloads.Verdict(downloads.UNUSABLE, None, **self._counts())
        there = self.snap.entries.get(offer.key)
        if there is not None and (there.state != "waiting" or offer.origin != "manual"):
            return downloads.Verdict(downloads.HELD, there, **self._counts())
        if offer.origin != "manual" and there is None:
            t = downloads.tally(self.snap)
            if t["waiting"] + t["running"] >= self.limit:
                return downloads.Verdict(downloads.FULL, None, **self._counts())
        self.snap.entries[offer.key] = made
        return downloads.Verdict(downloads.QUEUED, made, **self._counts())

    def promote(self, key, origin):
        self.promoted.append((key, origin))


def test_the_fake_is_a_queue_and_so_is_the_view():
    """The Protocol is the contract the Runner is written against; a fake that
    drifted from it would be testing some other Runner."""
    assert isinstance(FakeQueue(), downloads.Queue)
    assert isinstance(downloads.View(downloads.Snapshot(), downloads.utcnow()), downloads.Queue)


# ── the rig ─────────────────────────────────────────────────────────────────


class _Source:
    name = "youtube"
    # what a real source hangs on its candidates: resolved options, a login
    # among them. No offer may ever carry this.
    ytdl_opts = {"username": "viewer@example.com", "password": "hunter2"}

    def __init__(self, cands):
        self._cands = cands

    def enumerate(self, limit):
        return list(self._cands)

    def resolve(self, cand):
        return cand


def cand(ident, title, **kw):
    kw.setdefault("resolved", True)
    return candidate(source="youtube", ident=ident, title=title, height=480,
                     vcodec="h264", acodec="aac", **kw)


def rig(tmp_path, monkeypatch, *, eps, listings, queue=None, origin="cycle", **cfg):
    """A Runner over fakes. `eps` and `listings` are keyed by tvdb id; each
    tvdb id is a configured series with one youtube source."""
    world = types.SimpleNamespace(listed=[], probed=[], downloads=[], imported=[], planned=[])

    def build(kind, options, *a, **k):
        tvdb = int(options["url"].rsplit("/", 1)[1])
        world.listed.append(tvdb)
        return _Source(listings.get(tvdb, []))

    def probe(url, opts=None, *a, **k):
        world.probed.append(url)
        return None, None

    def download(c, staging_dir, stem, config, progress_hook=None, **kw):
        world.downloads.append(types.SimpleNamespace(cand=c, stem=stem, kw=kw))
        made = Path(staging_dir) / f"{stem}.mkv"
        made.write_bytes(b"video")
        return made

    def import_file(sonarr, path, sonarr_dir, **kw):
        world.imported.append(path.name)
        return staging.Import("imported", "imported")

    monkeypatch.setattr(runner_mod, "build", build)
    monkeypatch.setattr(runner_mod, "probe_or_reason", probe)
    monkeypatch.setattr(runner_mod, "download", download)
    monkeypatch.setattr(runner_mod.staging, "import_file", import_file)

    series = [SeriesSpec(tvdb_id=t, sources=[SourceSpec(
        type="youtube", options={"url": f"https://example.invalid/{t}",
                                 "yt_dlp": {"player_client": "android"}})])
              for t in eps]
    config = make_cfg(tmp_path, series=series, **cfg)
    config.staging_dir.mkdir(parents=True, exist_ok=True)
    sonarr = types.SimpleNamespace(
        series_by_tvdb=lambda t: {"id": t, "title": SHOW, "monitored": True},
        wanted=lambda sid, seasons, seasons_from, ignore_air_date=False, ended=False: list(eps[sid]),
    )
    runner = Runner(config, sonarr, dry_run=False, verify_parse=False, queue=queue, origin=origin)

    real_plan = runner._plan

    def plan(spec, wanted, title=None, *rest):
        world.planned.append([e.number for e in wanted])
        return real_plan(spec, wanted, title, *rest)

    monkeypatch.setattr(runner, "_plan", plan)
    return runner, world


def by_number(results):
    return {r.number: r for r in results}


# ── R1: the partition comes before any probe or plan ────────────────────────


def test_held_episodes_come_from_the_queue_and_are_never_probed(tmp_path, monkeypatch):
    """Each listed candidate for a held episode is a different video, unresolved,
    so matching it at all would probe it. Partitioned first, nothing is."""
    now = downloads.utcnow()
    q = FakeQueue().add(
        entry(2, 5, kills=1, enqueued=now - 2 * HOUR - dt.timedelta(minutes=5)),
        entry(2, 6, state="running", started=now - 3 * HOUR - dt.timedelta(minutes=1)),
        entry(2, 7, state="importing"),
    )
    eps = [episode(2, 5, "Mr Uppity"), episode(2, 8, "Mr Bump"), episode(2, 6, "Mr Tickle"),
           episode(2, 7, "Mr Happy")]
    listing = [cand("v5", "Mr Uppity", resolved=False), cand("v6", "Mr Tickle", resolved=False),
               cand("v7", "Mr Happy", resolved=False), cand("v8", "Mr Bump")]
    runner, world = rig(tmp_path, monkeypatch, eps={TVDB: eps}, listings={TVDB: listing}, queue=q)

    results = runner.run()

    assert world.probed == []
    assert world.planned == [[8]], "_plan saw only the episode the queue doesn't hold"
    assert [r.number for r in results] == [5, 8, 6, 7], "in Sonarr's order, not held-first"
    got = by_number(results)
    assert (got[5].status, got[5].detail) == (
        "queued", "in the download queue since 2h ago, second try after being killed at 24h")
    assert (got[6].status, got[6].detail) == ("downloading", "downloading since 3h ago (of 24h)")
    assert (got[7].status, got[7].detail) == ("downloading", "downloaded; Sonarr is importing it")
    assert got[8].status == "queued"
    assert [o.video_id for o in q.offers] == ["v8"]
    # the page shows the release name the queue will write, in every held state
    assert [got[n].release for n in (5, 6, 7)] == [
        q.snap.entries[key_for(TVDB, 2, n)].stem for n in (5, 6, 7)]


def test_a_first_try_in_the_queue_doesnt_claim_a_second(tmp_path, monkeypatch):
    q = FakeQueue().add(entry(2, 5))
    runner, _ = rig(tmp_path, monkeypatch, eps={TVDB: [episode(2, 5, "Mr Uppity")]},
                    listings={TVDB: []}, queue=q)
    [result] = runner.run()
    assert result.detail == "in the download queue since just now"


def test_a_series_wholly_in_the_queue_lists_no_source(tmp_path, monkeypatch):
    q = FakeQueue().add(entry(2, 5), entry(2, 6, state="running"))
    runner, world = rig(tmp_path, monkeypatch,
                        eps={TVDB: [episode(2, 5, "Mr Uppity"), episode(2, 6, "Mr Tickle")]},
                        listings={TVDB: [cand("v5", "Mr Uppity")]}, queue=q)

    results = runner.run()

    assert world.listed == [] and world.planned == []
    assert [r.status for r in results] == ["queued", "downloading"]


# ── R2: an active video isn't matched to a second episode ───────────────────


def test_a_video_downloading_for_one_episode_is_not_matched_to_another(tmp_path, monkeypatch, caplog):
    """v1 is E5's, in the queue. The uploader titled it as E6, so without the
    exclusion E6 would match it too: two children on one temp file."""
    q = FakeQueue().add(entry(2, 5, state="running", video="v1"))
    runner, _ = rig(tmp_path, monkeypatch,
                    eps={TVDB: [episode(2, 5, "Mr Uppity"), episode(2, 6, "Mr Tickle")]},
                    listings={TVDB: [cand("v1", "Mr Tickle")]}, queue=q)

    with caplog.at_level(logging.INFO, logger="reefarr.runner"):
        got = by_number(runner.run())

    assert (got[6].status, got[6].detail) == ("no-match", "no source has it")
    assert q.offers == []
    lines = [r.getMessage() for r in caplog.records]
    assert any(line.endswith("1 excluded by the download queue") for line in lines)
    assert not any("known-dead" in line for line in lines), "its own line, not folded in"


# ── R3: the dead memory ─────────────────────────────────────────────────────


def _dead_rig(tmp_path, monkeypatch, record, listing):
    q = FakeQueue()
    q.snap.dead[record.video] = record
    runner, _ = rig(tmp_path, monkeypatch, eps={TVDB: [episode(2, 5, "Mr Uppity")]},
                    listings={TVDB: listing}, queue=q)
    return runner, q


def test_a_dead_video_is_passed_over_for_another_upload(tmp_path, monkeypatch):
    runner, q = _dead_rig(tmp_path, monkeypatch, dead("youtube:v1"),
                          [cand("v1", "Mr Uppity"), cand("v2", "Mr Uppity")])
    [result] = runner.run()
    assert result.status == "queued"
    assert [o.video_id for o in q.offers] == ["v2"]


def test_a_dead_video_with_no_alternative_is_reported_killed(tmp_path, monkeypatch):
    record = dead("youtube:v1")
    runner, q = _dead_rig(tmp_path, monkeypatch, record, [cand("v1", "Mr Uppity")])

    [result] = runner.run()

    assert result.status == "killed"
    day = record.until.astimezone().strftime("%a %d %b")
    assert result.detail == (f"youtube:v1 went over the 24h cap twice and was stopped; skipped until "
                             f"{day}. Another upload that matches before then is used, or paste one "
                             f"on Manual grab.")
    assert q.offers == []


def test_a_dead_record_doesnt_hide_a_source_that_listed_nothing(tmp_path, monkeypatch):
    """With every source empty, "no source has it" would blame the uploads for
    what is most likely a wrong source URL, and so would blaming the kill.
    The empty listing is said first, as it is with no queue."""
    runner, _ = _dead_rig(tmp_path, monkeypatch, dead("youtube:v1"), [])
    [result] = runner.run()
    assert (result.status, result.detail) == (
        "no-match", "every source listed 0 candidates — check the source URL")


def test_a_dead_record_is_found_by_sonarrs_numbering(tmp_path, monkeypatch):
    """The queue keys an episode by Sonarr's numbers (manualgrab.key_for), so
    the dead record for a scene-mapped episode is under those, not the scene
    numbers its release name is written with."""
    ep = episode(2, 5, "Mr Uppity")
    ep.scene_season, ep.scene_number = 3, 1
    q = FakeQueue()
    q.snap.dead["youtube:v1"] = dead("youtube:v1")
    runner, _ = rig(tmp_path, monkeypatch, eps={TVDB: [ep]},
                    listings={TVDB: [cand("v1", "Mr Uppity")]}, queue=q)
    [result] = runner.run()
    assert result.status == "killed"


def test_the_skip_date_is_the_operators_local_day(tmp_path, monkeypatch):
    """The date a video comes back is read by somebody in this container's
    timezone. A minute either side of midnight UTC, the local date is a
    different one under any offset but none; with no offset the two can't
    differ, and there's nothing to tell apart. The pump says the same day
    for the same record (test_pump's P22 and P35 twins of this)."""
    offset = dt.datetime.now().astimezone().utcoffset()
    if not offset:
        pytest.skip("this box keeps UTC, where the local day and the UTC day are the same")
    base = (downloads.utcnow() + dt.timedelta(days=3)).replace(second=0, microsecond=0)
    until = base.replace(hour=23, minute=59) if offset > dt.timedelta(0) else base.replace(hour=0, minute=1)
    assert until.astimezone().date() != until.date(), "the case this is here for"
    runner, _ = _dead_rig(tmp_path, monkeypatch, dead("youtube:v1", until=until), [cand("v1", "Mr Uppity")])
    [result] = runner.run()
    assert f"skipped until {until.astimezone().strftime('%a %d %b')}." in result.detail


def test_a_cancelled_video_is_a_no_match_that_says_so(tmp_path, monkeypatch):
    record = dead("youtube:v1", reason="cancelled")
    runner, _ = _dead_rig(tmp_path, monkeypatch, record, [cand("v1", "Mr Uppity")])
    [result] = runner.run()
    day = record.until.astimezone().strftime("%a %d %b")
    assert (result.status, result.detail) == (
        "no-match", f"the only match (youtube:v1) was skipped by hand until {day}")


def test_an_expired_dead_record_is_matchable_again(tmp_path, monkeypatch):
    record = dead("youtube:v1", until=downloads.utcnow() - dt.timedelta(minutes=1))
    runner, q = _dead_rig(tmp_path, monkeypatch, record, [cand("v1", "Mr Uppity")])
    [result] = runner.run()
    assert result.status == "queued"
    assert [o.video_id for o in q.offers] == ["v1"]


def test_an_expired_record_with_no_match_is_a_plain_no_match(tmp_path, monkeypatch):
    record = dead("youtube:v1", until=downloads.utcnow() - dt.timedelta(minutes=1))
    runner, _ = _dead_rig(tmp_path, monkeypatch, record, [cand("v9", "Something Else")])
    [result] = runner.run()
    assert (result.status, result.detail) == ("no-match", "no source has it")


# ── R4 and R5: max_per_run, and what spends it ──────────────────────────────


def _three(tmp_path, monkeypatch, queue, **cfg):
    eps = [episode(2, 5, "Mr Uppity"), episode(2, 6, "Mr Tickle"), episode(2, 7, "Mr Happy")]
    listing = [cand("v5", "Mr Uppity"), cand("v6", "Mr Tickle"), cand("v7", "Mr Happy")]
    return rig(tmp_path, monkeypatch, eps={TVDB: eps}, listings={TVDB: listing}, queue=queue, **cfg)


def test_max_per_run_caps_what_one_scan_adds(tmp_path, monkeypatch):
    q = FakeQueue()
    runner, _ = _three(tmp_path, monkeypatch, q, max_per_run=2)

    got = by_number(runner.run())

    assert [got[n].status for n in (5, 6, 7)] == ["queued", "queued", "budget"]
    assert got[7].detail == "max_per_run=2 reached", "today's message, unchanged"
    assert len(q.offers) == 2


def test_a_provider_switched_off_offers_nothing(tmp_path, monkeypatch):
    q = FakeQueue()
    runner, _ = _three(tmp_path, monkeypatch, q, providers={"youtube": ProviderSpec(max_per_run=0)})

    results = runner.run()

    assert q.offers == []
    assert {(r.status, r.detail) for r in results} == {("budget", "youtube: max_per_run=0 reached")}


def test_only_an_offer_the_queue_takes_spends_the_budget(tmp_path, monkeypatch):
    q = FakeQueue(verdicts=[downloads.FULL, downloads.UNSAVED, downloads.UNUSABLE])
    eps = [episode(2, n, t) for n, t in ((5, "Mr Uppity"), (6, "Mr Tickle"), (7, "Mr Happy"),
                                         (8, "Mr Bump"))]
    listing = [cand(f"v{e.number}", e.title) for e in eps]
    runner, _ = rig(tmp_path, monkeypatch, eps={TVDB: eps}, listings={TVDB: listing}, queue=q,
                    providers={"youtube": ProviderSpec(max_per_run=5)})

    got = by_number(runner.run())

    assert (got[5].status, got[5].detail) == (
        "queue-full", "the download queue is full (0 of 5); the next scan tries again")
    assert (got[6].status, got[6].detail) == (
        "failed", "couldn't save the download queue (/config full or read-only?)")
    assert (got[7].status, got[7].detail) == (
        "failed", "the match's address or file name isn't one the download queue will keep")
    assert got[8].status == "queued"
    assert runner.budget == runner.cfg.max_per_run - 1
    assert runner.provider_budget["youtube"] == 4
    assert all(got[n].release for n in (5, 6, 7, 8)), "each found something; it says which"


def test_a_full_queue_says_how_full(tmp_path, monkeypatch):
    q = FakeQueue(limit=2).add(entry(3, 1, video="a"), entry(3, 2, state="running", video="b"))
    runner, _ = rig(tmp_path, monkeypatch, eps={TVDB: [episode(2, 5, "Mr Uppity")]},
                    listings={TVDB: [cand("v5", "Mr Uppity")]}, queue=q)
    [result] = runner.run()
    assert (result.status, result.detail) == (
        "queue-full", "the download queue is full (2 of 2); the next scan tries again")
    assert runner.budget == runner.cfg.max_per_run


def test_a_release_name_too_long_to_keep_is_unusable_and_costs_nothing(tmp_path, monkeypatch):
    """The spec said a Runner-built offer can't be unusable. It can: a long
    enough episode title makes a release name over downloads.STEM_BYTES."""
    title = "A" * 260
    q = FakeQueue()
    runner, _ = rig(tmp_path, monkeypatch, eps={TVDB: [episode(2, 5, title)]},
                    listings={TVDB: [cand("v5", title)]}, queue=q)

    [result] = runner.run()

    assert len(q.offers[0].stem.encode()) > downloads.STEM_BYTES
    assert result.status == "failed" and "download queue will keep" in result.detail
    assert runner.budget == runner.cfg.max_per_run
    assert q.snap.entries == {}


def test_an_offer_carries_the_stored_block_and_never_the_login(tmp_path, monkeypatch):
    q = FakeQueue()
    runner, _ = rig(tmp_path, monkeypatch, eps={TVDB: [episode(2, 5, "Mr Uppity")]},
                    listings={TVDB: [cand("v5", "Mr Uppity")]}, queue=q)

    runner.run()

    [offer] = q.offers
    assert offer.ytdl == {"player_client": "android"}
    assert "hunter2" not in repr(offer) and "viewer@example.com" not in repr(offer)
    assert (offer.key, offer.source, offer.source_type, offer.video_id, offer.origin) == (
        key_for(TVDB, 2, 5), "youtube", "youtube", "v5", "cycle")
    assert offer.stem == _stem(2, 5, "Mr Uppity")


def test_the_queue_key_is_sonarrs_numbering_not_the_release_names(tmp_path, monkeypatch):
    """A scene-mapped episode is written with scene numbers in its name, but
    the queue's place for it is Sonarr's episode, like manualgrab.key_for."""
    ep = episode(2, 5, "Mr Uppity")
    ep.scene_season, ep.scene_number = 3, 1
    q = FakeQueue()
    runner, _ = rig(tmp_path, monkeypatch, eps={TVDB: [ep]},
                    listings={TVDB: [cand("v5", "Mr Uppity")]}, queue=q)
    runner.run()
    [offer] = q.offers
    assert (offer.key, offer.season, offer.episode) == (key_for(TVDB, 2, 5), 2, 5)
    assert "S03E01" in offer.stem


# ── R6: a failure queued again stays a failure ──────────────────────────────


def test_a_last_failure_is_reported_failed_and_queued_again(tmp_path, monkeypatch):
    q = FakeQueue()
    at = downloads.utcnow() - HOUR
    q.snap.recent.append(downloads.Event(
        id="0" * 16, key=key_for(TVDB, 2, 5), series_title=SHOW, ident="S02E05",
        episode_title="Mr Uppity", origin="cycle", provider="youtube", video_id="v5",
        url="https://example.invalid/v5", state="failed", detail="HTTP Error 403", at=at))
    runner, _ = rig(tmp_path, monkeypatch, eps={TVDB: [episode(2, 5, "Mr Uppity")]},
                    listings={TVDB: [cand("v5", "Mr Uppity")]}, queue=q)

    [result] = runner.run()

    assert (result.status, result.detail) == (
        "failed", f"last try failed {at.astimezone().strftime('%H:%M')}: HTTP Error 403; queued again")
    assert key_for(TVDB, 2, 5) in q.snap.entries, "and it was admitted"
    assert runner.budget == runner.cfg.max_per_run - 1
    # the word says failed, so the row says the queue has it, for the page to
    # show the retry's ending once there is one (web._summarize)
    assert result.requeued
    [row] = runner.status.get(TVDB)["results"]
    assert row["requeued"] is True


def test_only_a_failure_queued_again_is_marked_as_the_queues(tmp_path, monkeypatch):
    runner, _ = rig(tmp_path, monkeypatch, eps={TVDB: [episode(2, 5, "Mr Uppity")]},
                    listings={TVDB: [cand("v5", "Mr Uppity")]}, queue=FakeQueue())
    [result] = runner.run()
    assert (result.status, result.requeued) == ("queued", False)
    [row] = runner.status.get(TVDB)["results"]
    assert "requeued" not in row, "every other row is written as it always was"


class _LateQueue(FakeQueue):
    """A queue whose partition missed an entry that offer() then finds: the
    race the partition leaves only in principle, answered with held."""

    def partition(self, tvdb_id, wanted):
        return [], list(wanted)

    def excluded_videos(self):
        return frozenset()


def test_an_offer_held_by_an_entry_reports_the_entry_and_costs_nothing(tmp_path, monkeypatch):
    q = _LateQueue().add(entry(2, 5, state="running", started=downloads.utcnow() - 3 * HOUR))
    runner, _ = rig(tmp_path, monkeypatch, eps={TVDB: [episode(2, 5, "Mr Uppity")]},
                    listings={TVDB: [cand("v5", "Mr Uppity")]}, queue=q)
    [result] = runner.run()
    assert (result.status, result.detail) == ("downloading", "downloading since 3h ago (of 24h)")
    assert runner.budget == runner.cfg.max_per_run


@pytest.mark.parametrize("kind, status, detail", [
    (downloads.HELD, "queued", "in the download queue already"),
    ("bogus", "failed", "the download queue gave an answer this doesn't know ('bogus')"),
])
def test_an_answer_with_nothing_to_describe_still_says_something(tmp_path, monkeypatch,
                                                                 kind, status, detail):
    q = FakeQueue(verdicts=[kind])
    runner, _ = rig(tmp_path, monkeypatch, eps={TVDB: [episode(2, 5, "Mr Uppity")]},
                    listings={TVDB: [cand("v5", "Mr Uppity")]}, queue=q)
    [result] = runner.run()
    assert (result.status, result.detail) == (status, detail)
    assert runner.budget == runner.cfg.max_per_run


@pytest.mark.parametrize("seconds, said", [
    (0, "just now"), (59, "just now"), (60, "1m ago"), (3599, "59m ago"), (3600, "1h ago"),
    (3 * 3600 - 1, "2h ago"), (172799, "47h ago"), (172800, "2d ago"),
])
def test_how_long_ago_reads(seconds, said):
    """The web's thresholds, floored: 2h59m is "2h ago", the way people say it."""
    now = downloads.utcnow()
    assert runner_mod._ago(now - dt.timedelta(seconds=seconds), now) == said


def test_a_plain_queue_reports_its_counts(tmp_path, monkeypatch):
    q = FakeQueue().add(entry(3, 1, video="a"), entry(3, 2, state="importing", video="b"))
    runner, _ = rig(tmp_path, monkeypatch, eps={TVDB: [episode(2, 5, "Mr Uppity")]},
                    listings={TVDB: [cand("v5", "Mr Uppity")]}, queue=q)
    [result] = runner.run()
    assert (result.status, result.detail) == ("queued", "in the download queue (2 waiting, 1 downloading)")


# ── R7: the staged leftover is reused inline ────────────────────────────────


def test_a_staged_leftover_from_this_match_is_imported_inline(tmp_path, monkeypatch):
    q = FakeQueue()
    runner, world = rig(tmp_path, monkeypatch, eps={TVDB: [episode(2, 5, "Mr Uppity")]},
                        listings={TVDB: [cand("v5", "Mr Uppity")]}, queue=q)
    name = f"{_stem(2, 5, 'Mr Uppity')}.mkv"
    (runner.cfg.staging_dir / name).write_bytes(b"video")
    runner.ledger.record(name, "youtube:v5")
    # the cycle's own sweep would hand it over first; this is _fulfil's reuse
    monkeypatch.setattr(runner, "_sweep_staging", lambda: None)

    [result] = runner.run()

    assert result.status == "grabbed"
    assert q.offers == [] and world.downloads == []
    assert world.imported == [name]
    assert runner.budget == runner.cfg.max_per_run


# ── R8: origins ─────────────────────────────────────────────────────────────


def test_a_series_asked_for_by_run_now_is_offered_as_run_now(tmp_path, monkeypatch):
    """Three series, A B C. After A, somebody presses Run now on B: B runs next
    as run-now, then the schedule comes round to B again (all held now), then
    C, which is back to a cycle's."""
    eps = {1: [episode(1, 1, "Alpha")], 2: [episode(1, 1, "Beta")], 3: [episode(1, 1, "Gamma")]}
    listings = {1: [cand("a1", "Alpha")], 2: [cand("b1", "Beta")], 3: [cand("c1", "Gamma")]}
    q = FakeQueue()
    runner, _ = rig(tmp_path, monkeypatch, eps=eps, listings=listings, queue=q)
    asks = [[2]]

    runner.run(pending=lambda: asks.pop(0) if asks else [])

    assert [(o.tvdb_id, o.origin) for o in q.offers] == [(1, "cycle"), (2, "run-now"), (3, "cycle")]


@pytest.mark.parametrize("origin", ["cycle", "run-now"])
def test_a_runner_offers_as_what_it_was_built_as(tmp_path, monkeypatch, origin):
    q = FakeQueue()
    runner, _ = rig(tmp_path, monkeypatch, eps={TVDB: [episode(2, 5, "Mr Uppity")]},
                    listings={TVDB: [cand("v5", "Mr Uppity")]}, queue=q, origin=origin)
    runner.run()
    assert [o.origin for o in q.offers] == [origin]


def test_the_default_origin_is_a_cycles(tmp_path, monkeypatch):
    q = FakeQueue()
    runner = Runner(make_cfg(tmp_path), sonarr=None, queue=q)
    assert runner._origin == "cycle"


def test_run_now_moves_a_waiting_scan_entry_up(tmp_path, monkeypatch):
    waiting = entry(2, 5)
    q = FakeQueue().add(waiting, entry(2, 6, state="running"), entry(2, 7, origin="manual"))
    eps = [episode(2, 5, "Mr Uppity"), episode(2, 6, "Mr Tickle"), episode(2, 7, "Mr Happy")]
    runner, _ = rig(tmp_path, monkeypatch, eps={TVDB: eps}, listings={TVDB: []}, queue=q,
                    origin="run-now")
    runner.run()
    assert q.promoted == [(waiting.key, "run-now")]


def test_a_cycle_moves_nothing_up(tmp_path, monkeypatch):
    q = FakeQueue().add(entry(2, 5))
    runner, _ = rig(tmp_path, monkeypatch, eps={TVDB: [episode(2, 5, "Mr Uppity")]},
                    listings={TVDB: []}, queue=q)
    runner.run()
    assert q.promoted == []


# ── R9: attached but not admitting ──────────────────────────────────────────


def test_a_draining_queue_downloads_inline_around_its_temp_files(tmp_path, monkeypatch):
    q = FakeQueue(admitting=False).add(entry(2, 5, video="old5"), entry(4, 1, state="running",
                                                                        video="sib"))
    runner, world = rig(tmp_path, monkeypatch,
                        eps={TVDB: [episode(2, 5, "Mr Uppity"), episode(2, 6, "Mr Tickle")]},
                        listings={TVDB: [cand("v5", "Mr Uppity"), cand("v6", "Mr Tickle")]}, queue=q)

    got = by_number(runner.run())

    assert got[5].status == "queued", "the held episode is still skipped"
    assert got[6].status == "grabbed"
    assert q.offers == []
    [fetched] = world.downloads
    assert fetched.cand.id == "v6"
    assert fetched.kw == {"keep_stems": frozenset({".tvg-youtube-old5", ".tvg-youtube-sib"})}
    assert runner.budget == runner.cfg.max_per_run - 1


def _not_admitting(kind, *entries, dead_records=()):
    """A queue attached but not admitting: a pump draining after the queue was
    switched off, or the read-only View a one-shot run gets beside a daemon's
    queue file. Both still own files and videos, and the Run must work around
    them exactly as it does around an admitting one."""
    q = FakeQueue(admitting=False).add(*entries)
    for record in dead_records:
        q.snap.dead[record.video] = record
    return q if kind == "draining" else downloads.View(q.snap, q.now)


NOT_ADMITTING = pytest.mark.parametrize("kind", ["draining", "view"])


@NOT_ADMITTING
def test_not_admitting_still_leaves_out_a_video_a_child_has(tmp_path, monkeypatch, kind):
    """v1 is downloading for E5 in the daemon. The one-shot run beside it (or
    the draining pump's own scan) mustn't match it to E6 and download it
    inline onto the child's temp file."""
    q = _not_admitting(kind, entry(2, 5, state="running", video="v1"))
    runner, world = rig(tmp_path, monkeypatch,
                        eps={TVDB: [episode(2, 5, "Mr Uppity"), episode(2, 6, "Mr Tickle")]},
                        listings={TVDB: [cand("v1", "Mr Tickle")]}, queue=q)
    got = by_number(runner.run())
    assert (got[6].status, got[6].detail) == ("no-match", "no source has it")
    assert world.downloads == []


@NOT_ADMITTING
def test_not_admitting_still_reports_a_killed_video(tmp_path, monkeypatch, kind):
    """The killed row is what makes a one-shot run exit 1 for a video the
    daemon gave up on; a View has to say it as the pump would."""
    q = _not_admitting(kind, dead_records=[dead("youtube:v1")])
    runner, world = rig(tmp_path, monkeypatch, eps={TVDB: [episode(2, 5, "Mr Uppity")]},
                        listings={TVDB: [cand("v1", "Mr Uppity")]}, queue=q)
    [result] = runner.run()
    assert result.status == "killed"
    assert world.downloads == []


def test_with_no_queue_download_is_called_as_it_always_was(tmp_path, monkeypatch):
    runner, world = rig(tmp_path, monkeypatch, eps={TVDB: [episode(2, 5, "Mr Uppity")]},
                        listings={TVDB: [cand("v5", "Mr Uppity")]})
    [result] = runner.run()
    assert result.status == "grabbed"
    assert world.downloads[0].kw == {}, "no new keyword reaches download() with the queue off"


# ── R10: the sweep leaves a child's file to the child ───────────────────────


def _sweep_rig(tmp_path, monkeypatch, names, kind="admitting"):
    owned = entry(2, 5, state="running")
    q = FakeQueue().add(owned) if kind == "admitting" else _not_admitting(kind, owned)
    runner, _ = rig(tmp_path, monkeypatch, eps={}, listings={}, queue=q)
    for name in names(owned.stem):
        path = runner.cfg.staging_dir / name
        path.write_bytes(b"video")
        then = path.stat().st_mtime - 3600
        os.utime(path, (then, then))
    swept, saw = [], []

    def sweep(sonarr, staging_dir, sonarr_dir, tick=None, skip=frozenset()):
        found = staging.leftovers(staging_dir, skip=skip)
        swept.extend(p.name for p in found)
        return [(p, staging.Import("pending", "still going")) for p in found]

    monkeypatch.setattr(runner_mod.staging, "sweep", sweep)
    runner.notifier = types.SimpleNamespace(saw=lambda name, *a, **k: saw.append(name),
                                            flush=lambda: None)
    return runner, owned, swept, saw


@pytest.mark.parametrize("kind", ["admitting", "draining", "view"])
def test_the_sweep_does_not_scan_a_file_a_child_owns(tmp_path, monkeypatch, kind):
    """Not only the pump's own sweep: a one-shot run beside the daemon, or a
    draining pump, sweeps the same staging directory its children rename into."""
    other = "Tom Scott - S2026E25 [WEBDL-2160p][Opus][AV1]-youtube.mkv"
    runner, owned, swept, saw = _sweep_rig(tmp_path, monkeypatch,
                                           lambda stem: [f"{stem}.mkv", other], kind)

    runner.run()

    assert swept == [other], "the other leftover is still swept"
    assert saw == [other], "and no notification about the child's file"


def test_a_staging_holding_only_a_childs_file_isnt_swept_at_all(tmp_path, monkeypatch):
    runner, owned, swept, saw = _sweep_rig(tmp_path, monkeypatch, lambda stem: [f"{stem}.mkv"])
    called = []
    monkeypatch.setattr(runner_mod.staging, "sweep", lambda *a, **k: called.append(k) or [])
    runner.run()
    assert called == [] and saw == []
    assert runner.stuck_in_staging == []


# ── R11: manual grabs ───────────────────────────────────────────────────────


VIDEO = "https://www.youtube.com/watch?v=x14GvmeM1hk"


def grab_rig(tmp_path, monkeypatch, queue):
    runner, world = rig(tmp_path, monkeypatch, eps={}, listings={}, queue=queue)
    runner.sonarr = types.SimpleNamespace(
        series_by_tvdb=lambda t: {"id": 423, "title": SHOW},
        episodes=lambda sid: [episode(2, 5, "Mr Uppity")],
    )
    return runner, world


def payload(**kw):
    return {"url": VIDEO, "tvdb_id": TVDB, "season": 2, "episode": 5, "series_title": SHOW,
            "episode_title": "Mr Uppity", "video_title": "Mr Men, Mr Uppity",
            "video_id": "x14GvmeM1hk", "height": 480, "vcodec": "h264", "acodec": "aac",
            "source": "youtube", "ytdl": {"player_client": "android"}, **kw}


def test_a_grab_with_a_queue_is_queued_as_a_manual_entry(tmp_path, monkeypatch):
    q = FakeQueue()
    runner, world = grab_rig(tmp_path, monkeypatch, q)

    outcome = runner.grab_manual(payload())

    assert outcome["state"] == "queued"
    assert outcome["detail"] == "in the download queue (1 waiting, 0 downloading)"
    assert world.downloads == []
    [offer] = q.offers
    assert (offer.origin, offer.source_type, offer.source, offer.video_id, offer.ytdl) == (
        "manual", None, "youtube", "x14GvmeM1hk", {"player_client": "android"})
    assert offer.key == key_for(TVDB, 2, 5)
    assert runner.budget == runner.cfg.max_per_run, "a grab spends no budget, queued or not"


@pytest.mark.parametrize("video_id", ["", None, "x14G/../vmeM1hk", "x14GvmeM1hk\n"])
def test_a_grab_whose_id_isnt_a_handle_gets_one_from_its_address(tmp_path, monkeypatch, video_id):
    q = FakeQueue()
    runner, _ = grab_rig(tmp_path, monkeypatch, q)
    runner.grab_manual(payload(video_id=video_id))
    assert q.offers[0].video_id == downloads.url_id(VIDEO)


@pytest.mark.parametrize("source", ["a b", "", None, "../x", "youtube\n"])
def test_a_grab_whose_source_isnt_a_handle_is_manual(tmp_path, monkeypatch, source):
    q = FakeQueue()
    runner, _ = grab_rig(tmp_path, monkeypatch, q)
    outcome = runner.grab_manual(payload(source=source))
    assert q.offers[0].source == "manual"
    assert outcome["release"].endswith("-manual")


def test_a_grab_for_an_episode_already_downloading_is_refused(tmp_path, monkeypatch):
    running = entry(2, 5, state="running", started=downloads.utcnow() - 3 * HOUR)
    q = FakeQueue().add(running)
    runner, world = grab_rig(tmp_path, monkeypatch, q)

    outcome = runner.grab_manual(payload())

    assert outcome["state"] == "refused"
    assert outcome["detail"] == ("S02E05 is already downloading (since 3h ago); "
                                 "it's stopped at 24h if it doesn't finish")
    assert world.downloads == []
    assert q.snap.entries[running.key] is running


def test_a_grab_for_an_episode_sonarr_is_importing_is_refused(tmp_path, monkeypatch):
    q = FakeQueue().add(entry(2, 5, state="importing"))
    runner, _ = grab_rig(tmp_path, monkeypatch, q)
    outcome = runner.grab_manual(payload())
    assert (outcome["state"], outcome["detail"]) == (
        "refused", "S02E05 is downloaded already, and Sonarr is importing it")


def test_a_grab_replaces_the_scans_match_that_was_waiting(tmp_path, monkeypatch):
    waiting = entry(2, 5, video="scanned")
    q = FakeQueue().add(waiting)
    runner, _ = grab_rig(tmp_path, monkeypatch, q)

    outcome = runner.grab_manual(payload())

    assert outcome["state"] == "queued"
    assert outcome["detail"].startswith("in the download queue in place of the match that was waiting")
    now = q.snap.entries[waiting.key]
    assert (now.video_id, now.origin) == ("x14GvmeM1hk", "manual") and now.id != waiting.id


def test_a_draining_queue_refuses_a_grab_for_an_episode_it_still_has(tmp_path, monkeypatch):
    q = FakeQueue(admitting=False).add(entry(2, 5))
    runner, world = grab_rig(tmp_path, monkeypatch, q)

    outcome = runner.grab_manual(payload())

    assert (outcome["state"], outcome["detail"]) == (
        "refused", "that episode is in the download queue already; cancel it on this page first, "
                   "or wait for it")
    assert q.offers == [] and world.downloads == []


def test_a_draining_queue_downloads_any_other_grab_inline_around_it(tmp_path, monkeypatch):
    q = FakeQueue(admitting=False).add(entry(3, 1, video="sib"))
    runner, world = grab_rig(tmp_path, monkeypatch, q)

    outcome = runner.grab_manual(payload(video_id=""))

    assert outcome["state"] == "grabbed"
    assert q.offers == []
    [fetched] = world.downloads
    assert fetched.kw == {"keep_stems": frozenset({".tvg-youtube-sib"})}
    assert fetched.cand.id == downloads.url_id(VIDEO), "the same names the queue would use"


@pytest.mark.parametrize("state", ["running", "waiting"])
@NOT_ADMITTING
def test_not_admitting_refuses_a_grab_of_a_video_the_queue_has_for_another_episode(
        tmp_path, monkeypatch, kind, state):
    """S03E01's entry has this video. Downloaded inline for S02E05 it would be
    a second yt-dlp on the one .tvg-youtube-<id> file: the running child's, or
    the .part a waiting one resumes from. keep_stems saves it from the
    cleanup, not from that."""
    q = _not_admitting(kind, entry(3, 1, state=state, video="x14GvmeM1hk"))
    runner, world = grab_rig(tmp_path, monkeypatch, q)

    outcome = runner.grab_manual(payload())

    assert (outcome["state"], outcome["detail"]) == (
        "refused", "that video is in the download queue for another episode; wait for it to "
                   "finish, or cancel that one on this page first")
    assert world.downloads == []


def test_admitting_queues_a_grab_of_a_video_another_episode_has(tmp_path, monkeypatch):
    """Two entries may share a video (one upload of a double episode, say):
    the pump never starts the second while the first is running, so the
    queue takes it and nothing here refuses it."""
    q = FakeQueue().add(entry(3, 1, state="running", video="x14GvmeM1hk"))
    runner, world = grab_rig(tmp_path, monkeypatch, q)
    outcome = runner.grab_manual(payload())
    assert outcome["state"] == "queued"
    assert world.downloads == []


@pytest.mark.parametrize("kind, detail", [
    (downloads.UNSAVED, "couldn't save the download queue (/config full or read-only?)"),
    (downloads.UNUSABLE, "that address or file name isn't one the download queue will keep"),
    # a manual offer may go past the limit, so full is an answer it never gets
    (downloads.FULL, "the download queue gave an answer this doesn't know ('full')"),
])
def test_a_grab_the_queue_couldnt_take_failed(tmp_path, monkeypatch, kind, detail):
    q = FakeQueue(verdicts=[kind])
    runner, world = grab_rig(tmp_path, monkeypatch, q)
    outcome = runner.grab_manual(payload())
    assert (outcome["state"], outcome["detail"]) == ("failed", detail)
    assert world.downloads == []


def test_a_grab_without_a_queue_keeps_todays_id_and_source(tmp_path, monkeypatch):
    runner, world = grab_rig(tmp_path, monkeypatch, None)
    outcome = runner.grab_manual(payload(video_id="", source="a b"))
    assert outcome["state"] == "grabbed"
    [fetched] = world.downloads
    assert (fetched.cand.id, fetched.cand.source) == (VIDEO, "a b")
    assert fetched.kw == {}


# ── R12: every status is reported ───────────────────────────────────────────


def test_every_status_the_runner_can_emit_is_one_the_report_prints():
    text = Path(runner_mod.__file__).read_text(encoding="utf-8")
    emitted = set(re.findall(r'status="([^"]+)"', text))
    assert {"queued", "downloading", "queue-full", "killed"} <= emitted, "the walk found them"
    assert emitted <= set(cli._STATUS_ORDER), emitted - set(cli._STATUS_ORDER)


def _result(status):
    return Result(series=SHOW, season=2, number=5, episode_title="Mr Uppity", status=status)


def test_a_kill_fails_a_one_shot_run(capsys):
    assert cli._report([_result("killed")]) == 1
    assert "killed (1)" in capsys.readouterr().out


@pytest.mark.parametrize("status", ["queued", "downloading", "queue-full"])
def test_a_wait_in_the_queue_doesnt(status, capsys):
    assert cli._report([_result(status)]) == 0
    assert f"{status} (1)" in capsys.readouterr().out
