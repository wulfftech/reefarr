"""The series form's playback check probes two videos, never one video twice.

10 lists a half-hour of segments as a candidate for each, at one address. On
The Loud House's recorded listing the newest card is two segments, so the
save's two probes both went to .../the-loud-house-s5-ep-23/tpv231025mzisg, and
that one video's own failure would have read as the source not playing.
"""

from __future__ import annotations

import json
from pathlib import Path

from helpers import candidate

from reefarr import playability
from reefarr.sources.tenplay import TenplaySource

FIXTURE = Path(__file__).parent / "fixtures" / "tenplay_the_loud_house_2026_10_08.json"


def test_two_segments_of_one_half_hour_are_one_video():
    fx = json.loads(FIXTURE.read_text(encoding="utf-8"))
    src = TenplaySource(fx["show"])
    src._get = lambda path, params=None, text=False: next(
        r["body"] for r in fx["responses"] if (r["path"], r["params"], r["text"]) == (path, params, text))
    listed = src.enumerate(40)
    assert listed[0].url == listed[1].url, "the newest card is two segments, or this proves nothing"

    chosen = playability.choose(listed, scoped=True)

    assert len(chosen) == 2
    assert chosen[0].url != chosen[1].url
    assert chosen[0].id == listed[0].id


def test_videos_each_at_their_own_address_are_as_they_were():
    listed = [candidate(source="iview", ident=f"v{n}", duration=1800) for n in range(3)]
    assert [c.id for c in playability.choose(listed, scoped=True)] == ["v0", "v1"]
