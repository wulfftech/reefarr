"""The files Settings keeps its services' addresses and secrets in, in the hostile-state-file matrix
(hostile.py): .plex.json, .bazarr.json and .vision.json, all beside the credentials file.

Each is written by the web UI and read by it and by the verify process. Whatever a hand edit puts in
one, a value of the wrong kind is no value, the good ones beside it are kept, Settings draws, and the
next save writes. The secrets here are dummies, and none is in a page's status.
"""

from __future__ import annotations

import json

import pytest

from hostile import Family, assert_holds, run_matrix
from reefarr import bazarr, plex, plexauth
from reefarr.verify import vision
from test_hostile_caches import _get_ok
from test_settings_sonarr import settings_client  # noqa: F401
from test_web import web_client  # noqa: F401

SECRET = "dummysecret0123456789"


class _Down:
    """A Plex server that never answers."""

    def get(self, *args, **kwargs):
        raise ConnectionError("down")


@pytest.fixture
def pages(settings_client, tmp_path, monkeypatch):  # noqa: F811
    """Settings over a config.yml whose credentials file is in tmp_path, .env naming none of them."""
    for name in ("PLEX_URL", "PLEX_TOKEN", "BAZARR_URL", "BAZARR_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    client, config_path = settings_client
    config_path.write_text(config_path.read_text(encoding="utf-8")
                           + f"\ncredentials_file: {(tmp_path / 'credentials.json').as_posix()}\n",
                           encoding="utf-8")
    return lambda: _get_ok(client, "/settings")


def _no_secret(status) -> None:
    assert SECRET not in json.dumps(status)


def _family(name, path, module, write, check, use, pages, touches):
    return Family(name=name, path=path, write=write,
                  read=lambda p: {"data": module._read(p), "status": module.status(p)},
                  check=lambda got: (_no_secret(got["status"]), check(got)), use=use, pages=pages,
                  parts=lambda got: got["data"], touches=touches)


def test_the_plex_account_survives_the_matrix(pages, tmp_path):
    path = plexauth.path_for(tmp_path / "credentials.json")

    def write():
        plexauth._write(path, {"client_id": "0b3c1f3e-1111-4222-8333-444455556666", "token": SECRET,
                               "server": {"name": "Home", "url": "http://10.0.0.5:32400",
                                          "machine": "abc123"}})

    def check(got):
        data = got["data"]
        assert set(data) <= {"client_id", "token", "server"}
        assert "server" not in data or ("token" in data and all(
            isinstance(v, str) for v in data["server"].values()))
        assert got["status"]["signed_in"] is ("token" in data)

    def use(got):
        assert plex.Links(path, env={}, session=_Down()).episodes(77, wait=5) == {}
        assert plexauth.client_id(path)
        plexauth.clear(path)
        assert plexauth.status(path, {})["signed_in"] is False

    # the server is the token's: without the token there is none to ask it with
    result = run_matrix(_family("plex", path, plexauth, write, check, use, pages,
                                lambda doc, p: {p[0]} | ({"server"} if p[0] == "token" else set())))
    assert_holds(result)
    assert set(plexauth._read(path)) == {"client_id", "token", "server"}


def test_the_bazarr_settings_survive_the_matrix(pages, tmp_path):
    path = bazarr.path_for(tmp_path / "credentials.json")

    def check(got):
        assert set(got["data"]) <= {"url", "key"}
        assert "url" not in got["data"] or bazarr.url_ok(got["data"]["url"])
        assert "key" not in got["data"] or bazarr.key_ok(got["data"]["key"])

    def use(got):
        assert (bazarr.configured(path, {}) is not None) == (set(got["data"]) == {"url", "key"})
        bazarr.save(path, url="http://bazarr:6767", key=SECRET)
        assert bazarr.settings(path, {}) == {"url": "http://bazarr:6767", "key": SECRET}

    result = run_matrix(_family("bazarr", path, bazarr,
                                lambda: bazarr.save(path, url="http://10.0.0.6:6767", key=SECRET),
                                check, use, pages, lambda doc, p: {p[0]}))
    assert_holds(result)
    assert set(bazarr._read(path)) == {"url", "key"}


def test_the_vision_settings_survive_the_matrix(pages, tmp_path):
    path = vision.path_for(tmp_path / "credentials.json")
    fields = {"gate_url": "http://10.0.0.7:11434", "gate_model": "qwen3-vl:8b", "gate_token": SECRET,
              "openrouter_key": SECRET + "2", "openrouter_models": ["some/model:free", "other/model"]}

    def check(got):
        data = got["data"]
        assert set(data) <= set(fields)
        assert all(vision.model_ok(m) for m in data.get("openrouter_models", []))

    def use(got):
        for conf in vision.settings(path) or []:
            assert conf["url"] and vision.model_ok(conf["model"]) and isinstance(conf["token"], str)
        vision.save(path, **fields)
        assert len(vision.settings(path)) == 3

    result = run_matrix(_family("vision", path, vision, lambda: vision.save(path, **fields),
                                check, use, pages, lambda doc, p: {p[0]}))
    assert_holds(result)
    assert set(vision._read(path)) == set(fields)
