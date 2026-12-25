"""Fetch now on one episode takes the video a run of the series would give it. The other missing
episodes were left out of the plan, so nothing claimed their videos: "The Heist, Part 2" was the best
title for Part 1, and was imported as it."""

from __future__ import annotations

import pytest

from helpers import episode

from reefarr import downloads
from test_queue_runner import TVDB, FakeQueue, by_number, cand, entry, rig

PARTS = [episode(1, 1, "The Heist, Part 1"), episode(1, 2, "The Heist, Part 2")]


@pytest.mark.parametrize("queued", [False, True])
def test_a_siblings_video_is_the_siblings(tmp_path, monkeypatch, queued):
    q = FakeQueue() if queued else None
    runner, world = rig(tmp_path, monkeypatch, eps={TVDB: PARTS},
                        listings={TVDB: [cand("p2", "The Heist, Part 2")]}, queue=q)

    [result] = runner.run(only_tvdb=TVDB, only_episodes=[(1, 1)])

    assert (result.number, result.status) == (1, "no-match")
    assert world.downloads == [] and world.imported == [] and not (q and q.offers)


@pytest.mark.parametrize("queued", [False, True])
def test_only_the_episode_asked_for_is_fetched(tmp_path, monkeypatch, queued):
    q = FakeQueue() if queued else None
    listing = [cand("p1", "The Heist, Part 1"), cand("p2", "The Heist, Part 2")]
    runner, world = rig(tmp_path, monkeypatch, eps={TVDB: PARTS}, listings={TVDB: listing}, queue=q)

    [result] = runner.run(only_tvdb=TVDB, only_episodes=[(1, 1)])

    assert result.number == 1 and result.status != "no-match"
    assert [d.cand.id for d in world.downloads] + [o.video_id for o in (q.offers if q else [])] == ["p1"]


def test_a_sibling_waiting_in_the_queue_is_neither_reported_nor_moved_up(tmp_path, monkeypatch):
    q = FakeQueue().add(entry(1, 2))
    runner, _ = rig(tmp_path, monkeypatch, eps={TVDB: PARTS}, origin="run-now",
                    listings={TVDB: [cand("p1", "The Heist, Part 1")]}, queue=q)

    results = runner.run(only_tvdb=TVDB, only_episodes=[(1, 1)])

    assert list(by_number(results)) == [1]
    assert q.promoted == []


def test_the_episode_asked_for_already_in_the_queue_lists_no_source(tmp_path, monkeypatch):
    q = FakeQueue().add(entry(1, 1, state="running", started=downloads.utcnow()))
    runner, world = rig(tmp_path, monkeypatch, eps={TVDB: PARTS},
                        listings={TVDB: [cand("p2", "The Heist, Part 2")]}, queue=q)

    [result] = runner.run(only_tvdb=TVDB, only_episodes=[(1, 1)])

    assert result.status == "downloading" and world.listed == []


def test_an_episode_sonarr_no_longer_wants_lists_no_source(tmp_path, monkeypatch):
    runner, world = rig(tmp_path, monkeypatch, eps={TVDB: PARTS[1:]},
                        listings={TVDB: [cand("p2", "The Heist, Part 2")]})
    assert runner.run(only_tvdb=TVDB, only_episodes=[(1, 1)]) == [] and world.listed == []
