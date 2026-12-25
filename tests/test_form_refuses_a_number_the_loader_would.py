"""The series form never writes a listing number that Config.load refuses.

The form reads a source's catalogue_limit and catalogue_ttl_hours with int(),
which takes any number of digits, and Config.load holds each to its kind
(config.SOURCE_OPTIONS). catalogue_ttl_hours is read with float() by the runner,
and a float can't hold an int past about 1.8e308, so the loader refuses one that
long. Written by the form, it would make every page the config-refused page,
this form included, and the loop's next start a fatal first load: one POST from
anyone on the network, since the page has no login. So the form asks the
loader's own check before it writes, as the Settings page does for the download
queue's numbers (web._typed_number), and refuses the field by source.

Pinned both ways at the edges: what the form saves, Config.load loads, and what
the form refuses, Config.load refuses typed by hand.
"""

from __future__ import annotations

import re

import pytest

import reefarr.config as config_mod
from reefarr import configwriter

# names, never test functions, or they would be collected twice. See
# test_manage_season.py, which borrows the same fixture the same way.
from test_configwriter import _PYYAML
from test_web import _FakeSonarr, web_client  # noqa: F401

_URL = "https://www.youtube.com/@ZeeKayEducation"
# 10 ** 400: an int to the form's int(), and past what float() can hold
_PAST_A_FLOAT = "1" + "0" * 400


def _post(client, key: str, typed: str):
    """Series 1's edit form with one YouTube source and `typed` in its `key`
    field. confirm skips the listing check, as a second press of Save does, so
    a refusal here can only be the form's own."""
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "monitored": True}]
    return client.post("/series/1/edit", data={
        "source_count": "1", "s1_type": "youtube", "s1_value": _URL,
        f"s1_{key}": typed, "confirm": "1",
    })


@pytest.mark.parametrize("typed", [_PAST_A_FLOAT, "-" + _PAST_A_FLOAT],
                         ids=["positive", "negative"])
def test_a_ttl_too_large_to_read_is_refused_and_the_file_is_untouched(web_client, typed):
    client, config_path, _ = web_client
    before = config_path.read_bytes()

    resp = _post(client, "catalogue_ttl_hours", typed)

    assert resp.status_code == 400
    page = resp.get_data(as_text=True)
    assert len(re.findall(r'<p class="error">', page)) == 1
    field = re.search(r'<input[^>]*name="s1_catalogue_ttl_hours"[^>]*>', page).group(0)
    assert f'value="{typed}"' in field, "the field hands back what was typed, to be corrected"
    assert config_path.read_bytes() == before


def _by_hand(tmp_path, key: str, typed: str):
    """The same source with the same number, typed into a config.yml by hand."""
    path = tmp_path / "by-hand.yml"
    path.write_text(
        "sonarr:\n"
        "  url: http://sonarr.invalid\n"
        "series:\n"
        "  - tvdb_id: 1\n"
        "    sources:\n"
        "      - type: youtube\n"
        f"        url: {_URL}\n"
        f"        {key}: {typed}\n",
        encoding="utf-8")
    return path


@pytest.mark.skipif(_PYYAML is None, reason="PyYAML isn't installed")
@pytest.mark.parametrize("key, typed, saves", [
    ("catalogue_ttl_hours", "1" + "0" * 300, True),    # 1e300, which a float holds
    ("catalogue_ttl_hours", _PAST_A_FLOAT, False),
    ("catalogue_ttl_hours", "-" + _PAST_A_FLOAT, False),
    ("catalogue_limit", _PAST_A_FLOAT, True),          # the runner reads it with int()
], ids=["ttl-1e300", "ttl-1e400", "ttl-minus-1e400", "limit-1e400"])
def test_the_form_saves_what_the_loader_loads_and_refuses_what_it_refuses(
        web_client, tmp_path, monkeypatch, key, typed, saves):
    """With the parser that reads config.yml, in the loader and in the writer's
    read-back."""
    client, config_path, _ = web_client
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod, "yaml", _PYYAML)
    monkeypatch.setattr(configwriter, "yaml", _PYYAML)

    resp = _post(client, key, typed)

    if saves:
        assert resp.status_code == 302
        written = config_mod.Config.load(config_path).series[0].sources[0].options[key]
        assert written == int(typed)
    else:
        assert resp.status_code == 400
        with pytest.raises(SystemExit, match=rf"source 1 \(youtube\): {key}: has to be"):
            config_mod.Config.load(_by_hand(tmp_path, key, typed))
