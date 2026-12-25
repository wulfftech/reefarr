"""A video yt-dlp calls DRM protected says so, instead of "probe failed".

iview and CuriosityStream have yt-dlp say it outright: every format of a fully
DRM'd video is dropped and the extractor raises "This video is DRM protected".
That is a failed probe, and the runner recorded it as one: the episode read
`failed`, `probe failed`, and then `no-match` while the probe cache remembered
it for a week. An operator who reads "probe failed" goes looking for a broken
extractor, for a video that was refused on purpose. Only a video yt-dlp merely
flags as maybe DRM'd reached matcher.confirm's "DRM".

This is about what the run SAYS, and every test here that reads the cache also
pins that nothing else moved: the row is still `failed`, the failure is still
negative-cached, the video is still never matched or downloaded. Nothing in it
asks yt-dlp for a format it withheld. What is pinned:

* _fulfil (a free match, probed there) and pass 2 (a date match) both say DRM
* the reason is kept in the probe cache, so the next run still says it, and only
  a DRM one is: any other failure's text never reaches the file
* "DRM protected" is said only for the sentence yt-dlp raises, not for a geo-block
  or a negation that happens to end in the same words
* an ordinary failure still says probe failed, including one that mentions the
  word DRM without being one
* a cache file from before reasons were kept loads, and its failures read probe failed
* a hand-edited reason is display only: bounded, never trusted, never a crash
"""

from __future__ import annotations

import datetime as dt
import json
import logging

import pytest
from helpers import candidate, episode
from test_probecache import make_runner, youtube_spec

from reefarr.probecache import ProbeCache, cache_key, clean_reason
from reefarr.runner import Plan
from reefarr.sources import base
from reefarr.sources.base import Source, says_drm
from yt_dlp.utils import DownloadError

KEY = cache_key("youtube", "vid1")
DRM = "ERROR: [iview] NC2607H023S00: This video is DRM protected"
PRIVATE = "ERROR: [youtube] vid1: Private video. Sign in if you've been granted access to this video"
# mentions the word without being it: a licence server refusing a download
IN_PASSING = "ERROR: [youtube] vid1: HTTP Error 403: the DRM licence server refused the request"

NEAR = "Socialist States of America? (full episode)"


class _Ydl:
    """yt-dlp for this file: a listing when asked for one, and for a probe,
    whatever error the test set. `probes` is every URL it was asked to probe."""

    error: str = DRM
    entries: list = []
    probes: list = []

    def __init__(self, opts):
        self.opts = opts

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, url, download=False):
        if self.opts.get("extract_flat"):
            return {"entries": type(self).entries}
        type(self).probes.append(url)
        raise DownloadError(type(self).error)


@pytest.fixture
def yt(monkeypatch):
    _Ydl.error, _Ydl.entries, _Ydl.probes = DRM, [], []
    monkeypatch.setattr(base, "YoutubeDL", _Ydl)
    yield _Ydl
    _Ydl.error, _Ydl.entries, _Ydl.probes = DRM, [], []


def unprobed(**kw):
    return candidate(source="youtube", ident="vid1", air=None, resolved=False, **kw)


def fulfil(runner, cand=None):
    ep = episode(air="2026-08-17")
    cand = cand or unprobed()
    return runner._fulfil(youtube_spec(), "Test Show", ep,
                          Plan(assignments={ep.id: (cand, "title-exact")}, listed=1))


# ── _fulfil ──────────────────────────────────────────────────────────────────


def test_a_drm_protected_video_is_reported_as_drm_by_fulfil(tmp_path, yt):
    result = fulfil(make_runner(tmp_path))

    assert result.status == "failed"
    assert result.detail == "DRM protected"


def test_it_is_still_refused_and_negative_cached_exactly_as_before(tmp_path, yt):
    runner = make_runner(tmp_path)

    fulfil(runner)

    entry = runner.cache.lookup(KEY, retry_days=7)
    assert entry["failed"] is True
    assert "has_drm" not in entry  # a failure, not a video with a flag on it
    assert yt.probes == ["https://example.invalid/vid1"]


def test_the_next_run_still_says_drm_from_the_cache_and_asks_nobody(tmp_path, yt):
    first = make_runner(tmp_path)
    fulfil(first)
    first.cache.save()

    second = make_runner(tmp_path)
    result = fulfil(second)

    assert result.status == "failed"
    assert result.detail == "DRM protected (cached)"
    assert len(yt.probes) == 1  # the first run's; the second one never asked


def test_an_ordinary_failure_still_says_probe_failed(tmp_path, yt):
    yt.error = PRIVATE
    runner = make_runner(tmp_path)

    first = fulfil(runner)
    second = fulfil(runner)

    assert first.status == "failed"
    assert first.detail.startswith('probe failed: the default client said "Private video')
    assert (second.status, second.detail) == ("failed", "probe failed (cached): asked the default client")


def test_a_failure_that_only_mentions_drm_is_not_called_drm(tmp_path, yt):
    yt.error = IN_PASSING
    runner = make_runner(tmp_path)

    assert fulfil(runner).detail.startswith("probe failed: the default client said ")
    assert fulfil(runner).detail == "probe failed (cached): asked the default client"


# ── pass 2 ───────────────────────────────────────────────────────────────────


def listed():
    return {"id": "vid1", "title": NEAR, "url": "https://example.invalid/vid1"}


def test_pass_2_says_drm_in_the_log_and_remembers_it(tmp_path, yt, caplog):
    yt.entries = [listed()]
    runner = make_runner(tmp_path)
    ep = episode(air="2026-08-17")

    with caplog.at_level(logging.INFO, logger="reefarr.runner"):
        plan = runner._plan(youtube_spec(), [ep])

    assert "DRM protected, refused" in caplog.text
    assert plan.assignments == {}  # refused, as any failed probe is
    assert runner.cache.lookup(KEY, retry_days=7)["failed"] is True
    assert says_drm(runner.cache.reason(runner.cache.lookup(KEY, retry_days=7)))


def test_the_next_scan_counts_the_dead_ones_it_knows_were_drm(tmp_path, yt, caplog):
    yt.entries = [listed()]
    first = make_runner(tmp_path)
    first._plan(youtube_spec(), [episode(air="2026-08-17")])
    first.cache.save()

    second = make_runner(tmp_path)
    with caplog.at_level(logging.INFO, logger="reefarr.runner"):
        second._plan(youtube_spec(), [episode(air="2026-08-17")])

    assert "1 known-dead (1 DRM protected)" in caplog.text
    assert second.probes_used == 0


def test_pass_2_says_nothing_of_drm_for_an_ordinary_failure(tmp_path, yt, caplog):
    yt.error = PRIVATE
    yt.entries = [listed()]
    runner = make_runner(tmp_path)

    with caplog.at_level(logging.INFO, logger="reefarr.runner"):
        runner._plan(youtube_spec(), [episode(air="2026-08-17")])
        runner.cache.save()
        again = make_runner(tmp_path)
        again._plan(youtube_spec(), [episode(air="2026-08-17")])

    assert "DRM" not in caplog.text.replace("known-dead", "")
    assert "1 known-dead" in caplog.text


# ── the reason, kept and not trusted ─────────────────────────────────────────


def test_resolve_leaves_what_yt_dlp_said_on_the_candidate_and_only_on_failure(tmp_path, yt, monkeypatch):
    source = Source.__new__(Source)
    source.ytdl_opts = {}
    cand = unprobed()

    assert source.resolve(cand) is None
    assert says_drm(cand.probe_failure)

    ok = unprobed()
    monkeypatch.setattr(base, "probe_or_reason", lambda url, extra=None: ({"duration": 60}, None))
    assert source.resolve(ok) is ok
    assert ok.probe_failure is None


def test_a_cache_written_before_reasons_were_kept_still_loads(tmp_path):
    path = tmp_path / "probe-cache.json"
    today = dt.date.today().isoformat()
    path.write_text(json.dumps({
        KEY: {"failed": True, "probed": today},
        "youtube:ok": {"air_date": "2026-08-17", "duration": 1800, "height": 720, "vcodec": "h264",
                       "acodec": "aac", "has_drm": False, "probed": today},
    }), encoding="utf-8")
    cache = ProbeCache(path)

    entry = cache.lookup(KEY, retry_days=7)

    assert entry["failed"] is True
    assert cache.reason(entry) is None
    assert cache.lookup("youtube:ok", retry_days=7)["duration"] == 1800
    runner = make_runner(tmp_path)
    runner.cache = cache
    assert fulfil(runner).detail == "probe failed (cached): asked the default client"


def test_a_reason_survives_a_save_and_a_load(tmp_path):
    path = tmp_path / "probe-cache.json"
    cache = ProbeCache(path)
    cache.record_failure(KEY, "This video is DRM protected")
    cache.save()

    entry = ProbeCache(path).lookup(KEY, retry_days=7)

    assert ProbeCache.reason(entry) == "This video is DRM protected"


@pytest.mark.parametrize("garbled", [
    123, 1.5, True, None, ["This video is DRM protected"], {"a": "DRM protected"}, "", "   \n\t ",
])
def test_a_reason_that_is_not_text_is_absent_and_harmless(tmp_path, garbled):
    path = tmp_path / "probe-cache.json"
    path.write_text(json.dumps({KEY: {"failed": True, "probed": dt.date.today().isoformat(),
                                      "reason": garbled}}), encoding="utf-8")
    runner = make_runner(tmp_path)

    entry = runner.cache.lookup(KEY, retry_days=7)

    assert entry["failed"] is True  # still refused, whatever the reason says
    assert ProbeCache.reason(entry) is None
    assert fulfil(runner).detail == "probe failed (cached): asked the default client"


def test_recording_a_reason_that_is_not_text_writes_none(tmp_path):
    cache = ProbeCache(tmp_path / "probe-cache.json")

    cache.record_failure(KEY, ["DRM protected"])

    assert "reason" not in cache.lookup(KEY, retry_days=7)


def test_a_huge_or_multiline_reason_is_bounded_to_one_line(tmp_path):
    forged = "This video is DRM protected\nINFO fake log line " + "x" * 5000
    cache = ProbeCache(tmp_path / "probe-cache.json")
    cache.record_failure(KEY, forged)
    entry = cache.lookup(KEY, retry_days=7)

    for reason in (ProbeCache.reason(entry), clean_reason(forged)):
        assert "\n" not in reason
        assert len(reason) <= 300  # the ellipsis is one of the 300
    assert len(json.dumps(entry)) < 1000
    # and read back from a hand-edited file it is cut again, not passed along
    entry["reason"] = forged
    assert len(ProbeCache.reason(entry)) <= 300


def test_a_hand_edited_reason_is_display_only(tmp_path, yt):
    """Writing "DRM protected" into a failed entry changes the words and nothing
    else: it is not a has_drm flag, the entry was already a failure, and it is
    not retried any sooner or any later."""
    path = tmp_path / "probe-cache.json"
    path.write_text(json.dumps({KEY: {"failed": True, "probed": dt.date.today().isoformat(),
                                      "reason": "This video is DRM protected"}}), encoding="utf-8")
    runner = make_runner(tmp_path)

    result = fulfil(runner)

    assert (result.status, result.detail) == ("failed", "DRM protected (cached)")
    assert yt.probes == []
    assert "has_drm" not in runner.cache.lookup(KEY, retry_days=7)


def test_only_a_drm_reason_is_written_to_the_cache_file(tmp_path):
    """The reason is only ever read for whether it says DRM. Any other failure's
    text is free-form yt-dlp output, and could carry a signed URL or a token
    nothing here knows to redact: it does not go on disk."""
    path = tmp_path / "probe-cache.json"
    secret = "ERROR: [youtube] vid1: Unable to download https://cdn.invalid/v?sig=SECRETTOKEN123"
    cache = ProbeCache(path)
    cache.record_failure(KEY, secret)
    cache.record_failure(cache_key("youtube", "vid2"), DRM)
    cache.save()

    assert "SECRETTOKEN123" not in path.read_text(encoding="utf-8")
    entry = ProbeCache(path).lookup(KEY, retry_days=7)
    assert entry["failed"] is True  # still remembered as a failure
    assert "reason" not in entry
    assert says_drm(ProbeCache.reason(ProbeCache(path).lookup(cache_key("youtube", "vid2"), retry_days=7)))


def test_a_geo_block_that_mentions_drm_is_not_written_or_said_as_drm(tmp_path, yt, caplog):
    yt.error = "This video is either unavailable in your region or is DRM protected"
    yt.entries = [listed()]
    runner = make_runner(tmp_path)

    with caplog.at_level(logging.INFO, logger="reefarr.runner"):
        runner._plan(youtube_spec(), [episode(air="2026-08-17")])

    assert "DRM protected, refused" not in caplog.text  # the probe warning quotes yt-dlp; ours is what is pinned
    assert "reason" not in runner.cache.lookup(KEY, retry_days=7)
    assert fulfil(runner).detail == "probe failed (cached): asked the default client"


def test_a_non_dict_entry_has_no_reason():
    assert ProbeCache.reason("DRM protected") is None
    assert ProbeCache.reason(None) is None
    assert ProbeCache.reason(["reason"]) is None


# ── what counts as DRM ───────────────────────────────────────────────────────


@pytest.mark.parametrize("reason", [
    "This video is DRM protected",
    "This video is DRM protected.",
    "this video is drm protected",
    "This video is DRM-protected",
    "ERROR: [curiositystream] 1000: This video is DRM protected",
    "ERROR: [iview] NC2607H023S00: This video is DRM protected; Use --list-formats to see them",
])
def test_what_yt_dlp_says_for_drm_is_drm(reason):
    assert says_drm(reason) is True


@pytest.mark.parametrize("reason", [
    "Private video. Sign in if you've been granted access to this video",
    "Requested format is not available. Use --list-formats for a list of available formats",
    "HTTP Error 403: the DRM licence server refused the request",
    # each of these is a real yt-dlp string that ends in, or holds, the same words
    # (polsatgo's geo-block; unsupported.py's KnownDRMIE negation; radiocanada's
    # guess) and none of them says the video IS DRM protected
    "This video is either unavailable in your region or is DRM protected",
    "The requested site is known to use DRM protection. Common video streaming services include "
    "Netflix. Do not open an issue unless you have evidence that the video is not DRM protected",
    "This video is probably DRM protected.",
    "Video is not DRM protected but is geo-blocked",
    "non-DRM protected fallback failed",
    "Requested format is not available; the DRM protected ones were dropped",
    "Video unavailable",
    "",
    None,
    123,
    ["This video is DRM protected"],
])
def test_an_ordinary_failure_is_not_drm(reason):
    assert says_drm(reason) is False

