""".manage.json's writers write onto the file as it is now, not as they first read it.

The web container's Add button and the loop's weekly scan both write the stored scan
whole, each from a report it read earlier: the Add after a Sonarr round trip of
seconds, the scan after a catalogue walk and a resolve of minutes. Whichever wrote
second put back what it had read, so an Add landing as a scan finished put the old
scan back over the new one for a week, and an Add pressed during a scan was dropped
and its show offered again until the next one. Each test lands the other writer in
exactly that window.
"""

from __future__ import annotations

import json

from reefarr import catalogues, manage
from reefarr import web as web_module

from test_manage import _Sonarr, catalogue_of, cfg_for, report_with, show
from test_web import _manage_state, _row, web_client  # noqa: F401


def _on_disk(path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


_PRESS = {"ok": True, "title": "Hard Quiz", "tvdb_id": 5, "platform": "iview",
          "key": "hard-quiz", "at": "2026-10-21T09:00:00+00:00"}


# ── the Add button ──────────────────────────────────────────────────────────


def test_an_add_is_written_onto_the_scan_that_finished_while_it_waited(tmp_path):
    path = tmp_path / "manage.json"
    _manage_state(path, last_scan="2026-10-14T03:00:00+00:00")
    newer = _manage_state(path, last_scan="2026-10-21T03:00:00+00:00",
                          arrivals=[_row("gruen", "Gruen")])

    manage.remember_add(path, _PRESS)

    after = _on_disk(path)
    assert after["last_scan"] == newer["last_scan"]
    assert after["arrivals"] == newer["arrivals"]
    assert after["added"] == [_PRESS]


def test_an_add_keeps_the_adds_already_there(tmp_path):
    path = tmp_path / "manage.json"
    earlier = {**_PRESS, "key": "gruen", "at": "2026-10-20T09:00:00+00:00"}
    _manage_state(path, added=[earlier])

    manage.remember_add(path, _PRESS)

    assert _on_disk(path)["added"] == [earlier, _PRESS]


def test_the_add_button_writes_onto_a_scan_that_lands_during_the_sonarr_round_trip(
        web_client, tmp_path, monkeypatch):
    client, _, _ = web_client
    path = tmp_path / "manage.json"
    _manage_state(path, last_scan="2026-10-14T03:00:00+00:00",
                  absent=[_row("hard-quiz", "Hard Quiz")])
    landed = {}

    def add_to_sonarr(cfg, sonarr, row, config_path=None):
        # the loop's scan finishes while Sonarr is adding the series
        landed.update(_manage_state(path, last_scan="2026-10-21T03:00:00+00:00",
                                    absent=[_row("hard-quiz", "Hard Quiz")],
                                    arrivals=[_row("gruen", "Gruen")]))
        return {"ok": True, "title": "Hard Quiz", "tvdb_id": 5, "wired": False}

    monkeypatch.setattr(web_module.manage_module, "add_to_sonarr", add_to_sonarr)

    resp = client.post("/manage/add", data={"platform": "iview", "key": "hard-quiz"})

    assert resp.status_code == 302
    after = _on_disk(path)
    assert after["last_scan"] == landed["last_scan"]
    assert after["arrivals"] == landed["arrivals"]
    assert [(a["platform"], a["key"]) for a in after["added"]] == [("iview", "hard-quiz")]


# ── the scan ────────────────────────────────────────────────────────────────


def test_an_add_pressed_while_a_scan_walks_is_still_there_after_it(tmp_path, monkeypatch):
    cfg = cfg_for(tmp_path)
    path = cfg.manage.state_file
    walk = catalogue_of(show("hard-quiz"), show("gruen"))

    def walked_while_somebody_pressed_add(login, timeout):
        manage.remember_add(path, _PRESS)
        return walk(login, timeout)

    monkeypatch.setitem(catalogues.CATALOGUES, "iview", walked_while_somebody_pressed_add)

    report = manage.scan(cfg, _Sonarr())

    assert _on_disk(path)["added"] == [_PRESS]
    assert report["added"] == [_PRESS]


def test_a_scan_keeps_the_adds_it_started_with_once_each(tmp_path, monkeypatch):
    cfg = cfg_for(tmp_path)
    path = cfg.manage.state_file
    _manage_state(path, added=[_PRESS])
    monkeypatch.setitem(catalogues.CATALOGUES, "iview", catalogue_of(show("gruen")))

    manage.scan(cfg, _Sonarr())

    assert _on_disk(path)["added"] == [_PRESS]


def test_an_add_pressed_while_auto_source_wires_is_still_there_after_it(tmp_path, monkeypatch):
    cfg = cfg_for(tmp_path, auto_source=True)
    path = cfg.manage.state_file
    _manage_state(path)
    report = report_with()

    def wire(config_path, row, tracked):
        # a config.yml write takes long enough for somebody to press Add
        manage.remember_add(path, _PRESS)
        return manage.Wired(True, "iview")

    monkeypatch.setattr(manage, "wire", wire)
    monkeypatch.setattr(manage, "sourceable", lambda *a, **k: [
        {"for_title": "Gruen", "for_tvdb_id": 7, "platform": "iview", "key": "gruen",
         "tracked": False}])

    outcomes = manage.auto_source(cfg, _Sonarr(), report, tmp_path / "config.yml")

    assert [o["ok"] for o in outcomes] == [True]
    assert _on_disk(path)["added"] == [_PRESS]
