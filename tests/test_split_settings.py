"""The episode splitter's block on the Settings page: the switch, the lead and the held copy.

Its own form, as the fallback's is. The lead goes through the loader's own check, so the form
can't save what the loader would refuse, and nothing is written when anything is refused. A form
nobody changed writes nothing, the held copy included: it is on by default, and only an unticked
box that differs from what the file says is written.
"""

from __future__ import annotations

import re

import pytest

import reefarr.config as config_mod
from test_settings_sonarr import settings_client  # noqa: F401
from test_web import web_client  # noqa: F401


def _stored(config_path) -> dict:
    import ruamel.yaml
    return ruamel.yaml.YAML(typ="safe").load(config_path.read_text(encoding="utf-8")).get("split") or {}


def _text(resp) -> str:
    return resp.get_data(as_text=True)


def test_the_block_is_saved_and_the_loader_reads_it_back(settings_client):  # noqa: F811
    client, config_path = settings_client
    resp = client.post("/settings/split", data={"split_enabled": "1", "lead_seconds": "1.5"})
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/settings?block=split")
    # the held copy's box was left unticked, which is a real statement against its default
    assert _stored(config_path) == {"enabled": True, "lead_seconds": 1.5, "hold_original": False}
    loaded = config_mod.Config.load(config_path).split
    assert (loaded.enabled, loaded.lead_seconds, loaded.hold_original) == (True, 1.5, False)


def test_a_form_nobody_changed_writes_nothing(settings_client):  # noqa: F811
    client, config_path = settings_client
    before = config_path.read_bytes()
    resp = client.post("/settings/split", data={"lead_seconds": "2", "split_hold_original": "1"})
    assert resp.status_code == 302
    assert config_path.read_bytes() == before


@pytest.mark.parametrize("value, said", [
    ("11", "split.lead_seconds has to be a number from 0 to 10"),
    ("-1", "split.lead_seconds has to be a number from 0 to 10"),
    ("two", "split.lead_seconds has to be a number"),
])
def test_a_lead_the_loader_would_refuse_is_refused_and_nothing_written(settings_client, value, said):  # noqa: F811
    client, config_path = settings_client
    before = config_path.read_bytes()
    resp = client.post("/settings/split", data={"split_enabled": "1", "lead_seconds": value,
                                                "split_hold_original": "1"})
    assert resp.status_code == 400
    (error,) = re.findall(r'<p class="error">(.*?)</p>', _text(resp), re.S)
    assert said in error, "the loader's own reason"
    assert config_path.read_bytes() == before


def test_the_block_draws_what_config_yml_says(settings_client):  # noqa: F811
    client, config_path = settings_client
    config_path.write_text(config_path.read_text(encoding="utf-8")
                           + "\nsplit:\n  enabled: true\n  lead_seconds: 0.5\n  hold_original: false\n",
                           encoding="utf-8")
    page = _text(client.get("/settings"))
    card = page.split('id="split"')[1].split("</form>")[0]
    assert 'name="split_enabled" value="1"\n      checked' in card.replace("\r\n", "\n")
    assert 'value="0.5"' in card
    assert 'name="split_hold_original" value="1"\n      >' in card.replace("\r\n", "\n")


def _banners(client, url):
    return re.findall(r'<p class="banner">(.*?)</p>', _text(client.get(url)), re.S)


def test_saving_it_leaves_a_banner_of_its_own(settings_client):  # noqa: F811
    client, _ = settings_client
    (split,) = _banners(client, "/settings?block=split")
    assert not _banners(client, "/settings")
    assert not _banners(client, "/settings?block=<script>"), "only a block's own name"
