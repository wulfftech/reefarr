"""The splitter's turn with smart cuts on: a file measured before them is measured again.

A measurement made before smart cuts has no description of the file's video, so nothing says
whether a smart cut could match it. With split.smart_cut on, a file whose proposal waits on that
(rules.Proposal.remeasure) is measured again, once, after every file that was never measured;
with it off, nothing is measured again that wasn't before.
"""

from __future__ import annotations

from reefarr.split import measure, smart, state
from test_split_daemon import NOW, box  # noqa: F401
from test_split_smart import TOP_WING


def _old(duration=1418.0, video=None):
    """A measurement as the 2026-11 build made it: no keyframe within 2 s of the black at 705 s,
    and the next 7 s after it."""
    (w,) = measure.windows(duration, 2)
    m = {"size": 253835508, "measured": state.iso(NOW), "duration": duration, "start_time": 0.0,
         "format": "matroska,webm", "vcodec": "h264", "audio": 1,
         "streams": [["video", "h264"], ["audio", "aac"]], "chapters": [],
         "boundaries": [{**w, "black": [[705.0, 706.0]], "silence": [[704.9, 706.1]],
                         "keys": [690.0, 712.5]}]}
    if video is not None:
        m["video"] = video
    return m


def _ready(d, raw, smart_cut, cache):
    raw["split"]["smart_cut"] = smart_cut
    d._reload()
    d.find(d.sonarr_for(d.cfg))
    d.cache = cache
    d.propose_all()


def test_a_file_measured_before_smart_cuts_is_measured_again(box):  # noqa: F811
    d, raw, *_ = box
    _ready(d, raw, True, {116547: _old(), 116548: _old(), 195801: _old(1350.0),
                          195802: _old(1350.0, smart.video_of(TOP_WING))})
    sid, c = d.next_to_measure()
    assert (sid, c.file_id) == (295, 116547)
    assert d.proposals[295][116547].remeasure
    # measured again, it has its video, is proposed smart, and nothing is asked again of it
    d.cache[116547] = _old(video=smart.video_of(TOP_WING))
    d.cache[116548] = _old(video=smart.video_of(TOP_WING))
    d.propose_all()
    assert d.proposals[295][116547].cuts[0].kind == "smart"
    assert d.next_to_measure()[1].file_id == 195801


def test_with_smart_cuts_off_nothing_is_measured_again(box):  # noqa: F811
    d, raw, *_ = box
    _ready(d, raw, False, {116547: _old(), 116548: _old(), 195801: _old(1350.0),
                           195802: _old(1350.0)})
    assert d.next_to_measure() is None
    assert d.proposals[295][116547].reason == "no keyframe within 2 s of the black at 11:45"


def test_a_file_never_measured_goes_before_one_measured_again(box):  # noqa: F811
    d, raw, *_ = box
    _ready(d, raw, True, {116547: _old(), 195801: _old(1350.0), 195802: _old(1350.0)})
    assert d.next_to_measure()[1].file_id == 116548
