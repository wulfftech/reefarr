"""The catalogue cache keeps only the slots configured sources have.

A series taken out of config.yml, an entry relabelled, and the numbered slot a
second same-label entry had once the first is gone are never looked up again, and
each was saved back every run for good. Put back, a slot
is listed again once, which is all it would have saved.
"""

from __future__ import annotations

import json
import types

from reefarr.cataloguecache import CatalogueCache, catalogue_key, slots_of
from reefarr.runner import Runner
from reefarr.sources.base import Candidate


def _listing():
    return [Candidate(source="iview", id="NC1", url="https://iview.abc.net.au/video/NC1")]


def _saved(path) -> set[str]:
    return set(json.loads(path.read_text(encoding="utf-8")))


def _series(tvdb_id, *labels):
    return types.SimpleNamespace(tvdb_id=tvdb_id,
                                 sources=[types.SimpleNamespace(label=label) for label in labels])


def test_a_run_keeps_every_configured_slot_and_no_other(tmp_path):
    """Every series config.yml has, not only the one a Run now ran; and of each,
    only the slots its sources have now."""
    path = tmp_path / "catalogue.json"
    cache = CatalogueCache(path)
    for key in (catalogue_key(1, "iview"), catalogue_key(1, "youtube"), catalogue_key(1, "youtube", 2),
                catalogue_key(1, "playlist"),      # relabelled to "channel" since
                catalogue_key(2, "iview"),         # series 2 taken out
                catalogue_key(3, "iview"), catalogue_key(3, "iview", 2),  # its second iview gone
                "not-a-slot"):
        cache.store(key, _listing(), "digest")
    runner = types.SimpleNamespace(catalogue=cache, cfg=types.SimpleNamespace(series=[
        _series(1, "iview", "youtube", "youtube", "channel"), _series(3, "iview")]))

    Runner._save_catalogue(runner)

    assert _saved(path) == {"1:iview", "1:youtube", "1:youtube#2", "3:iview"}


def test_the_slots_are_numbered_as_the_runner_numbers_them():
    assert slots_of([_series(7, "youtube", "iview", "youtube", "youtube")]) == {
        "7:youtube", "7:iview", "7:youtube#2", "7:youtube#3"}
