"""A probe-cache success with no day it was probed is no probe.

record_success dates every success, and every success in a real cache had its day
(3,015 of them, 2026-10-21). A failure without a day was already refused, because
lookup() ages it by that day. A success without one was kept, and with every field
null it proved nothing for good: hydrate() marked its candidate resolved and lookup()
served it forever, so the probe that would learn the video's date, and its DRM, never
ran. Now it is not a cached probe, and the video is probed again.
"""

from __future__ import annotations

import json

import pytest

from reefarr.probecache import ProbeCache

KEY = "youtube:abc123#0"
FOUND = {"air_date": "2026-01-02", "duration": 1500, "height": 1080, "vcodec": "avc1.640028",
         "acodec": "mp4a.40.2", "has_drm": False}


def _cache(tmp_path, entry) -> ProbeCache:
    path = tmp_path / "probe-cache.json"
    path.write_text(json.dumps({KEY: entry}), encoding="utf-8")
    return ProbeCache(path)


@pytest.mark.parametrize("entry", [
    {"failed": False},
    {},
    {"failed": False, "probed": None},
    dict(FOUND),
    {**FOUND, "probed": "soon"},
    {**FOUND, "probed": 20260102},
])
def test_a_success_with_no_day_it_was_probed_is_probed_again(tmp_path, entry):
    assert _cache(tmp_path, entry).lookup(KEY, retry_days=7) is None


def test_a_success_with_its_day_is_kept_whole(tmp_path):
    entry = _cache(tmp_path, {**FOUND, "probed": "2026-01-02"}).lookup(KEY, retry_days=7)

    assert entry == {**FOUND, "probed": "2026-01-02"}


def test_a_probe_that_learned_nothing_but_happened_is_kept(tmp_path):
    """What record_success writes for a video whose probe found no date, no size and
    no codecs: every field null, and the day. That is an answer."""
    nothing = {name: None for name in FOUND}

    entry = _cache(tmp_path, {**nothing, "probed": "2026-01-02"}).lookup(KEY, retry_days=7)

    assert entry == {**nothing, "probed": "2026-01-02"}
