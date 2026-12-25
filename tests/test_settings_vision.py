"""The vision models on Settings' Episode Verification tab: the gate's address, model and token,
and OpenRouter's key and models, kept beside the credentials file, never in config.yml or the
environment. The page is told whether a token or key is set, never what it is."""

from __future__ import annotations

import re

import pytest

from reefarr.verify import vision
from test_web import web_client  # noqa: F401

TOKEN, KEY = "gate-token-" + "t" * 20, "sk-or-v1-" + "k" * 30


@pytest.fixture
def box(web_client, tmp_path):  # noqa: F811
    client, config_path, _ = web_client
    return client, tmp_path / ".vision.json", config_path


def _form(page):
    (form,) = re.findall(r'<form method="post" action="/settings/vision" id="vision">.*?</form>',
                         page, re.S)
    return form


def _page(client):
    return client.get("/settings").get_data(as_text=True)


FULL = {"gate_url": "http://gate:8080", "gate_model": "qwen4:35b", "gate_token": TOKEN,
        "openrouter_key": KEY, "openrouter_models": "a/b-vl:free\r\nc/d"}


def test_what_is_saved_is_what_the_worker_asks_in_order(box):
    client, path, _ = box
    assert client.post("/settings/vision", data=FULL).status_code == 303
    got = vision.settings(path)
    assert [(c["kind"], c["model"], c["token"]) for c in got] == [
        ("ollama", "qwen4:35b", TOKEN), ("chat", "a/b-vl:free", KEY), ("chat", "c/d", KEY)]
    assert got[0]["url"] == "http://gate:8080"


def test_no_secret_is_in_a_page_or_config_and_the_models_are_shown(box):
    client, path, config_path = box
    client.post("/settings/vision", data=FULL)
    page = _page(client)
    for secret in (TOKEN, KEY):
        assert secret not in page and secret not in config_path.read_text(encoding="utf-8")
    form = _form(page)
    assert 'value="http://gate:8080"' in form and 'value="qwen4:35b"' in form
    assert re.search(r"<textarea[^>]*>a/b-vl:free\nc/d</textarea>", form)
    for name in ("gate_token", "openrouter_key"):
        (tag,) = re.findall(rf'<input [^>]*name="{name}"[^>]*>', form)
        assert "value=" not in tag
    assert path.stat().st_mode & 0o077 == 0


def test_a_blank_secret_keeps_the_stored_one_and_a_blank_address_forgets_it(box):
    client, path, _ = box
    client.post("/settings/vision", data=FULL)
    client.post("/settings/vision", data={**FULL, "gate_url": "", "gate_token": "",
                                          "openrouter_key": ""})
    got = vision.settings(path)
    assert [c["kind"] for c in got] == ["chat", "chat"], "no gate address, no gate"
    assert got[0]["token"] == KEY
    assert not vision.status(path)["gate_token_set"], "the next address would be sent it"


def test_remove_forgets_everything(box):
    client, path, _ = box
    client.post("/settings/vision", data=FULL)
    assert 'name="forget"' in _form(_page(client))
    client.post("/settings/vision", data={"forget": "1"})
    assert vision.settings(path) is None
    assert vision.status(path) == {"gate_url": "", "gate_model": "", "gate_token_set": False,
                                   "openrouter_key_set": False, "openrouter_models": [],
                                   "models": []}
    assert 'name="forget"' not in _form(_page(client))


@pytest.mark.parametrize("field,value", [("gate_url", "gate:8080"),
                                         ("gate_url", "http://me:pw@gate:8080"),
                                         ("gate_model", "two words"),
                                         ("gate_token", "short"),
                                         ("openrouter_key", "k k k k k k k k"),
                                         ("openrouter_models", "a/b\nbad name"),
                                         ("openrouter_models", "a/b\na/b"),
                                         ("openrouter_models", "\n".join(f"m/{n}" for n in range(11)))])
def test_a_value_refused_saves_nothing(box, field, value):
    client, path, _ = box
    client.post("/settings/vision", data=FULL)
    before = path.read_bytes()
    got = client.post("/settings/vision", data={**FULL, field: value})
    assert got.status_code == 400
    assert path.read_bytes() == before


def test_the_daemon_reads_the_models_from_the_settings_file(tmp_path):
    from reefarr.verify.daemon import Daemon

    class Cfg:
        credentials_file = str(tmp_path / ".credentials.json")
        verify_file = str(tmp_path / ".verify.json")

    d = Daemon.__new__(Daemon)
    d.cfg = Cfg()
    d._vision = None
    d.vision_for = lambda: vision.settings(vision.path_for(d.cfg.credentials_file))
    assert d.vision is None
    vision.save(vision.path_for(Cfg.credentials_file), openrouter_key=KEY,
                openrouter_models=["x/y:free"])
    assert [c["model"] for c in d.vision] == ["x/y:free"]
    d.vision = [{"model": "fixed"}]
    assert d.vision == [{"model": "fixed"}], "a model set on the daemon wins"
