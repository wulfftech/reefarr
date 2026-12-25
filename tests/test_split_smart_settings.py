"""The smart cut switch on the Settings page's episode splitter block.

It saves split.smart_cut beside the block's other three, and like them writes nothing when the
form says what the file already says: off is the default, so a form nobody ticked writes no
`smart_cut: false` into a config.yml that never had one.
"""

from __future__ import annotations

import reefarr.config as config_mod
from test_settings_sonarr import settings_client  # noqa: F401
from test_split_settings import _stored, _text
from test_web import web_client  # noqa: F401


def test_ticking_it_saves_it_and_the_loader_reads_it_back(settings_client):  # noqa: F811
    client, config_path = settings_client
    resp = client.post("/settings/split", data={"lead_seconds": "2", "split_hold_original": "1",
                                                "split_smart_cut": "1"})
    assert resp.status_code == 302
    assert _stored(config_path) == {"smart_cut": True}
    assert config_mod.Config.load(config_path).split.smart_cut is True
    # and unticked again, it says so, since the file now does
    client.post("/settings/split", data={"lead_seconds": "2", "split_hold_original": "1"})
    assert _stored(config_path) == {"smart_cut": False}


def test_left_unticked_it_writes_nothing(settings_client):  # noqa: F811
    client, config_path = settings_client
    before = config_path.read_bytes()
    client.post("/settings/split", data={"lead_seconds": "2", "split_hold_original": "1"})
    assert config_path.read_bytes() == before


def test_the_box_draws_what_config_yml_says(settings_client):  # noqa: F811
    client, config_path = settings_client
    card = _text(client.get("/settings")).split('id="split"')[1].split("</form>")[0]
    assert 'name="split_smart_cut" value="1"\n      >' in card.replace("\r\n", "\n")
    config_path.write_text(config_path.read_text(encoding="utf-8")
                           + "\nsplit:\n  smart_cut: true\n", encoding="utf-8")
    card = _text(client.get("/settings")).split('id="split"')[1].split("</form>")[0]
    assert 'name="split_smart_cut" value="1"\n      checked' in card.replace("\r\n", "\n")
