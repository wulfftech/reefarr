"""The recon lookups take turns by platform, so one platform's backlog can't use up
the budget before the next platform gets a single lookup.

manage.resolve walked arrivals, then the second-source candidates, then `absent`,
each in scan order, which is platform order (manage.platforms). An iview backlog of
a few hundred unresolved rows would have spent the whole budget every scan before
CuriosityStream's first row was looked at. Within each of
those groups the platforms now alternate, each keeping its own order, and the
groups still come in that order.
"""

from __future__ import annotations

from reefarr import catalogues, manage

from test_manage import _Sonarr, cfg_for, row_for


def _looked_up(monkeypatch):
    asked = []

    def detail(platform, key, timeout=30):
        asked.append(f"{platform}:{key}")
        return {"title": key, "kind": "series", "episode_count": 1}
    monkeypatch.setattr(catalogues, "detail", detail)
    return asked


def test_a_backlog_on_one_platform_leaves_turns_for_the_next(tmp_path, monkeypatch):
    asked = _looked_up(monkeypatch)
    report = {"arrivals": [], "candidates": [],
              "absent": [row_for(f"iv-{i}", f"Iview {i}", exact=False) for i in range(10)]
              + [row_for(f"cs-{i}", f"CS {i}", platform="curiositystream", exact=False) for i in range(3)]}

    manage.resolve(cfg_for(tmp_path), _Sonarr(), report, budget=4)

    assert asked == ["iview:iv-0", "curiositystream:cs-0", "iview:iv-1", "curiositystream:cs-1"]


def test_arrivals_still_come_before_everything_else(tmp_path, monkeypatch):
    asked = _looked_up(monkeypatch)
    report = {"arrivals": [row_for("new", "New", exact=False), row_for("newer", "Newer", exact=False)],
              "candidates": [row_for("cand", "Cand", platform="curiositystream", exact=False)],
              "absent": [row_for("old", "Old", platform="curiositystream", exact=False)]}

    manage.resolve(cfg_for(tmp_path), _Sonarr(), report, budget=-1)

    # turns are taken inside a group: a candidate never goes ahead of an arrival
    assert asked == ["iview:new", "iview:newer", "curiositystream:cand", "curiositystream:old"]


def test_taking_turns_keeps_each_platforms_order_and_every_row():
    rows = [{"platform": p, "key": k} for p, k in
            (("a", 1), ("a", 2), ("a", 3), ("b", 1), ("c", 1), ("c", 2))]

    assert [(r["platform"], r["key"]) for r in manage._taking_turns(rows)] == [
        ("a", 1), ("b", 1), ("c", 1), ("a", 2), ("c", 2), ("a", 3)]
    assert manage._taking_turns([]) == []
