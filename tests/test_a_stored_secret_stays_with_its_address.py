"""A secret stored in Settings is only ever sent to the server it was stored for.

The page has no login. A post that changed only the address of Bazarr or of the vision gate kept the
stored API key or token, and the next removal or card check sent it to the new address.
"""

from __future__ import annotations

import pytest

from reefarr import bazarr
from reefarr.verify import vision
from test_settings_bazarr import ENV_KEY, KEY
from test_settings_vision import FULL, TOKEN
from test_web import web_client  # noqa: F401

OTHERS = ["http://other:{port}", "https://{host}:{port}", "http://{host}:9999", "http://{host}",
          "http://{host}.evil.example:{port}"]


@pytest.fixture
def box(web_client, tmp_path, monkeypatch):  # noqa: F811
    client, _, _ = web_client
    monkeypatch.delenv("BAZARR_URL", raising=False)
    monkeypatch.delenv("BAZARR_API_KEY", raising=False)
    return client, tmp_path


def _bazarr(client, url, key=""):
    return client.post("/settings/bazarr", data={"bazarr_url": url, "bazarr_key": key})


@pytest.mark.parametrize("url", OTHERS)
def test_bazarrs_key_is_forgotten_when_its_address_moves(box, url):
    client, tmp = box
    _bazarr(client, "http://bazarr:6767", KEY)
    moved = url.format(host="bazarr", port=6767)
    assert _bazarr(client, moved).status_code == 303
    assert bazarr.settings(tmp / ".bazarr.json", {}) == {"url": moved, "key": None}
    assert KEY not in (tmp / ".bazarr.json").read_text(encoding="utf-8")


def test_a_key_given_with_the_new_address_is_kept(box):
    client, tmp = box
    _bazarr(client, "http://bazarr:6767", KEY)
    _bazarr(client, "http://moved:6767", "b2" * 16)
    assert bazarr.settings(tmp / ".bazarr.json", {}) == {"url": "http://moved:6767", "key": "b2" * 16}


def test_a_key_stored_before_any_address_is_not_the_first_ones(box):
    client, tmp = box
    _bazarr(client, "", KEY)
    _bazarr(client, "http://other:6767")
    assert bazarr.configured(tmp / ".bazarr.json", {}) is None


def test_envs_key_is_not_given_an_address_from_the_page(box, monkeypatch):
    client, tmp = box
    monkeypatch.setenv("BAZARR_API_KEY", ENV_KEY)
    assert _bazarr(client, "http://other:6767").status_code == 400
    assert bazarr.configured(tmp / ".bazarr.json") is None


def test_envs_key_keeps_the_address_it_has(box, monkeypatch):
    """One stored before the key went into .env: saving the form as it is drawn is no change."""
    client, tmp = box
    _bazarr(client, "http://bazarr:6767")
    monkeypatch.setenv("BAZARR_API_KEY", ENV_KEY)
    assert _bazarr(client, "http://bazarr:6767").status_code == 303
    assert _bazarr(client, "http://other:6767").status_code == 400
    assert bazarr.configured(tmp / ".bazarr.json").url == "http://bazarr:6767"


def test_with_both_in_env_a_stored_address_is_never_used(box, monkeypatch):
    client, tmp = box
    monkeypatch.setenv("BAZARR_API_KEY", ENV_KEY)
    monkeypatch.setenv("BAZARR_URL", "http://bazarr:6767")
    assert _bazarr(client, "http://other:6767").status_code == 303, "nothing it could redirect"
    assert bazarr.configured(tmp / ".bazarr.json").url == "http://bazarr:6767"


def _gate(client, url, token=""):
    return client.post("/settings/vision", data={**FULL, "gate_url": url, "gate_token": token,
                                                 "openrouter_key": ""})


@pytest.mark.parametrize("url", OTHERS)
def test_the_gates_token_is_forgotten_when_its_address_moves(box, url):
    client, tmp = box
    client.post("/settings/vision", data=FULL)
    _gate(client, url.format(host="gate", port=8080))
    got = vision.settings(tmp / ".vision.json")
    assert got[0]["kind"] == "ollama" and got[0]["token"] == ""
    assert TOKEN not in (tmp / ".vision.json").read_text(encoding="utf-8")
    assert got[1]["token"], "OpenRouter's key goes to OpenRouter whatever the gate's address is"


def test_the_gates_token_stays_for_the_same_server(box):
    client, tmp = box
    client.post("/settings/vision", data=FULL)
    _gate(client, "http://GATE:8080/")
    assert vision.settings(tmp / ".vision.json")[0]["token"] == TOKEN


def test_a_cleared_gate_address_leaves_no_token_for_the_next(box):
    client, tmp = box
    client.post("/settings/vision", data=FULL)
    _gate(client, "")
    assert TOKEN not in (tmp / ".vision.json").read_text(encoding="utf-8")
    _gate(client, "http://other:8080")
    assert vision.settings(tmp / ".vision.json")[0]["token"] == ""


def test_a_token_a_file_holds_with_no_address_is_not_the_first_ones(tmp_path):
    """One left by the build that kept it when the address was cleared."""
    path = tmp_path / ".vision.json"
    path.write_text(f'{{"gate_token": "{TOKEN}"}}', encoding="utf-8")
    vision.save(path, gate_url="http://other:8080", gate_model="m")
    assert vision.settings(path)[0]["token"] == ""


@pytest.mark.parametrize("a, b, same", [
    ("http://h", "http://H:80/", True), ("https://h", "https://h:443/x", True),
    ("http://h:443", "https://h:443", False), ("http://h", "", False), ("", None, True),
    ("http://h:99999", "http://h", False), ("http://h:99999", "http://h:99998", False),
    ("http://[h", "http://h", False), ("http://[h", "http://[h", True),
])
def test_a_server_is_its_scheme_host_and_port(a, b, same):
    assert (bazarr.server(a) == bazarr.server(b)) is same
