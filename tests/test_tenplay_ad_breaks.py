"""Where a 10 stream's ad breaks were, read off its media playlist.

10's streams are stitched by Google DAI. yt-dlp's 10play extractor fetches each
media playlist and takes the ad segments out (TenPlayIE._filter_ads_from_m3u8:
every googlevideo address, and the line before it), and hands what is left on
as the format's `hls_media_playlist_data`. The #EXT-X-DISCONTINUITY tags either
side of each pod stay, so a run of them with no segment between is where an ad
break was, and the programme's own segment lengths before it say where.

The playlists here are made the way DAI serves them and then filtered the way
the extractor does, in the shapes measured on 2026-11-04 across The Loud House's
60 half-hours: two runtime classes, 1290-1296 s with the middle break at 648 s
and 1345-1350 s with it at 676 s, each with one more break well away from the
middle, and a pre-roll.
"""

from __future__ import annotations

import pytest

from reefarr.sources.base import AdBreaks, ad_breaks, playlist_breaks

AES = '#EXT-X-KEY:METHOD=AES-128,URI="https://example.invalid/k-5000000.key"'


def served(*parts) -> str:
    """A media playlist as DAI serves one: ("show", [seconds...]) is programme
    and ("ads", [seconds...]) an ad pod, each pod between discontinuities."""
    lines = ["#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-TARGETDURATION:6", "#EXT-X-MEDIA-SEQUENCE:0",
             "#EXT-X-PLAYLIST-TYPE:VOD"]
    n = 0
    for place, (kind, lengths) in enumerate(parts):
        if kind == "ads":
            if place:
                lines.append("#EXT-X-DISCONTINUITY")
            lines.append("#EXT-X-KEY:METHOD=NONE")
            for secs in lengths:
                lines += [f"#EXTINF:{secs:.3f},", f"https://redirector.googlevideo.com/videoplayback/id/ad{n}/seg.ts"]
                n += 1
            if place < len(parts) - 1:
                lines += ["#EXT-X-DISCONTINUITY", AES]
        else:
            if not place:
                lines.append(AES)
            for secs in lengths:
                lines += [f"#EXTINF:{secs:.3f},", f"https://dai.google.com/linear/hls/pa/stream/x/seg-{n}.ts"]
                n += 1
    lines.append("#EXT-X-ENDLIST")
    return "\n".join(lines)


def filtered(doc: str) -> str:
    """TenPlayIE._filter_ads_from_m3u8, as yt-dlp 2026.08.19 has it."""
    out: list[str] = []
    for line in doc.splitlines():
        if line.startswith("https://redirector.googlevideo.com/"):
            out.pop()
            continue
        out.append(line)
    return "\n".join(out)


POD = ("ads", [15.0, 15.0, 30.0])

# "Girl Guru / Come Sale Away": 1350 s, the middle break at 676 s (Girl Guru's
# iris-out at 674, Come Sale Away's title card at 676), the other at 1000 s
COME_SALE_AWAY = filtered(served(
    ("ads", [15.0, 15.0]),
    ("show", [6.0] * 112 + [4.0]),
    POD,
    ("show", [6.0] * 54),
    POD,
    ("show", [6.0] * 58 + [2.0]),
))
# the other class: 1296 s, the middle break at 648 s and the other before it
SHORTER = filtered(served(
    ("ads", [30.0]),
    ("show", [6.0] * 58 + [4.0]),
    POD,
    ("show", [6.0] * 49 + [2.0]),
    POD,
    ("show", [6.0] * 108),
    ("ads", [30.0]),
))


def test_the_ad_segments_are_gone_and_the_discontinuities_stay():
    # what the extractor hands on: the premise of everything below
    assert "googlevideo" not in COME_SALE_AWAY
    # one after the pre-roll, two around each of the two pods inside
    assert COME_SALE_AWAY.count("#EXT-X-DISCONTINUITY") == 5


def test_a_half_hour_in_the_longer_class():
    assert playlist_breaks(COME_SALE_AWAY) == AdBreaks(at=(676.0, 1000.0), length=1350.0)


def test_a_half_hour_in_the_shorter_class_with_a_post_roll():
    assert playlist_breaks(SHORTER) == AdBreaks(at=(352.0, 648.0), length=1296.0)


def test_a_pre_roll_and_a_post_roll_are_not_inside_the_programme():
    doc = filtered(served(("ads", [30.0]), ("show", [6.0] * 10), ("ads", [30.0])))
    assert playlist_breaks(doc) == AdBreaks(at=(), length=60.0)


def test_a_stream_with_no_ads_has_no_breaks():
    assert playlist_breaks(filtered(served(("show", [6.0] * 10)))) == AdBreaks(at=(), length=60.0)


def test_a_run_of_discontinuities_is_one_break():
    doc = "\n".join(["#EXTM3U", "#EXTINF:6.0,", "a.ts", "#EXT-X-DISCONTINUITY", "#EXT-X-DISCONTINUITY",
                     "#EXT-X-KEY:METHOD=NONE", "#EXT-X-DISCONTINUITY", "#EXTINF:6.0,", "b.ts"])
    assert playlist_breaks(doc) == AdBreaks(at=(6.0,), length=12.0)


def test_the_discontinuity_sequence_tag_is_not_a_break():
    doc = "\n".join(["#EXTM3U", "#EXTINF:6.0,", "a.ts", "#EXT-X-DISCONTINUITY-SEQUENCE:3", "#EXTINF:6.0,", "b.ts"])
    assert playlist_breaks(doc) == AdBreaks(at=(), length=12.0)


def test_lengths_with_a_title_and_fractions_add_up():
    doc = "\n".join(["#EXTM3U", "#EXTINF:6.006,Part one", "a.ts", "#EXTINF:6.006,", "b.ts",
                     "#EXT-X-DISCONTINUITY", "#EXTINF:6.006", "c.ts"])
    assert playlist_breaks(doc) == AdBreaks(at=(12.012,), length=18.018)


def test_crlf_endings_are_read_as_they_are():
    assert playlist_breaks(COME_SALE_AWAY.replace("\n", "\r\n")) == playlist_breaks(COME_SALE_AWAY)


@pytest.mark.parametrize("doc", [
    "",
    "#EXTM3U\n#EXT-X-ENDLIST",
    # a segment with no length in front of it: the playlist can't be measured
    "#EXTM3U\n#EXTINF:6.0,\na.ts\nb.ts",
    "#EXTM3U\n#EXTINF:six,\na.ts",
    "#EXTM3U\n#EXTINF:-6.0,\na.ts",
    "#EXTM3U\n#EXTINF:nan,\na.ts",
    "#EXTM3U\n#EXTINF:inf,\na.ts",
])
def test_a_playlist_this_cannot_measure_is_none(doc):
    assert playlist_breaks(doc) is None


def test_the_chosen_format_s_playlist_comes_first():
    # extract_info copies the chosen format's fields onto the video's own
    info = {"hls_media_playlist_data": COME_SALE_AWAY,
            "formats": [{"hls_media_playlist_data": SHORTER}]}
    assert ad_breaks(info).at == (676.0, 1000.0)


def test_without_one_the_first_format_that_has_a_playlist():
    info = {"formats": [None, {"format_id": "x"}, {"hls_media_playlist_data": 7},
                        {"hls_media_playlist_data": "#EXTM3U"}, {"hls_media_playlist_data": SHORTER},
                        {"hls_media_playlist_data": COME_SALE_AWAY}]}
    assert ad_breaks(info).at == (352.0, 648.0)


@pytest.mark.parametrize("info", [
    None, "x", {}, {"formats": None}, {"formats": 5}, {"formats": [None, 3]},
    {"hls_media_playlist_data": None}, {"formats": [{"hls_media_playlist_data": ""}]},
])
def test_a_video_with_no_playlist_has_no_breaks_to_say(info):
    assert ad_breaks(info) is None
