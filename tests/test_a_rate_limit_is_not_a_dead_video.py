"""An HTTP 429 is the server saying come back later, not the video being dead.

On 2026-10-10 CuriosityStream answered every request with "HTTP Error 429: Too
Many Requests" for a while. The probe of Destination Moon S01E05 got one, the
runner wrote it to the probe cache as a failed video, and the next run counted
it known-dead and left the episode "no source has it", for probe_retry_days.
Neither the runner nor the save form's check read a 429 as a rate limit: both
only knew YouTube's "try again later" and "rate-limited".
"""

from __future__ import annotations

import pytest

from reefarr.probecache import ProbeCache
from reefarr.sources.base import says_try_later

CURIOSITYSTREAM_429 = ("ERROR: [curiositystream] 1669: Unable to download JSON metadata: HTTP Error 429: "
                       "Too Many Requests (caused by <HTTPError 429: Too Many Requests>)")


@pytest.mark.parametrize("reason", [
    CURIOSITYSTREAM_429,
    "HTTP Error 429",
    "too many requests",
    "Video unavailable. This content isn't available, try again later.",
    "The current session has been rate-limited by YouTube for up to an hour.",
])
def test_these_say_come_back_later(reason):
    assert says_try_later(reason)


@pytest.mark.parametrize("reason", [
    "Private video. Sign in if you've been granted access to this video",
    "This video is DRM protected",
    "HTTP Error 404: Not Found",
    "Requested format is not available.",
    "Video 4290 is unavailable",
    None,
    42,
])
def test_these_do_not(reason):
    assert not says_try_later(reason)


def test_a_rate_limited_probe_is_not_written_down(tmp_path):
    cache = ProbeCache(tmp_path / "probe-cache.json")

    cache.record_failure("curiositystream:1669", CURIOSITYSTREAM_429)
    cache.save()

    assert ProbeCache(tmp_path / "probe-cache.json").lookup("curiositystream:1669", retry_days=7) is None


def test_any_other_failure_still_is(tmp_path):
    cache = ProbeCache(tmp_path / "probe-cache.json")

    cache.record_failure("curiositystream:1669", "HTTP Error 404: Not Found")
    cache.save()

    entry = ProbeCache(tmp_path / "probe-cache.json").lookup("curiositystream:1669", retry_days=7)
    assert entry is not None and entry["failed"] is True
