"""A stream that turned DRM'd between the probe and the download is refused at the
download.

DRM is checked at probe time (sources.base.declares_drm on each format's media
playlist, and the video's has_drm), and matcher.confirm refuses such a video. The
download extracts the video again and wasn't checked, so a 10 stream that turned
DRM'd in between would have gone to yt-dlp's downloader, and to ffmpeg for SAMPLE-AES. download() hands yt-dlp a match_filter that refuses it,
set after config.yml's options so none replaces it. It only refuses; nothing here
works around DRM.
"""

from __future__ import annotations

import logging
import types

import pytest

from helpers import candidate

from reefarr import downloader

_CFG = types.SimpleNamespace(ytdl_format="bv*+ba/b", ytdl_merge_format="mkv", ytdl_extra_opts={})
KEYED = "#EXTM3U\n#EXT-X-KEY:METHOD=SAMPLE-AES,URI=\"skd://x\",KEYFORMAT=\"com.apple.streamingkeydelivery\"\n"


def _filtering(ydl, monkeypatch):
    """The fake yt-dlp, made to ask the match_filter as yt-dlp does: on the extracted
    info, and skipping the download when it answers a reason."""
    def extract_info(self, url, download=False):
        type(self).calls.append((url, download))
        info = type(self).queue.pop(0) if type(self).queue else {}
        reason = self.opts["match_filter"](info, incomplete=False)
        return info if reason is None else {**info, "requested_downloads": []}
    monkeypatch.setattr(ydl, "extract_info", extract_info)


@pytest.mark.parametrize("info", [
    {"has_drm": True},
    {"formats": [{"format_id": "hls-1", "hls_media_playlist_data": KEYED}]},
])
def test_a_drmd_stream_is_refused_and_said_so(tmp_path, ydl, monkeypatch, caplog, info):
    _filtering(ydl, monkeypatch)
    ydl.queue.append(info)
    (tmp_path / ".tvg-tenplay-tpv1.mkv").write_bytes(b"m")   # what a download would leave

    with caplog.at_level(logging.ERROR, logger=downloader.log.name):
        result = downloader.download(candidate(source="tenplay", ident="tpv1"), tmp_path, "Show - S01E01", _CFG)

    assert result is None
    assert "DRM-protected, and it is refused" in caplog.text


def test_a_clear_stream_downloads_as_before(tmp_path, ydl, monkeypatch):
    _filtering(ydl, monkeypatch)
    ydl.queue.append({"formats": [{"format_id": "hls-1", "hls_media_playlist_data": "#EXTM3U\n"}]})
    (tmp_path / ".tvg-tenplay-tpv1.mkv").write_bytes(b"m")

    result = downloader.download(candidate(source="tenplay", ident="tpv1"), tmp_path, "Show - S01E01", _CFG)

    assert result == tmp_path / "Show - S01E01.mkv"


def test_no_option_in_config_yml_replaces_the_filter(tmp_path, ydl):
    cfg = types.SimpleNamespace(ytdl_format="b", ytdl_merge_format="mkv",
                                ytdl_extra_opts={"match_filter": lambda info, **k: None})
    ydl.queue.append({})
    downloader.download(candidate(source="youtube", ident="v1"), tmp_path, "S", cfg)

    assert ydl.opts_seen[-1]["match_filter"]({"has_drm": True}, incomplete=False) == "DRM-protected: refused"
