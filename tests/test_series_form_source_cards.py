"""The series form draws each source as a card that shows what its type uses.

The Type dropdown names each type the way the service spells itself, the
address hint is that type's own, and a field only some types use (Season, Title
strip, Player client) is drawn hidden on a card of any other type. Hidden is
not removed: the field is still there, named and posted, so nothing stored is
lost by being out of sight, and the save drops what the type ignores anyway
(web._parse_source).
"""

from __future__ import annotations

import re

import pytest

# names, never test functions, or they would be collected twice
from test_web import _FakeSonarr, web_client  # noqa: F401
from reefarr import web as web_module
from reefarr.sources import REGISTRY

_THREE = ("series:\n"
          "  - tvdb_id: 1\n"
          "    sources:\n"
          "      - type: iview\n"
          "        show: the-mr-men-show\n"
          "      - type: youtube\n"
          "        url: https://www.youtube.com/@mrmenofficial\n"
          "        title_strip: 'Mr Men, '\n"
          "      - type: curiositystream\n"
          "        series: '123'\n"
          "        season: 2\n")


def _page(client, config_path) -> str:
    _FakeSonarr.series = [{"tvdbId": 1, "title": "The Mr. Men Show", "monitored": True}]
    config_path.write_text(_THREE, encoding="utf-8")
    return client.get("/series/1/edit").get_data(as_text=True)


def _card(page: str, number: int) -> str:
    """One source card's markup: from its fieldset to the next card."""
    start = page.index(f'id="s{number}_type"')
    end = page.find(f'id="s{number + 1}_type"', start)
    return page[start:end if end != -1 else len(page)]


def _wrapper(card: str, field: str) -> str:
    """The opening tag of the div that holds a type-dependent field."""
    at = card.index(f'id="{field}"')
    return re.findall(r"<div[^>]*data-types=[^>]*>", card[:at])[-1]


@pytest.mark.parametrize("name", sorted(REGISTRY))
def test_every_source_type_says_what_the_form_needs(name):
    cls = REGISTRY[name]
    assert cls.display_name and cls.address_hint and cls.address_example


def test_the_dropdown_names_each_type_the_way_the_service_does(web_client):
    client, config_path, _ = web_client
    page = _page(client, config_path)

    assert re.search(r'<option value="iview" selected[^>]*>ABC iview</option>', page)
    assert re.search(r'<option value="youtube" selected[^>]*>YouTube</option>', page)
    assert re.search(r'<option value="curiositystream" selected[^>]*>CuriosityStream</option>', page)


def test_the_offered_types_are_in_the_order_their_names_read():
    names = [web_module._type_name(n) for n in sorted(REGISTRY, key=lambda n: web_module._type_name(n).casefold())]
    assert names == sorted(names, key=str.casefold)


def test_an_unknown_type_is_named_as_written():
    assert web_module._type_name("someday") == "someday"


def test_each_card_carries_its_own_address_hint(web_client):
    client, config_path, _ = web_client
    page = _page(client, config_path)

    for number, name in ((1, "iview"), (2, "youtube"), (3, "curiositystream")):
        card = _card(page, number)
        cls = REGISTRY[name]
        assert f"<span class=\"hint\" data-address-hint>{cls.address_hint}</span>" in card
        assert f'placeholder="{cls.address_example}"' in card


def test_a_card_hides_the_fields_its_type_does_not_use(web_client):
    client, config_path, _ = web_client
    page = _page(client, config_path)
    iview, youtube, curiosity = (_card(page, n) for n in (1, 2, 3))

    assert "hidden" in _wrapper(iview, "s1_season")
    assert "hidden" in _wrapper(iview, "s1_title_strip")
    assert "hidden" in _wrapper(iview, "s1_player_client")

    assert "hidden" in _wrapper(youtube, "s2_season")
    assert "hidden" not in _wrapper(youtube, "s2_title_strip")
    assert "hidden" not in _wrapper(youtube, "s2_player_client")

    assert "hidden" not in _wrapper(curiosity, "s3_season")
    assert "hidden" in _wrapper(curiosity, "s3_title_strip")


def test_a_hidden_field_is_still_a_named_field(web_client):
    """Out of sight is not off the form: a stored value under a hidden field
    still goes back with the post."""
    client, config_path, _ = web_client
    page = _page(client, config_path)

    for field in ("s1_season", "s1_title_strip", "s1_player_client", "s3_title_strip"):
        assert f'name="{field}"' in page


def test_the_sources_are_cards_in_one_grid(web_client):
    client, config_path, _ = web_client
    page = _page(client, config_path)

    grid = page[page.index('<div class="sources">'):]
    cards = re.findall(r'<div class="source-card"[^>]*>', grid)
    assert len(cards) == 4  # three filled, one to grow into
    # only the one to grow into is marked empty, for the script to close
    assert ["data-empty" in c for c in cards] == [False, False, False, True]


def test_a_check_is_drawn_on_the_card_of_the_row_it_is_about():
    """The nth check is the nth row with an address, not row n: a blank row
    ahead of a filled one is not checked (_entry_from_form skips it)."""
    form = {"source_count": "3", "s1_value": "", "s2_value": "b", "s3_value": "c"}

    assert web_module._row_checks(form, ["first", "second"]) == {2: "first", 3: "second"}
    assert web_module._row_checks(form, []) == {}


def test_a_saves_checks_sit_in_their_own_cards(web_client):
    from test_web import _FakeCheck
    from reefarr.sources.base import Verdict

    client, config_path, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Beta Show", "monitored": True}]
    _FakeCheck.queue = [
        Verdict(ok=True, usable=True, summary="iview: first-row summary", titles=["A"], counted=1,
                show_matches=True, show_title="Beta Show"),
        Verdict(ok=True, usable=True, summary="youtube: second-row summary", titles=["B"], counted=1,
                mentions=0),
    ]

    page = client.post("/series/2", data={
        "source_count": "3", "s1_type": "iview", "s1_value": "",
        "s2_type": "iview", "s2_value": "beta-show",
        "s3_type": "youtube", "s3_value": "https://www.youtube.com/@b"}).get_data(as_text=True)

    def check(number):
        return page.split(f'data-check="{number}">', 1)[1].split('<div class="slot slot-season"', 1)[0]

    assert "summary" not in check(1)
    assert "first-row summary" in check(2) and "second-row summary" in check(3)
    # the outcome above the form says what stopped the save, not the rows again
    outcome = page.split('<div class="verdicts">', 1)[1].split('<form method="post">', 1)[0]
    assert "row summary" not in outcome
    assert '<p class="note">' in outcome and '<p class="error">' not in outcome, "a warning, not a refusal"
    assert 'name="confirm" value="1"' in page, "so it can be saved anyway"
