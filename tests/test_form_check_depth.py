"""The series form checks a source no deeper than validate.CHECK_DEPTH.

Every source of a save is checked inside one 45-second clock (validate.CHECK_BUDGET),
and a check still going when it runs out stops the save with no Save anyway. A
healthy YouTube listing runs about 46 entries a second after about a second for
its first page, so a source read at a catalogue_limit of 2000 or 2500 was killed
at the deadline and refused, and every later save of that series re-checks it.
So the form lists each source at min(its catalogue_limit, CHECK_DEPTH), and a row
whose listing reached that cap says it read the first CHECK_DEPTH of the
catalogue_limit the fetch loop reads, not that the listing hit the catalogue limit.
"""

from __future__ import annotations

import re

import pytest

from reefarr import validate
from reefarr import web as web_module
from reefarr.sources.base import Verdict

from test_source_check_child import _slot
from test_web import _FakeCheck, _FakeSonarr, web_client  # noqa: F401

YT = "https://www.youtube.com/@AbcNewsIndepth/videos"


def _form(limit: str | None) -> dict:
    form = {"source_count": "1", "s1_type": "youtube", "s1_value": YT}
    if limit is not None:
        form["s1_catalogue_limit"] = limit
    return form


def _hints(resp) -> list[str]:
    """Each hint on source 1's check, as markup: the listing's own (how many titles mention
    the series, or whether the address is the show), then one more when the form's depth
    cut the listing short of what the fetch loop reads."""
    return re.findall(r'<div class="hint">(.*?)</div>', _slot(resp, 1), re.S)


def _numbers(markup: str) -> list[int]:
    return [int(n) for n in re.findall(r"\d+", re.sub(r"<[^>]+>", " ", markup))]


def _post(client, verdict: Verdict, form: dict):
    _FakeCheck.queue = [verdict]
    resp = client.post("/series/2", data=form)
    assert resp.status_code == 200
    return resp


def test_check_depth_is_five_hundred():
    assert validate.CHECK_DEPTH == 500


@pytest.mark.parametrize("limit, checked", [
    ("40", 40), ("499", 499), ("500", 500), ("501", 500), ("2000", 500), ("2500", 500),
])
def test_a_source_is_checked_to_its_limit_or_check_depth_whichever_is_less(web_client, limit,
                                                                           checked):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Planet America", "monitored": True}]

    client.post("/series/2", data=_form(limit))

    assert [c["limit"] for c in _FakeCheck.calls] == [checked]


def test_the_top_level_limit_is_capped_too(web_client, monkeypatch):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Planet America", "monitored": True}]
    monkeypatch.setattr(web_module.Config.load(None), "catalogue_limit", 3000)

    client.post("/series/2", data=_form(None))

    assert [c["limit"] for c in _FakeCheck.calls] == [validate.CHECK_DEPTH]


def test_a_row_capped_through_the_top_level_limit_says_so_too(web_client, monkeypatch):
    """A source with no catalogue_limit of its own runs with the top level's, and the
    row compares the cap with that, not with a per-source value it hasn't got."""
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Planet America", "monitored": True}]
    monkeypatch.setattr(web_module.Config.load(None), "catalogue_limit", 3000)

    capped = _hints(_post(client, _listed(validate.CHECK_DEPTH, truncated=True), _form(None)))
    whole = _hints(_post(client, _listed(validate.CHECK_DEPTH, truncated=False), _form(None)))

    depth = validate.CHECK_DEPTH
    assert [_numbers(h) for h in capped[1:]] == [[depth, 3000]], capped
    assert capped[0] == whole[0], "the listing's own hint says nothing of a limit it hit"


def _listed(counted: int, truncated: bool) -> Verdict:
    # no title names the series, so the row warns and the form is drawn
    return Verdict(ok=True, usable=True, summary=f"youtube: listed {counted} video(s)",
                   titles=["Something else"] * 8, counted=counted, truncated=truncated,
                   mentions=0)


def test_a_row_cut_short_by_the_cap_says_how_far_it_read_of_how_far_the_loop_reads(web_client):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Planet America", "monitored": True}]

    capped = _hints(_post(client, _listed(500, truncated=True), _form("2500")))
    whole = _hints(_post(client, _listed(500, truncated=False), _form("2500")))

    assert [_numbers(h) for h in capped[1:]] == [[500, 2500]], capped
    assert capped[0] == whole[0], "the fetch loop's limit was not what this listing hit"


@pytest.mark.parametrize("limit", [40, 500])
def test_a_row_cut_short_by_its_own_limit_says_the_listing_hit_it(web_client, limit):
    """At exactly CHECK_DEPTH the check read what the fetch loop reads."""
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Planet America", "monitored": True}]

    hit = _hints(_post(client, _listed(limit, truncated=True), _form(str(limit))))
    whole = _hints(_post(client, _listed(limit, truncated=False), _form(str(limit))))

    assert hit[0] == whole[0] and (len(hit), len(whole)) == (2, 1), "the limit has a line of its own"
    assert hit[1].strip() and _numbers(hit[1]) == [], "nothing about the form's depth"


def _scoped(truncated: bool) -> Verdict:
    # an address that names one show, and it is another one, so the row warns
    return Verdict(ok=True, usable=True, summary="iview: 'Something Else' — 500 episode(s)",
                   titles=["Episode 1"] * 8, counted=500, truncated=truncated,
                   show_title="Something Else", show_matches=False)


def test_a_one_show_row_cut_short_by_the_cap_says_how_far_it_read(web_client):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Planet America", "monitored": True}]
    form = {"source_count": "1", "s1_type": "iview", "s1_value": "something-else",
            "s1_catalogue_limit": "2500"}

    capped = _hints(_post(client, _scoped(truncated=True), form))
    whole = _hints(_post(client, _scoped(truncated=False), form))

    assert [_numbers(h) for h in capped[1:]] == [[500, 2500]], capped
    assert capped[0] == whole[0] and "Something Else" in capped[0]


def test_the_catalogue_limit_field_gives_the_depth_save_checks_to(web_client):
    """Its advice is to raise the limit, and a raised one is checked only so far."""
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Planet America", "monitored": True}]

    page = _post(client, _listed(40, truncated=True), _form("40")).get_data(as_text=True)

    label = page.split('<label for="s1_catalogue_limit">', 1)[1].split("</label>", 1)[0]
    assert _numbers(label) == [validate.CHECK_DEPTH]


def test_a_listing_that_ended_before_the_cap_says_nothing_about_it(web_client):
    """It was read whole, as the fetch loop will read it: one hint, the listing's own, with
    the numbers it counted and no other."""
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Planet America", "monitored": True}]

    (hint,) = _hints(_post(client, _listed(300, truncated=False), _form("2500")))

    assert _numbers(hint) == [0, 300]
