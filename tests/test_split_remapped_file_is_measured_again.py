"""A file Sonarr has since put on another number of episodes is measured again.

Its joins are somewhere else then, and its size hasn't changed, so nothing else would ever measure it: it
stayed "measured for a different number of episodes" for good.
"""

from __future__ import annotations

from reefarr.split import state
from test_split_daemon import NOW, _until_idle, box  # noqa: F401


def test_it_is_measured_once_more_for_the_episodes_it_is_on_now(box):  # noqa: F811
    d, _, sonarr, *_ = box
    _until_idle(d)
    files = sonarr.series[300]["files"]
    # 1x01-02 was 1x01-03 all along, by Sonarr's new mapping (long enough for three)
    files[1] = (195801, "01x01-02.mkv", "35:30", [(5, 1, 1), (6, 1, 2), (9, 1, 5)])
    state.ask(state.asks_path(d.cfg.split_file), "propose", "300", NOW)
    said = _until_idle(d)
    assert said.count("measuring") == 1, "once, and not every turn after"
    assert len(d.cache[195801]["boundaries"]) == 2
    f = next(f for f in state.read(d.cfg.split_file)["series"][300]["files"] if f["file_id"] == 195801)
    assert "different number" not in (f["reason"] or "")


def test_a_file_never_measured_goes_first(box):  # noqa: F811
    d, _, sonarr, *_ = box
    _until_idle(d)
    files = sonarr.series[295]["files"]
    files[0] = (116547, "05x18-19.mkv", "35:30", [(27662, 5, 18), (27663, 5, 19), (27669, 5, 24)])
    files.append((116550, "05x18-19.mkv", "23:38", [(27670, 5, 25), (27671, 5, 26)]))
    state.ask(state.asks_path(d.cfg.split_file), "propose", "295", NOW)
    d.step()
    assert 116550 in d.cache and len(d.cache[116547]["boundaries"]) == 1
    d.step()
    assert len(d.cache[116547]["boundaries"]) == 2
