"""The Resolved Episode column of a series' Episode verification page: the episode the video is,
apart from the verdict's pill.

A match, and a video whose subtitles are another episode's, resolve to their own episode; a video
that looks like another resolves to that one; can't tell resolves to none. Nothing here pins a
label or a sentence: it asserts which episodes a cell names and which cell names them.
"""

from __future__ import annotations

import re

import pytest

from reefarr.verify import verdict as v
from test_settings_sonarr import settings_client  # noqa: F401
from test_verify_page import _cell
from test_verify_page_files import _by_episode, _page, _row, _season, _setup
from test_web import web_client  # noqa: F401

RESOLVED = "Resolved"


def _idents(cell):
    return re.findall(r'<span class="mono">([^<]*)</span>', cell)


@pytest.mark.parametrize("verdict, other, other_id, want", [
    (v.MATCHES, None, None, ["6x14"]),
    (v.SUBTITLES_ARE, "6x11", 611, ["6x14"]),
    (v.LOOKS_LIKE, "6x11", 611, ["6x11"]),
    # a result that names the episode and not its id has nothing to send the file to
    (v.LOOKS_LIKE, "6x11", None, ["6x11"]),
    (v.CANT_TELL, None, None, []),
])
def test_a_row_resolves_to_the_episode_its_video_is(settings_client, tmp_path, verdict, other,  # noqa: F811
                                                     other_id, want):
    client, _, _ = _setup(settings_client, tmp_path, lambda f: _season(f, [
        _row(614, "6x14", 1014, verdict, other, other_id), _row(611, "6x11", 1011)]))
    (row,) = _by_episode(_page(client), "6x14")
    cell = _cell(row, RESOLVED)
    if 'class="reimport-target"' in cell:
        assert verdict == v.LOOKS_LIKE
        assert re.search(r'<option value="611" selected>', cell)
    else:
        assert _idents(cell) == want


def test_the_verdict_cell_names_no_resolved_episode(settings_client, tmp_path):  # noqa: F811
    client, _, _ = _setup(settings_client, tmp_path, lambda f: _season(f, [
        _row(614, "6x14", 1014, v.LOOKS_LIKE, "6x11", 611), _row(611, "6x11", 1011)]))
    (row,) = _by_episode(_page(client), "6x14")
    assert "6x11" not in _cell(row, "Verdict")
    assert "6x11" in _cell(row, RESOLVED)


def test_the_subtitles_episode_stays_with_the_verdict(settings_client, tmp_path):  # noqa: F811
    client, _, _ = _setup(settings_client, tmp_path, lambda f: _season(f, [
        _row(614, "6x14", 1014, v.SUBTITLES_ARE, "6x11", 611), _row(611, "6x11", 1011)]))
    (row,) = _by_episode(_page(client), "6x14")
    assert "6x11" in _cell(row, "Verdict") and "6x11" not in _cell(row, RESOLVED)


def test_the_column_has_a_heading_and_sits_between_the_episode_and_the_verdict(settings_client, tmp_path):  # noqa: F811
    client, _, _ = _setup(settings_client, tmp_path, lambda f: _season(f, [
        _row(614, "6x14", 1014), _row(611, "6x11", 1011)]))
    page = _page(client)
    head = re.findall(r"<th(?:\s[^>]*)?>(.*?)</th>", page.split('<table class="verify">', 1)[1].split("</thead>", 1)[0])
    (row,) = _by_episode(page, "6x14")
    labels = re.findall(r'<td[^>]*data-label="([^"]*)"', row)
    # the episode's title and synopsis (Title) are a row of their own over the evidence, under no head
    assert [l for l in labels if l != "Title"][:3] == ["Episode", RESOLVED, "Verdict"]
    assert len([h for h in head if "<input" not in h]) == len(labels) - 1
