"""One bad candidate in a cached listing is a listing that is not served, at all.

A listing with a video left out of it is a source that does not have that video
until the TTL is up, where a miss is one more listing. So the refusal is the
listing's, and a reader that only dropped the bad candidate would serve the rest
and lose the video the bad one names, for hours, and nothing would say so.

Every other test of a bad candidate has a listing of one, and a reader that
filters empties that too, which the empty-listing rule refuses anyway. Only a
bad candidate with good ones on both sides tells the two readers apart.
"""

from __future__ import annotations

import json
import time

import pytest

from reefarr.cataloguecache import CatalogueCache


def _good(ident: str) -> dict:
    return {"source": "youtube", "id": ident, "url": f"https://y/{ident}", "title": f"Episode {ident}",
            "duration": 600, "episode_hint": 3, "numbering": [1, 3], "date_authoritative": True}


# what each per-candidate refusal in cataloguecache._candidate is for
_BAD = {
    "title-a-number": {**_good("x"), "title": 5},
    "title-a-list": {**_good("x"), "title": ["a"]},
    "duration-a-word": {**_good("x"), "duration": "long"},
    "duration-negative": {**_good("x"), "duration": -1},
    "hint-a-word": {**_good("x"), "episode_hint": "three"},
    "hint-past-the-bound": {**_good("x"), "episode_hint": 10 ** 7},
    "numbering-one-number": {**_good("x"), "numbering": [1]},
    "numbering-a-word": {**_good("x"), "numbering": [1, "three"]},
    "numbering-not-a-list": {**_good("x"), "numbering": "1x3"},
    "flag-a-word": {**_good("x"), "date_authoritative": "yes"},
    "flag-a-number": {**_good("x"), "date_authoritative": 1},
    "url-too-long": {**_good("x"), "url": "u" * 2049},
    "url-empty": {**_good("x"), "url": ""},
    "url-a-number": {**_good("x"), "url": 5},
    "no-id": {k: v for k, v in _good("x").items() if k != "id"},
    "no-source": {k: v for k, v in _good("x").items() if k != "source"},
    "not-a-dict-text": "https://y/x",
    "not-a-dict-number": 7,
    "not-a-dict-null": None,
    "not-a-dict-list": [_good("x")],
}


@pytest.mark.parametrize("bad", list(_BAD.values()), ids=list(_BAD))
def test_a_bad_candidate_among_good_ones_drops_the_whole_listing(tmp_path, bad):
    path = tmp_path / "catalogue.json"
    now = time.time() - 60
    everything = [_good("a"), bad, _good("c")]
    path.write_text(json.dumps({
        "1:bad": {"listed_at": now, "candidates": everything},
        "1:fine": {"listed_at": now, "candidates": [_good("a"), _good("b"), _good("c")]},
    }), encoding="utf-8")

    cache = CatalogueCache(path)

    assert cache.lookup("1:bad", ttl_hours=24) is None
    # the rule is per listing: the file's other listings are read as they were
    assert [c.id for c in cache.lookup("1:fine", ttl_hours=24)] == ["a", "b", "c"]


def test_a_listing_of_good_candidates_is_served_whole_and_in_order(tmp_path):
    """The fixture's own good candidate is one, or the tests above prove nothing."""
    path = tmp_path / "catalogue.json"
    path.write_text(json.dumps({
        "1:fine": {"listed_at": time.time() - 60, "candidates": [_good("a"), _good("b"), _good("c")]}}),
        encoding="utf-8")

    served = CatalogueCache(path).lookup("1:fine", ttl_hours=24)

    assert [(c.id, c.title, c.numbering) for c in served] == [
        ("a", "Episode a", (1, 3)), ("b", "Episode b", (1, 3)), ("c", "Episode c", (1, 3))]
