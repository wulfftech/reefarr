"""A link in staging under one of our release names is not a finished download.

The sweep hands what it finds to Sonarr, which moves it into the library, and staged()
hands it on instead of downloading again. A link would have either act on whatever it
points at, outside staging included. downloader.py only ever leaves regular files.
"""

from __future__ import annotations

import os

import pytest

from reefarr import staging

OURS = "Tom Scott - S2026E25 [WEBDL-2160p][Opus][AV1]-youtube"


def _link(tmp_path, target):
    folder = tmp_path / "staging"
    folder.mkdir()
    link = folder / f"{OURS}.mkv"
    try:
        os.symlink(target, link)
    except OSError:
        pytest.skip("no permission to make symlinks here")
    return folder


def test_a_link_to_a_video_is_neither_staged_nor_swept(tmp_path):
    outside = tmp_path / "outside.mkv"
    outside.write_bytes(b"x")
    folder = _link(tmp_path, outside)

    assert staging.staged(folder, OURS) is None
    assert staging.leftovers(folder, min_age=-60) == []


def test_a_link_to_nothing_is_left_alone_too(tmp_path):
    folder = _link(tmp_path, tmp_path / "gone.mkv")

    assert staging.staged(folder, OURS) is None
    assert staging.leftovers(folder, min_age=-60) == []


def test_a_directory_under_the_name_is_not_a_download(tmp_path):
    (tmp_path / f"{OURS}.mkv").mkdir()

    assert staging.staged(tmp_path, OURS) is None


def test_the_regular_file_still_is(tmp_path):
    ours = tmp_path / f"{OURS}.mkv"
    ours.write_bytes(b"x")

    assert staging.staged(tmp_path, OURS) == ours
    assert staging.leftovers(tmp_path, min_age=-60) == [ours]
