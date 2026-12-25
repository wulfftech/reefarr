"""YoutubeSource: the bare-channel-URL trap, and what enumerate() keeps.

A channel address with no tab on it lists the channel's *tabs* — "Videos",
"Shorts" — as playlist entries, and enumerate() drops playlist entries on
purpose (a channel search mixes real playlists in, and probing one explodes on
the first private video inside it). Net effect before channel_url() existed:
`url: https://www.youtube.com/@someone` listed zero candidates and every
episode of that series reported "no source has it", which is the one wrong
answer that looks exactly like a right one.
"""

from __future__ import annotations

import pytest

from reefarr.sources.youtube import YoutubeSource, channel_url


# ── channel_url ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("bare, tabbed", [
    ("https://www.youtube.com/@xkcd_whatif", "https://www.youtube.com/@xkcd_whatif/videos"),
    ("https://www.youtube.com/@xkcd_whatif/", "https://www.youtube.com/@xkcd_whatif/videos"),
    ("https://youtube.com/@someone", "https://youtube.com/@someone/videos"),
    ("https://www.youtube.com/channel/UC6IxnFzHofFJ5X2PycSMsww",
     "https://www.youtube.com/channel/UC6IxnFzHofFJ5X2PycSMsww/videos"),
    ("https://www.youtube.com/c/SomeName", "https://www.youtube.com/c/SomeName/videos"),
    ("https://www.youtube.com/user/SomeName", "https://www.youtube.com/user/SomeName/videos"),
])
def test_bare_channel_urls_get_pointed_at_the_videos_tab(bare, tabbed):
    assert channel_url(bare) == tabbed


@pytest.mark.parametrize("url", [
    # already specific — every one of these means something the /videos tab isn't
    "https://www.youtube.com/@xkcd_whatif/videos",
    "https://www.youtube.com/@xkcd_whatif/streams",
    "https://www.youtube.com/@xkcd_whatif/playlists",
    "https://www.youtube.com/@AbcNewsIndepth/search?query=Planet%20America",
    "https://www.youtube.com/playlist?list=PLDTPrMoGHssBulfAaczSuk0f8luCiKYi3",
    "https://www.youtube.com/watch?v=s3oLIDaElaE",
    # not youtube at all, so the /@handle shape means nothing here
    "https://example.invalid/@someone",
])
def test_anything_already_specific_is_left_alone(url):
    assert channel_url(url) == url


def test_source_lists_the_normalised_url(ydl):
    """The correction has to reach the actual request, not just the property."""
    source = YoutubeSource(url="https://www.youtube.com/@xkcd_whatif")
    ydl.queue.append({"entries": []})

    source.enumerate(limit=10)

    assert ydl.calls == [("https://www.youtube.com/@xkcd_whatif/videos", False)]


# ── enumerate ────────────────────────────────────────────────────────────────


def test_enumerate_drops_the_channel_tab_rows_a_bare_url_returns(ydl):
    """What the bare URL actually returns, verbatim from production."""
    ydl.queue.append({"entries": [
        {"id": "UC6IxnFzHofFJ5X2PycSMsww", "_type": "playlist", "title": "xkcd's What If? - Videos"},
        {"id": "UC6IxnFzHofFJ5X2PycSMsww", "_type": "playlist", "title": "xkcd's What If? - Shorts"},
    ]})

    assert YoutubeSource(url="https://www.youtube.com/@x/videos").enumerate(limit=10) == []


def test_enumerate_keeps_real_videos(ydl):
    ydl.queue.append({"entries": [
        {"id": "s3oLIDaElaE", "_type": "url", "ie_key": "Youtube",
         "title": "How long would you survive with no DNA?", "duration": 196},
    ]})

    cands = YoutubeSource(url="https://www.youtube.com/@x/videos").enumerate(limit=10)

    assert len(cands) == 1
    assert cands[0].id == "s3oLIDaElaE"
    assert cands[0].title == "How long would you survive with no DNA?"
    assert cands[0].duration == 196
