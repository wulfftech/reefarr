"""tools/measure_tenplay_halves.py: the counts that go to the operator before split_at_break is on.

The tool lists a 10 show as the source does with the switch on, probes each
two-story half-hour once, and says what halves.middle_break would do with it.
Here the listing is the 2026-10-08 recording of The Loud House and the probe a
stand-in that hands back playlists in the shapes measured on 2026-11-04.
"""

from __future__ import annotations

import importlib.util
import io
import sys
import types
from pathlib import Path

from test_tenplay_ad_breaks import COME_SALE_AWAY, SHORTER
from test_tenplay_segments_pinned import _replayed

_PATH = Path(__file__).resolve().parent.parent / "tools" / "measure_tenplay_halves.py"
_spec = importlib.util.spec_from_file_location("measure_tenplay_halves", _PATH)
tool = importlib.util.module_from_spec(_spec)
sys.modules["measure_tenplay_halves"] = tool
_spec.loader.exec_module(tool)

_CFG = types.SimpleNamespace(dns_fallback=[], credentials_file=None, provider=lambda name: types.SimpleNamespace(ytdl={}))
NO_BREAK = "#EXTM3U\n" + "#EXTINF:6.0,\ns.ts\n" * 200


def _run(monkeypatch, playlists, *argv):
    monkeypatch.setattr(tool, "TenplaySource", lambda slug, **kw: _replayed("the_loud_house", **kw))
    asked = []

    def probe(url, opts):
        asked.append(url)
        doc = playlists[(len(asked) - 1) % len(playlists)]
        return ({"hls_media_playlist_data": doc}, None) if doc else (None, "HTTP Error 403: Forbidden")
    out = io.StringIO()
    code = tool.main(["the-loud-house", *argv], out, config=_CFG, probe=probe, sleep=lambda s: None)
    return code, out.getvalue(), asked


def test_each_two_story_half_hour_is_probed_once_and_counted(monkeypatch):
    code, said, asked = _run(monkeypatch, [COME_SALE_AWAY, SHORTER, NO_BREAK, None])
    assert code == 0
    # 58 half-hours of two stories in the recording, each asked once
    assert len(asked) == len(set(asked)) == 58
    assert "the-loud-house: 58 half-hours of two stories measured, 14 probes failed" in said
    assert "  cut: 30 (the break within 5% of the middle, every other further than 15%)" in said
    assert "  kept whole: 14, its stream has no ad break in it" in said
    assert "  runtimes of the cut ones: 21:36 to 22:30" in said
    assert "  the cut break from the middle: 0.0 to 1.0 s" in said
    assert "  the nearest other break to the middle: 296 s" in said
    assert "probe failed: HTTP Error 403: Forbidden" in said


def test_it_asks_with_the_loops_dns_fallback(monkeypatch):
    """Where a DNS blocks ads, the ad host 10's playlists come through is blocked: without this every probe
    failed and the counts were empty."""
    used = []
    monkeypatch.setattr(tool.dnsfallback, "use", lambda hosts: used.append(hosts))
    monkeypatch.setattr(_CFG, "dns_fallback", ["ads.example.test"])
    _run(monkeypatch, [COME_SALE_AWAY], "--limit", "1")
    assert used == [["ads.example.test"]]


def test_specials_are_measured_too_and_never_counted_as_cut(monkeypatch):
    _code, said, asked = _run(monkeypatch, [COME_SALE_AWAY], "--specials")
    assert len(asked) == 62
    assert said.count("one story, never cut (cut at its middle ad break, 11:16 of 22:30)") == 4
    assert "  cut: 58 " in said


def test_a_limit_measures_the_newest_only(monkeypatch):
    _code, said, asked = _run(monkeypatch, [COME_SALE_AWAY], "--limit", "3")
    assert len(asked) == 3 and "3 half-hours of two stories measured" in said
