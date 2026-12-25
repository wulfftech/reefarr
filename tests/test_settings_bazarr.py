"""Bazarr on Settings' Episode Verification tab: an address and an API key, kept beside the
credentials file and never in config.yml, with .env's values winning and shown as set there.

The page is told whether a key is set and where from, never the key: it is in no page drawn."""

from __future__ import annotations

import re

import pytest

from reefarr import bazarr
from test_web import web_client  # noqa: F401

KEY, ENV_KEY = "a1" * 16, "e9" * 16


@pytest.fixture
def box(web_client, tmp_path, monkeypatch):  # noqa: F811
    client, config_path, _ = web_client
    monkeypatch.delenv("BAZARR_URL", raising=False)
    monkeypatch.delenv("BAZARR_API_KEY", raising=False)
    return client, tmp_path / ".bazarr.json", config_path


def _form(page):
    (form,) = re.findall(r'<form method="post" action="/settings/bazarr" id="bazarr">.*?</form>', page, re.S)
    return form


def _input(form, name):
    (tag,) = re.findall(rf'<input [^>]*name="{name}"[^>]*>', form)
    return tag


def _page(client):
    return client.get("/settings").get_data(as_text=True)


def test_an_address_and_key_saved_are_what_the_worker_reads(box):
    client, path, _ = box
    got = client.post("/settings/bazarr", data={"bazarr_url": "http://bazarr:6767", "bazarr_key": KEY})
    assert got.status_code == 303
    made = bazarr.configured(path, {})
    assert made is not None and (made.url, made._key) == ("http://bazarr:6767", KEY)


def test_the_key_is_in_no_page_and_the_address_is_shown(box):
    client, path, config_path = box
    client.post("/settings/bazarr", data={"bazarr_url": "http://bazarr:6767", "bazarr_key": KEY})
    page = _page(client)
    assert KEY not in page and KEY not in config_path.read_text(encoding="utf-8")
    form = _form(page)
    assert 'value="http://bazarr:6767"' in _input(form, "bazarr_url")
    assert "value=" not in _input(form, "bazarr_key")


def test_a_blank_key_keeps_the_stored_one_while_the_address_is_the_same(box):
    client, path, _ = box
    client.post("/settings/bazarr", data={"bazarr_url": "http://bazarr:6767", "bazarr_key": KEY})
    client.post("/settings/bazarr", data={"bazarr_url": "http://bazarr:6767/", "bazarr_key": ""})
    assert bazarr.settings(path, {}) == {"url": "http://bazarr:6767", "key": KEY}


def test_remove_forgets_both(box):
    client, path, _ = box
    client.post("/settings/bazarr", data={"bazarr_url": "http://bazarr:6767", "bazarr_key": KEY})
    assert 'name="forget"' in _form(_page(client))
    client.post("/settings/bazarr", data={"forget": "1"})
    assert bazarr.configured(path, {}) is None
    assert 'name="forget"' not in _form(_page(client)), "nothing stored, nothing to remove"


@pytest.mark.parametrize("field,value", [("bazarr_url", "http://bazarr:6767/api"),
                                         ("bazarr_url", "http://user:pw@bazarr:6767"),
                                         ("bazarr_url", "bazarr:6767"),
                                         ("bazarr_key", "short"), ("bazarr_key", "x" * 20 + "!"),
                                         ("bazarr_key", "k" * 200)])
def test_a_value_bazarr_could_not_take_saves_nothing(box, field, value):
    client, path, _ = box
    data = {"bazarr_url": "http://bazarr:6767", "bazarr_key": KEY, field: value}
    got = client.post("/settings/bazarr", data=data)
    assert got.status_code == 400
    assert not path.exists()


def test_values_set_in_env_win_and_their_fields_are_shown_as_set_there(box, monkeypatch):
    client, path, _ = box
    client.post("/settings/bazarr", data={"bazarr_url": "http://stored:6767", "bazarr_key": KEY})
    monkeypatch.setenv("BAZARR_URL", "http://bazarr:6767")
    monkeypatch.setenv("BAZARR_API_KEY", ENV_KEY)
    form = _form(_page(client))
    assert "disabled" in _input(form, "bazarr_url") and "disabled" in _input(form, "bazarr_key")
    assert "BAZARR_URL" in form and "BAZARR_API_KEY" in form
    assert 'value="http://bazarr:6767"' in _input(form, "bazarr_url"), "the address in use"
    assert ENV_KEY not in _page(client)
    made = bazarr.configured(path)
    assert (made.url, made._key) == ("http://bazarr:6767", ENV_KEY)


def test_one_value_in_env_leaves_the_other_editable(box, monkeypatch):
    client, _, _ = box
    monkeypatch.setenv("BAZARR_API_KEY", ENV_KEY)
    form = _form(_page(client))
    assert "disabled" in _input(form, "bazarr_key") and "disabled" not in _input(form, "bazarr_url")


def test_with_both_values_in_env_there_is_nothing_to_save(box, monkeypatch):
    client, _, _ = box
    monkeypatch.setenv("BAZARR_URL", "http://bazarr:6767")
    monkeypatch.setenv("BAZARR_API_KEY", ENV_KEY)
    form = _form(_page(client))
    assert "<button" not in form, "both fields are .env's: no Save, and nothing stored to remove"
    monkeypatch.delenv("BAZARR_URL")
    assert re.search(r'<button type="submit" class="secondary">', _form(_page(client))), "one editable: Save"
