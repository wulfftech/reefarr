"""A DRM key in a format's own playlist marks the video DRM-protected.

yt-dlp judges DRM from a stream's master playlist. 10's master playlist names
no key; its media playlists do, and its extractor hands each one on as the
format's `hls_media_playlist_data`. A media playlist with SAMPLE-AES or a
Widevine, FairPlay or PlayReady key format would go to ffmpeg rather than be
refused, so the probe reads those key lines itself (sources.base.declares_drm)
and matcher.confirm refuses the video ("DRM") as it refuses any other. What the
operator's probe found on 2026-10-08 (AES-128 with no key format, ad segments
NONE) is not DRM and still plays.
"""

from __future__ import annotations

import pytest
from helpers import candidate, episode

import reefarr.sources.base as base
from reefarr import matcher

AES = '#EXT-X-KEY:METHOD=AES-128,URI="https://example.invalid/k-5000000.key"'
PLAYLIST = "#EXTM3U\n#EXT-X-TARGETDURATION:6\n{key}\n#EXTINF:6.0,\nseg-1.ts\n#EXT-X-KEY:METHOD=NONE\n#EXTINF:6.0,\nad-1.ts\n"


def _info(*keys, **fmt):
    return {"id": "tpv260929esktm", "formats": [
        {"format_id": f"f{n}", "protocol": "m3u8_native", "hls_media_playlist_data": PLAYLIST.format(key=k), **fmt}
        for n, k in enumerate(keys)]}


@pytest.mark.parametrize("key", [
    AES,
    "#EXT-X-KEY:METHOD=NONE",
    '#EXT-X-KEY:METHOD=AES-128,URI="k.key",KEYFORMAT="identity"',
    '#EXT-X-KEY:METHOD=AES-128,URI="k.key",IV=0x1,KEYFORMAT=identity',
    '#EXT-X-KEY:IV=0x1,URI="k.key",METHOD=AES-128',
    '#EXT-X-KEY:METHOD="AES-128",URI="k.key"',
    '#EXT-X-KEY:METHOD=AES-128 ,URI="k.key"',
    '#EXT-X-KEY:METHOD=AES-128,URI="https://example.invalid/k?method=fetch&keyformat=raw"',
    '#EXT-X-KEY:METHOD=AES-128,URI="k.key",KEYFORMATVERSIONS="1"',
])
def test_hls_s_own_encryption_is_not_drm(key):
    assert base.declares_drm(_info(key)) is False


@pytest.mark.parametrize("key", [
    '#EXT-X-KEY:METHOD=SAMPLE-AES,URI="skd://x",KEYFORMAT="com.apple.streamingkeydelivery"',
    '#EXT-X-KEY:METHOD=SAMPLE-AES,URI="k.key"',
    '#EXT-X-KEY:METHOD=SAMPLE-AES-CTR,URI="data:x",KEYFORMAT="urn:uuid:edef8ba9-79d6-4ace-a3c8-27dcd51d21ed"',
    '#EXT-X-KEY:METHOD=AES-128,URI="k.key",KEYFORMAT="com.microsoft.playready"',
    '#EXT-X-SESSION-KEY:METHOD=SAMPLE-AES,URI="skd://x"',
    '#ext-x-key:method=sample-aes,uri="k"',
    '  #EXT-X-KEY:METHOD=SAMPLE-AES,URI="k"',
    '#EXT-X-KEY:METHOD=AES-128,URI="skd://fairplay-key"',
    '#EXT-X-FAXS-CM:URI="faxs.cm"',
])
def test_a_drm_key_is_drm(key):
    assert base.declares_drm(_info(key)) is True


@pytest.mark.parametrize("key", ["#EXT-X-KEY:METHOD=NONE", '#EXT-X-KEY:METHOD=AES-128,URI="k",KEYFORMAT="identity"'])
def test_a_playlist_with_crlf_endings_is_read_as_it_is(key):
    doc = PLAYLIST.format(key=key).replace("\n", "\r\n")
    assert base.declares_drm({"formats": [{"hls_media_playlist_data": doc}]}) is False


def test_one_format_with_a_drm_key_marks_the_whole_video():
    assert base.declares_drm(_info(AES, '#EXT-X-KEY:METHOD=SAMPLE-AES,URI="k"')) is True


@pytest.mark.parametrize("info", [
    {}, {"formats": None}, {"formats": 5}, {"formats": [None, 3, {"hls_media_playlist_data": 7}]},
    {"hls_media_playlist_data": "#EXT-X-KEY:METHOD=NONE"},
])
def test_a_probe_of_another_shape_is_yt_dlp_s_to_judge(info):
    assert base.declares_drm(info) is False


def test_the_probe_marks_it_and_confirm_refuses_it(monkeypatch):
    """End to end through probe_or_reason, apply_probe and matcher.confirm,
    with yt-dlp's own verdict saying nothing."""
    drm = _info('#EXT-X-KEY:METHOD=SAMPLE-AES,URI="k"', has_drm=False)

    class YDL:
        def __init__(self, opts):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def extract_info(self, url, download):
            return drm

    monkeypatch.setattr(base, "YoutubeDL", YDL)
    info, reason = base.probe_or_reason("https://10.com.au/x/episodes/season-1/episode-1/tpv260929esktm")
    assert reason is None and info["has_drm"] is True
    cand = base.apply_probe(candidate(source="tenplay", ident="tpv260929esktm"), info)
    assert matcher.confirm(episode(), cand) == "DRM"


def test_what_10_serves_today_plays(monkeypatch):
    clear = _info(AES)

    class YDL:
        def __init__(self, opts):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def extract_info(self, url, download):
            return clear

    monkeypatch.setattr(base, "YoutubeDL", YDL)
    info, _ = base.probe_or_reason("https://10.com.au/x/episodes/season-1/episode-1/tpv260929esktm")
    assert not info.get("has_drm")
