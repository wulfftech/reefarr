"""A CuriosityStream collection cut at catalogue_limit keeps its first episodes, with or
without a season:.

enumerate sorted on the candidate's numbering, which only a source with a season: sets,
so a collection with none sorted on str(media_id): ids 98, 99, 100, 101 in broadcast
order, cut at 2, kept episodes 3 and 4. It sorts on the row's
own number (_episode_number), then on the media id as a number. Measured on 2026-11-03:
the one configured CuriosityStream source has a season:, so nothing listed changes today.
"""

from __future__ import annotations

import pytest

from reefarr.sources.curiositystream import CuriositystreamSource


def _source(monkeypatch, rows, season=None):
    src = CuriositystreamSource(series="2", season=season)
    monkeypatch.setattr(CuriositystreamSource, "_get", lambda self: {"media": rows})
    return src


def _row(media_id, order, title=None):
    return {"id": media_id, "collection_order": order, "title": title or f"Episode {order + 1}"}


@pytest.mark.parametrize("season", [None, 1])
def test_a_cut_keeps_the_start_of_the_collection(monkeypatch, season):
    rows = [_row(100, 2), _row(98, 0), _row(101, 3), _row(99, 1)]

    listed = _source(monkeypatch, rows, season).enumerate(2)

    assert [c.id for c in listed] == ["98", "99"]


def test_a_stated_number_wins_over_the_position():
    rows = [{"id": 5, "collection_order": 0, "episode_number_display": "Episode 2", "title": "B"},
            {"id": 6, "collection_order": 1, "episode_number_display": "Episode 1", "title": "A"}]
    import types
    src = CuriositystreamSource(series="2")
    src._get = types.MethodType(lambda self: {"media": rows}, src)

    assert [c.id for c in src.enumerate(1)] == ["6"]


def test_rows_with_no_number_go_last_by_media_id_as_a_number(monkeypatch):
    rows = [{"id": 100, "title": "x"}, {"id": 99, "title": "y"}, _row(500, 0)]

    assert [c.id for c in _source(monkeypatch, rows).enumerate(3)] == ["500", "99", "100"]
