"""Sonarr's answers are treated as hostile, and what can't be read is said truly.

  * A Sonarr body nested too deep (RecursionError) or holding an integer longer
    than Python converts (a plain ValueError) was said as "Sonarr didn't answer
    (...)" with advice to check Sonarr was running, when something had answered.
    sonarr._json turns both into sonarr.Unreadable, a JSONDecodeError, so every
    page says what it says for any other answer that isn't Sonarr's API. Being a
    ValueError, it is also inside every handler that takes requests' families,
    which is what those handlers' breadth rested on.
  * A series whose title isn't text (null, a number, missing) made the whole
    tracked-series page a bare 500: the rows are sorted on title.casefold().
  * /progress.json is the one JSON endpoint, and a config.yml the loader refuses
    made it answer with the refusal page's HTML, which the banner's poller
    can't parse.
  * A YouTube title_regex whose group 1 sits in one branch of an alternation
    raised on a title the other branch matched, and failed the whole source.
"""

from __future__ import annotations

import json
import types

import pytest

from reefarr import manage, sonarr as sonarr_mod
from reefarr import web as web_module
from reefarr.sources.youtube import YoutubeSource

from test_web import _FakeSonarr, web_client  # noqa: F401


class _Answer:
    def __init__(self, raises):
        self.raises = raises

    def raise_for_status(self):
        pass

    def json(self):
        raise self.raises


@pytest.mark.parametrize("raises", [
    RecursionError("maximum recursion depth exceeded while decoding a JSON array"),
    ValueError("Exceeds the limit (4300 digits) for integer string conversion"),
])
def test_an_answer_that_cant_be_decoded_is_unreadable(raises):
    with pytest.raises(sonarr_mod.Unreadable) as caught:
        sonarr_mod._json(_Answer(raises))

    assert isinstance(caught.value, json.JSONDecodeError) and isinstance(caught.value, ValueError)
    assert type(raises).__name__ in str(caught.value)


def test_a_json_decode_error_comes_out_as_it_was():
    raised = json.JSONDecodeError("Expecting value", "<html>", 0)
    with pytest.raises(json.JSONDecodeError) as caught:
        sonarr_mod._json(_Answer(raised))
    assert caught.value is raised


def test_an_answer_that_decodes_is_returned():
    class Fine:
        def json(self):
            return {"ok": 1}
    assert sonarr_mod._json(Fine()) == {"ok": 1}


@pytest.mark.parametrize("raises", [RecursionError("deep"), ValueError("4300 digits")])
def test_every_sonarr_read_goes_through_the_one_decoder(monkeypatch, raises):
    """_get, _post, the paged reads and releases all decode through _json."""
    client = sonarr_mod.Sonarr("http://sonarr.invalid", "key")
    answer = _Answer(raises)
    fake = types.SimpleNamespace(get=lambda *a, **k: answer, post=lambda *a, **k: answer)
    monkeypatch.setattr(sonarr_mod.Sonarr, "session", property(lambda self: fake))

    for call in (lambda: client._get("series"), lambda: client._post("command", {}),
                 lambda: client.missing(), lambda: client.releases(1)):
        with pytest.raises(sonarr_mod.Unreadable):
            call()


def test_the_pages_say_something_answered_not_that_sonarr_didnt():
    exc = sonarr_mod.Unreadable("Sonarr's answer couldn't be read (RecursionError)", "", 0)

    said = web_module._sonarr_failed(exc)
    text = manage._sonarr_failed(exc)

    assert "didn" not in str(said.said) and "Something answered" in str(said.said)
    assert "didn't answer" not in text and "Something answered at sonarr.url" in text


# ── a title that isn't text ────────────────────────────────────────────────


@pytest.mark.parametrize("record", [
    {"id": 1, "tvdbId": 1, "title": None},
    {"id": 1, "tvdbId": 1, "title": 5},
    {"id": 1, "tvdbId": 1},
    {"id": 1, "tvdbId": 1, "title": "   "},
])
def test_a_series_whose_title_isnt_text_costs_its_row_not_the_page(web_client, record):  # noqa: F811
    client, _, _ = web_client
    _FakeSonarr.series = [{**record, "monitored": True, "statistics": {}}]

    resp = client.get("/")

    assert resp.status_code == 200
    assert "tvdb 1" in resp.get_data(as_text=True)


def test_a_title_that_is_text_is_kept(web_client):  # noqa: F811
    assert web_module._title_of({"title": "Mr. Men"}, 1) == "Mr. Men"
    assert web_module._title_of(None, 7) == "tvdb 7"


# ── /progress.json with a config.yml the loader refuses ─────────────────────


def test_progress_json_answers_json_when_config_yml_is_refused(web_client, monkeypatch):  # noqa: F811
    client, _, _ = web_client

    def refused(path):
        raise SystemExit("config.yml: series 1 has no sources")
    monkeypatch.setattr(web_module, "Config", types.SimpleNamespace(load=refused))

    resp = client.get("/progress.json")

    assert resp.status_code == 500
    assert resp.is_json
    assert resp.get_json()["state"] == "refused"
    # every other page still draws the refusal
    page = client.get("/")
    assert page.status_code == 500 and not page.is_json


# ── title_regex ────────────────────────────────────────────────────────────


def test_a_title_the_branch_without_the_group_matched_is_cleaned_by_title_strip():
    source = YoutubeSource(url="https://www.youtube.com/@someone",
                           title_regex=r"^(.+) \| Some Show$|^Trailer", title_strip=" (HD)")

    assert source._clean("Trailer for season two (HD)") == "Trailer for season two"
    assert source._clean("Puppy Rescue | Some Show") == "Puppy Rescue"


# ── the catalogue contract ─────────────────────────────────────────────────


def test_the_catalogue_contract_refuses_a_numbering_that_is_a_list():
    """The hostile matrix's contract for a cached listing requires a tuple: the
    matcher needs the pair as one, and a list passes "two ints" while matching
    nothing (2026-10-04-18)."""
    from reefarr.sources.base import Candidate
    from test_hostile_caches import _listing

    def one(numbering):
        return [Candidate(source="youtube", id="v1", url="https://example.test/v1", title="Ep",
                          numbering=numbering)]

    _listing(one((1, 2)))
    with pytest.raises(AssertionError, match="numbering"):
        _listing(one([1, 2]))
