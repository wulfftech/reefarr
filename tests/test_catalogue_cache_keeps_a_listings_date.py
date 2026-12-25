"""A cached listing keeps the date its source listed, so it matches as a fresh one.

The catalogue cache used to drop air_date and keep date_authoritative. A cached
10 card titled "Thu 08 Oct" came back with no date and its authority, the probe
filled the date in from yt-dlp's upload date, the UTC day before, and that
became the broadcast date: a run served from the cache matched an episode the
fresh run rightly didn't. iview's listed pubDate went the same way, harmlessly,
since its upload date is the same day.
"""

from __future__ import annotations

import datetime as dt
import json

import pytest
from helpers import candidate

from reefarr.cataloguecache import CatalogueCache


def _stored(tmp_path, *cands):
    path = tmp_path / "catalogue-cache.json"
    cache = CatalogueCache(path)
    cache.store("1:tenplay", list(cands), "digest")
    cache.save()
    return path


def test_a_listed_date_and_its_authority_come_back_together(tmp_path):
    card = candidate(source="tenplay", ident="tpv261005ipvcg", air="2026-10-08", date_authoritative=True)
    path = _stored(tmp_path, card)
    [back] = CatalogueCache(path).lookup("1:tenplay", 24, "digest")
    assert back.air_date == dt.date(2026, 10, 8)
    assert back.date_authoritative is True


def test_it_comes_back_in_the_run_that_stored_it_too(tmp_path):
    cache = CatalogueCache(tmp_path / "catalogue-cache.json")
    cache.store("1:tenplay", [candidate(source="tenplay", ident="tpvA", air="2026-10-08")], "digest")
    [back] = cache.lookup("1:tenplay", 24, "digest")
    assert back.air_date == dt.date(2026, 10, 8)


def test_a_listing_with_no_date_comes_back_with_none(tmp_path):
    """A file written before dates were kept, or a source that lists none."""
    path = _stored(tmp_path, candidate(source="youtube", ident="v1", title="T"))
    raw = json.loads(path.read_text(encoding="utf-8"))
    for c in raw["1:tenplay"]["candidates"]:
        c.pop("air_date", None)
    path.write_text(json.dumps(raw), encoding="utf-8")
    [back] = CatalogueCache(path).lookup("1:tenplay", 24, "digest")
    assert back.air_date is None


@pytest.mark.parametrize("value", ["2026-13-01", "20261008", "08/10/2026", "2026-10-08T22:00:00", 20261008, True, [2026, 10, 8],
                                   "２０２６-10-08"])
def test_a_date_that_isnt_one_is_a_listing_that_isnt_either(tmp_path, value):
    """All or nothing, as every other field: the source is listed again."""
    path = _stored(tmp_path, candidate(source="tenplay", ident="tpvA", air="2026-10-08"))
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["1:tenplay"]["candidates"][0]["air_date"] = value
    path.write_text(json.dumps(raw), encoding="utf-8")
    assert CatalogueCache(path).lookup("1:tenplay", 24, "digest") is None
