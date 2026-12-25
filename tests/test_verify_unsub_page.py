"""Remove Subtitles on a series' page and its route: ticked like a reimport, a box a file in the
season's list, one button for the season, and what the route leaves for the verify container of a
hostile form.

_write's season 3: 3x19 (file 1419) has another episode's subtitles, 3x06 (file 1406) looks like
3x22 and 3x23 (file 1423) matches. Only 3x19's subtitles can be removed, unless a test makes 3x23's
another episode's too."""

from __future__ import annotations

import json
import re

import pytest

from reefarr.verify import state
from reefarr.verify import verdict as v
from test_settings_sonarr import settings_client  # noqa: F401
from test_verify_page import _asks, _client, _rows, _text, _write
from test_web import web_client  # noqa: F401


def _setup(settings_client, tmp_path, bazarr=True, block="enabled: true"):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path, block)
    _write(verify_file)
    raw = json.loads(verify_file.read_text(encoding="utf-8"))
    raw["bazarr"] = bazarr
    verify_file.write_text(json.dumps(raw), encoding="utf-8")
    return client, verify_file


def _second(verify_file):
    """3x23's subtitles another episode's as well: two files to tick."""
    path = state.results_path(verify_file, 77)
    got = state.read_results(path)
    for e in got["seasons"][3]["episodes"]:
        if e["ident"] == "3x23":
            e.update(verdict=v.SUBTITLES_ARE, other="3x06", other_id=506)
    state.write_results(path, got)


def _row(page, ident):
    (row,) = _rows(page, f'data-label="Episode"><span class="mono">{ident}</span>')
    return row


def _boxes(markup, name):
    return re.findall(rf'<input type="checkbox" class="pick-box" name="{name}" value="(\d+)"', markup)


def _bar(page):
    return re.search(r'<div class="pick-bar">(.*?)</div>', page, re.S).group(1)


def _post(client, *files, series=77):
    return client.post(f"/verify/{series}/subtitles", data={"unsub": list(files)})


# ── the page ─────────────────────────────────────────────────────────────────


def test_only_a_row_with_another_episodes_subtitles_has_a_box_to_remove_them(settings_client, tmp_path):  # noqa: F811
    client, _ = _setup(settings_client, tmp_path)
    page = _text(client.get("/verify/77"))
    assert _boxes(page, "unsub") == ["1419"] and _boxes(_row(page, "3x19"), "unsub") == ["1419"]
    assert _boxes(page, "move") == ["1406"], "the reimport's box is its own"


def test_the_seasons_bar_has_one_removal_button_counting_its_own_boxes_and_naming_its_dialog(settings_client, tmp_path):  # noqa: F811
    client, _ = _setup(settings_client, tmp_path)
    page = _text(client.get("/verify/77"))
    (button,) = re.findall(r'<button type="submit" class="pick-act[^"]*" data-pick="unsub"[^>]*>', _bar(page))
    assert 'formaction="/verify/77/subtitles"' in button, "without a script it posts the season's form there"
    assert 'data-dialog="unsub-confirm-3"' in button
    assert re.search(r'data-pick="move" formaction="/verify/77/reimport"', _bar(page))
    assert len(re.findall(r'class="pick-act', _bar(page))) == 2


def test_the_removal_asks_first_and_its_dialog_posts_the_seasons_form(settings_client, tmp_path):  # noqa: F811
    """A press that deletes a library file asks first."""
    client, _ = _setup(settings_client, tmp_path)
    page = _text(client.get("/verify/77"))
    assert 'id="picks-3"' in page
    (dialog,) = re.findall(r'<dialog id="unsub-confirm-3" class="confirm".*?</dialog>', page, re.S)
    assert re.search(r'<button type="submit" form="picks-3" formaction="/verify/77/subtitles">', dialog)
    assert re.search(r'<form method="dialog"><button[^>]*autofocus', dialog), "Cancel has the focus"
    form = page.split('id="picks-3">', 1)[1].split("</form>", 1)[0]
    assert "<dialog" not in form, "a dialog with a form in it is outside the season's form"


def test_a_season_with_only_removals_has_a_list_that_posts_to_the_removal(settings_client, tmp_path):  # noqa: F811
    client, verify_file = _setup(settings_client, tmp_path)
    path = state.results_path(verify_file, 77)
    got = state.read_results(path)
    for e in got["seasons"][3]["episodes"]:
        if e["verdict"] == v.LOOKS_LIKE:
            e.update(verdict=v.CANT_TELL, other=None, other_id=None)
    state.write_results(path, got)
    page = _text(client.get("/verify/77"))
    assert re.search(r'<form method="post" action="/verify/77/subtitles" class="picks" id="picks-3">', page)
    assert _boxes(page, "move") == [] and _boxes(page, "unsub") == ["1419"]
    (button,) = re.findall(r'<button type="submit" class="pick-act"[^>]*>', _bar(page))
    assert 'data-pick="unsub"' in button, "the one action, so the primary one"


def test_no_removal_is_offered_without_bazarr(settings_client, tmp_path):  # noqa: F811
    client, _ = _setup(settings_client, tmp_path, bazarr=False)
    page = _text(client.get("/verify/77"))
    assert _boxes(page, "unsub") == [] and 'data-pick="unsub"' not in page
    assert "unsub-confirm-" not in page


def test_a_removal_asked_for_shows_as_queued_in_place_of_its_box(settings_client, tmp_path):  # noqa: F811
    client, _ = _setup(settings_client, tmp_path)
    _post(client, "1419")
    page = _text(client.get("/verify/77"))
    assert _boxes(page, "unsub") == [] and 'data-pick="unsub"' not in page
    assert "#i-clock" in _row(page, "3x19")


# ── the route ────────────────────────────────────────────────────────────────


def test_every_ticked_file_is_asked_for(settings_client, tmp_path):  # noqa: F811
    client, verify_file = _setup(settings_client, tmp_path)
    _second(verify_file)
    got = _post(client, "1419", "1423")
    assert got.status_code == 303 and got.headers["Location"].endswith("done=unsub")
    assert sorted(_asks(verify_file)["unsub"]) == ["77:1419", "77:1423"]


def test_the_reimports_boxes_ride_along_and_are_not_read(settings_client, tmp_path):  # noqa: F811
    client, verify_file = _setup(settings_client, tmp_path)
    client.post("/verify/77/subtitles", data={"unsub": ["1419"], "move": ["1406"]})
    assert _asks(verify_file)["unsub"] == ["77:1419"] and _asks(verify_file)["reimport"] == []


def test_nothing_ticked_asks_for_nothing(settings_client, tmp_path):  # noqa: F811
    client, verify_file = _setup(settings_client, tmp_path)
    got = client.post("/verify/77/subtitles", data={"move": ["1406"]})
    assert "done=none" in got.headers["Location"] and _asks(verify_file)["unsub"] == []


@pytest.mark.parametrize("value", ["1406", "1423", "9999", "", "01419", "1419 ", "-1419", "1419,1406",
                                   "١٤١٩", "x" * 50])
def test_one_file_that_is_not_a_subtitle_mismatch_leaves_nothing_asked_for_any(settings_client, tmp_path, value):  # noqa: F811
    client, verify_file = _setup(settings_client, tmp_path)
    got = _post(client, "1419", value)
    assert got.status_code == 303 and "done=unsub" not in got.headers["Location"]
    assert _asks(verify_file)["unsub"] == []


def test_a_file_ticked_twice_is_refused(settings_client, tmp_path):  # noqa: F811
    client, verify_file = _setup(settings_client, tmp_path)
    _post(client, "1419", "1419")
    assert _asks(verify_file)["unsub"] == []


def test_more_files_than_the_asks_hold_are_refused(settings_client, tmp_path):  # noqa: F811
    client, verify_file = _setup(settings_client, tmp_path)
    _post(client, *[str(1419 + i) for i in range(state.MAX_ASKS + 1)])
    assert _asks(verify_file)["unsub"] == []


def test_the_route_leaves_nothing_for_another_series(settings_client, tmp_path):  # noqa: F811
    client, verify_file = _setup(settings_client, tmp_path)
    _post(client, "1419", series=78)
    assert _asks(verify_file)["unsub"] == []


def test_the_route_leaves_nothing_while_verification_is_off(settings_client, tmp_path):  # noqa: F811
    client, verify_file = _setup(settings_client, tmp_path, block="enabled: false")
    got = _post(client, "1419")
    assert "done=off" in got.headers["Location"]
    assert _asks(verify_file)["unsub"] == []
