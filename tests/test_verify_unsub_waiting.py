"""What becomes of a waiting subtitle removal: gone when verification is switched off, and one
Sonarr's silence stops is named in the log."""

from __future__ import annotations

from test_verify_reimport import _log, rbox  # noqa: F401
from test_verify_unsub import EID, FID, _setup, _unsub


def test_switched_off_the_waiting_removals_are_dropped(rbox):  # noqa: F811
    box = _setup(rbox)
    box.d.unsubs.append((77, FID))
    box.raw["verify"]["enabled"] = False
    assert box.d.step() == "off"
    box.raw["verify"]["enabled"] = True
    box.d.step()
    assert box.bazarr.calls == []


def test_sonarr_not_giving_its_root_folders_refuses_the_removal_by_name(rbox):  # noqa: F811
    box = _setup(rbox)

    def down():
        raise ConnectionError("Sonarr went away")
    box.sonarr.root_folders = down
    assert _unsub(box) == "removing subtitles", "a refusal, not a failed turn"
    assert box.bazarr.calls == [] and "1x03" in _log(box)[0]


def test_a_root_folder_added_since_the_last_look_is_known(rbox):  # noqa: F811
    box = _setup(rbox)
    box.d.roots = ["/somewhere/else"]
    _unsub(box)
    assert box.bazarr.calls == [(77, [EID], "S01E03.en.srt")]
