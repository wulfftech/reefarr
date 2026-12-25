"""What the Quality fallback page shows of stalled downloads it replaced.

Both queue checks share one list, Cleared downloads, and each row says why it was cleared: a magnet
that never got its metadata, or a download stalled with no progress that Sonarr had a better
release for. The stalled check's switch is config.yml's, and the page names it when it is off.
"""

from __future__ import annotations

import datetime as dt
import re

from test_fallback_page import NOW, _client, _facts, _iso, _markup, _pill, _row, _sections, _state
from test_settings_sonarr import settings_client  # noqa: F401
from test_web import web_client  # noqa: F401


def _cleared(**fields):
    row = {"at": _iso(NOW - dt.timedelta(minutes=3)), "release": "Salt.and.Pepper.Quiz.Night.S09E05.x265-GRPTWO",
           "series": "Salt & Pepper: Quiz Night", "codes": "S09E05",
           "added": _iso(NOW - dt.timedelta(days=40)), "indexer": "Indexer B (Prowlarr)",
           "searched": True, "detail": "blocklisted, grabbed Salt.and.Pepper.Quiz.Night.S09E05.720p.x265-GRPTHREE "
                                       "(17 seeders)", "kind": "stalled",
           "why": "stalled 3 days with no progress at 16%; 2 other releases, best 74 seeders"}
    row.update(fields)
    return row


def test_off_it_names_the_key_and_on_it_says_how_long(settings_client, tmp_path):  # noqa: F811
    client, config_path, state = _client(settings_client, tmp_path)
    _state(state)
    off = _markup(client.get("/fallback"))
    config_path.write_text(config_path.read_text(encoding="utf-8").replace(
        "fallback:\n  enabled: true",
        "fallback:\n  enabled: true\n  clear_stalled_downloads: true\n  stalled_hours: 72"),
        encoding="utf-8")
    on = _markup(client.get("/fallback"))
    assert '<span class="mono">' in _facts(off)[3], "off, the key that turns it on"
    assert '<span class="mono">' not in _facts(on)[3]
    assert re.findall(r"\d+", _facts(on)[3]) == ["72", "90", "2"], \
        "its hours, and the two limits on replacing"
    # on, the list of what it cleared is drawn, empty
    heads = {s.split("</h2>", 1)[0] for s in _sections(off)}
    (cleared,) = [s for s in _sections(on) if s.split("</h2>", 1)[0] not in heads]
    assert '<div class="empty">' in cleared and "<tbody>" not in cleared


def test_a_stalled_row_says_why_and_a_metadata_row_says_how_long(settings_client, tmp_path):  # noqa: F811
    client, _, state = _client(settings_client, tmp_path)
    _state(state, cleared=[
        _cleared(),
        _cleared(release="Harbour.S07E02.x265", series="Harbour", codes="S07E02", kind="metadata",
                 why="", added=_iso(NOW - dt.timedelta(minutes=37))),
    ])
    page = _markup(client.get("/fallback"))
    row = _row(page, "Salt.and.Pepper.Quiz.Night.S09E05.x265-GRPTWO")
    assert "Salt &amp; Pepper: Quiz Night" in row and "S09E05" in row
    assert "stalled 3 days with no progress at 16%; 2 other releases, best 74 seeders" in row.lower()
    assert "Salt.and.Pepper.Quiz.Night.S09E05.720p.x265-GRPTHREE (17 seeders)" in row
    assert _pill(row) == ("pill-grabbed", "check")
    row = _row(page, "Harbour.S07E02.x265")
    assert "S07E02" in row and "34 minutes" in row, "how long it waited for its metadata"
    assert _pill(row) == ("pill-grabbed", "check")
