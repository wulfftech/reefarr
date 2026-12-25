"""When a magnet with no metadata is cleared: once it has been seen so for `metadata_minutes`, and
twice an episode at most until a week after the first. It went by the grab, so one that had waited
its turn in qBittorrent was removed on first sight; and with the VPN down every magnet Sonarr
grabbed was blocklisted after half an hour, one after another, for as long as it lasted."""

from __future__ import annotations

import datetime as dt
import json

import pytest

from reefarr import fallback
from test_fallback_metadata_stalls import FakeSonarr, row

START = dt.datetime(2026, 12, 24, 3, 0, tzinfo=dt.timezone.utc)
MINUTE = dt.timedelta(minutes=1)


class Box:
    """Sonarr's queue as it stands at each look, five minutes apart."""

    def __init__(self, tmp_path):
        self.now, self.said = START, set()
        self.store = fallback.Store(tmp_path / ".fallback.json", clock=lambda: self.now)
        self.sonarr = FakeSonarr([])

    def stuck(self, *magnets, message=fallback.METADATA[0]):
        """`magnets` are (download id, episode ids), each grabbed two days ago."""
        added = (START - dt.timedelta(days=2)).isoformat()
        self.sonarr.rows = [{**row(queue_id=n * 100 + e, download_id=name, episode_id=e, message=message),
                             "added": added} for n, (name, eps) in enumerate(magnets, 1) for e in eps]

    def look(self, minutes=0, dry_run=False):
        """The queue ids removed by a look this many minutes on."""
        self.now += minutes * MINUTE
        before = len(self.sonarr.calls)
        fallback.clear_stalls(self.sonarr, self.store, self.now, 30, dry_run=dry_run, said=self.said)
        return [c[1] for c in self.sonarr.calls[before:] if c[0] == "remove"]

    def lines(self):
        return [line["line"] for line in fallback.read(self.store.path)["log"]]


@pytest.fixture
def b(tmp_path):
    return Box(tmp_path)


def test_one_grabbed_long_ago_has_its_half_hour_from_when_it_is_first_seen(b):
    b.stuck(("A", [11]))
    assert b.look() == [] and b.look(29) == []
    assert b.look(1) == [111]


def test_one_that_gets_its_metadata_and_loses_it_starts_again(b):
    b.stuck(("A", [11]))
    b.look()
    b.stuck()
    b.look(20)
    b.stuck(("A", [11]))
    assert b.look(20) == [] and b.look(30) == [111]


def test_a_restart_does_not_start_the_clock_again(b):
    b.stuck(("A", [11]))
    b.look()
    b.store = fallback.Store(b.store.path, clock=lambda: b.now)
    assert b.look(30) == [111]


def test_a_first_sight_in_the_future_is_now(b):
    b.stuck(("A", [11]))
    b.store.data["metadata_watch"] = {"A": (START + dt.timedelta(days=400)).isoformat()}
    assert b.look() == [] and b.look(30) == [111]


def _outage(b, episodes=(11,), hours=12):
    """The VPN down: every magnet Sonarr grabs gets nothing, and each removed is grabbed anew."""
    removed, n = [], 0
    b.stuck((f"M{n}", episodes))
    for _ in range(hours * 12):
        if got := b.look(5):
            removed += got
            n += 1
            b.stuck((f"M{n}", episodes))
    return removed, f"M{n}"


def test_an_outage_costs_an_episode_two_releases_and_the_third_is_left(b):
    removed, left = _outage(b)
    assert len(removed) == 2 and left == "M2"
    assert len([line for line in b.lines() if "left alone" in line]) == 1, "said once"


def test_a_week_on_it_is_cleared_again(b):
    _outage(b)
    assert b.look(6 * 24 * 60) == []
    assert len(b.look(24 * 60)) == 1


def test_a_pack_counts_for_each_of_its_episodes(b):
    _outage(b, episodes=(11, 12))
    b.stuck(("X", [12]), ("Y", [13]))
    b.look()
    assert b.look(30) == [213], "episode 12 has had its two, 13 has had none"


def test_a_removal_sonarr_refused_and_a_dry_run_are_not_counted(b):
    b.stuck(("A", [11]))
    b.sonarr.fail_remove = {111}
    b.look()
    assert b.look(30) == [111]
    b.look(5, dry_run=True)
    assert b.store.data["metadata_episodes"] == {}


def test_what_the_file_keeps_is_bounded_and_the_newest(b):
    first = START - dt.timedelta(days=1)
    b.store.data["metadata_episodes"] = {
        str(n): {"replaced": 1, "first": (first + n * MINUTE).isoformat()}
        for n in range(100, 100 + fallback.STALL_EPISODES_KEPT)}
    b.stuck(("A", [11]))
    b.look()
    b.look(30)
    kept = fallback.read(b.store.path)["metadata_episodes"]
    assert len(kept) == fallback.STALL_EPISODES_KEPT and "11" in kept and "100" not in kept


def test_an_entry_that_is_not_one_is_left_out(tmp_path):
    path = tmp_path / ".fallback.json"
    at = START.isoformat()
    path.write_text(json.dumps({
        "metadata_watch": {"A": at, "B": 5, "C": "2026-12-24T03:00:00", "": at, "D": None},
        "metadata_episodes": {"11": {"replaced": 2, "first": at}, "x": {"replaced": 2, "first": at},
                              "12": {"replaced": "2", "first": at}, "13": {"replaced": 1}}}), encoding="utf-8")
    got = fallback.read(path)
    assert got["metadata_watch"] == {"A": at}
    assert got["metadata_episodes"] == {"11": {"replaced": 2, "first": at}}
    path.write_text(json.dumps({"metadata_watch": [], "metadata_episodes": "x"}), encoding="utf-8")
    assert fallback.read(path)["metadata_watch"] == fallback.read(path)["metadata_episodes"] == {}
