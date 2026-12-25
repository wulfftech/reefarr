"""What the Quality fallback page shows of torrents stuck at "downloading metadata".

The switch is config.yml's (`fallback.clear_metadata_stalls`), and there is no field for it on the
Settings page, so the page names the key when it is off. What was cleared comes from
.fallback.json, which the fallback container writes as it clears each one.
"""

from __future__ import annotations

import datetime as dt

from reefarr.config import Config
from test_fallback_page import NOW, _client, _facts, _iso, _markup, _pill, _row, _sections, _state
from test_settings_sonarr import settings_client  # noqa: F401
from test_web import web_client  # noqa: F401


def _cleared(**fields):
    row = {"at": _iso(NOW - dt.timedelta(minutes=3)), "release": "Harbour.S02.720p.x265",
           "series": "Harbour", "codes": "S02E01–S02E06",
           "added": _iso(NOW - dt.timedelta(minutes=43)), "indexer": "Indexer E (Prowlarr)",
           "searched": True, "detail": "blocklisted, searching again"}
    row.update(fields)
    return row


def test_off_it_names_the_key_and_on_it_says_how_long_and_when_it_last_looked(settings_client, tmp_path):  # noqa: F811
    client, config_path, state = _client(settings_client, tmp_path)
    checked = _iso(NOW - dt.timedelta(minutes=2))
    _state(state, stalls_checked=checked)
    off = _markup(client.get("/fallback"))
    config_path.write_text(config_path.read_text(encoding="utf-8").replace(
        "fallback:\n  enabled: true",
        "fallback:\n  enabled: true\n  clear_metadata_stalls: true\n  metadata_minutes: 45"),
        encoding="utf-8")
    on = _markup(client.get("/fallback"))
    assert '<span class="mono">' in _facts(off)[2], "off, the key that turns it on"
    assert '<span class="mono">' not in _facts(on)[2]
    assert "45" in _facts(on)[2] and f'datetime="{checked}"' in _facts(on)[2], \
        "how long it waits, and when it last looked at the queue"
    # on, the list of what it cleared is drawn, empty
    heads = {s.split("</h2>", 1)[0] for s in _sections(off)}
    (cleared,) = [s for s in _sections(on) if s.split("</h2>", 1)[0] not in heads]
    assert '<div class="empty">' in cleared and "<tbody>" not in cleared


def test_each_cleared_download_says_how_long_it_sat_and_what_came_of_it(settings_client, tmp_path):  # noqa: F811
    client, _, state = _client(settings_client, tmp_path,
                               block="enabled: true\n  clear_metadata_stalls: true")
    _state(state, cleared=[
        _cleared(),
        _cleared(release="Salt.and.Pepper.Quiz.Night.S09E06.1080p.x265-GRPTWO",
                 series="Salt & Pepper: Quiz Night", codes="S09E06",
                 added=_iso(NOW - dt.timedelta(days=39, minutes=10)), searched=False,
                 detail="blocklisted, but the search failed: TimeoutError"),
    ])
    page = _markup(client.get("/fallback"))
    row = _row(page, "Harbour.S02.720p.x265")
    assert all(f in row for f in ("Harbour", "S02E01–S02E06", "40 minutes")), "how long it sat"
    assert _pill(row) == ("pill-grabbed", "check") and "searching again" in row.lower()
    row = _row(page, "Salt.and.Pepper.Quiz.Night.S09E06.1080p.x265-GRPTWO")
    assert all(f in row for f in ("Salt &amp; Pepper: Quiz Night", "S09E06", "39 days"))
    assert _pill(row) == ("pill-failed", "x") and "the search failed: TimeoutError" in row


def test_what_it_cleared_stays_listed_after_it_is_switched_off(settings_client, tmp_path):  # noqa: F811
    client, _, state = _client(settings_client, tmp_path)
    _state(state, cleared=[_cleared()])
    assert _row(_markup(client.get("/fallback")), '<span class="mono break">Harbour.S02.720p.x265</span>')


def test_whatever_a_cleared_row_holds_is_escaped(settings_client, tmp_path):  # noqa: F811
    client, _, state = _client(settings_client, tmp_path)
    _state(state, cleared=[_cleared(release="<script>alert(1)</script>",
                                     series="<img src=x onerror=alert(1)>")])
    page = client.get("/fallback").get_data(as_text=True)
    assert "<script>alert(1)" not in page and "<img src=x" not in page


def test_a_settings_save_leaves_the_switch_where_config_yml_put_it(settings_client):  # noqa: F811
    """The Settings card has no field for it, and saving the card must not take it out."""
    client, config_path = settings_client
    config_path.write_text(config_path.read_text(encoding="utf-8")
                           + "\nfallback:\n  enabled: true\n  clear_metadata_stalls: true\n"
                             "  metadata_minutes: 45\n", encoding="utf-8")
    resp = client.post("/settings/fallback", data={"fallback_enabled": "1", "grace_days": "2",
                                                   "window_days": "45", "max_grabs": "10",
                                                   "run_at": "4:15"})
    assert resp.status_code == 302
    spec = Config.load(config_path).fallback
    assert (spec.clear_metadata_stalls, spec.metadata_minutes, spec.grace_days) == (True, 45, 2)
