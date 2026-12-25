"""Queue it says Queued only when the grab reached the file.

manualgrab.queue() returns None where _store() could not write, and
/grab/queue redirects to the Queued banner only for a key. Returning the key
whatever happened would tell the operator, with /config full or read-only, that
the fetch loop would pick it up within a few seconds when nothing has been
written. Drop it reports the same failure (test_grab_forget); this is the other write on the page.
"""

from __future__ import annotations

import logging
import re

from helpers import queued_grabs
from reefarr import manualgrab
from reefarr import web as web_module

from test_manualgrab import VIDEO, _mr_men, _probing
from test_web import _rendered, web_client  # noqa: F401

FORM = {
    "url": VIDEO, "video_title": "Mr Men, Mr Dizzy", "video_id": "x14GvmeM1hk",
    "duration": "437", "height": "480", "vcodec": "h264", "acodec": "aac",
    "source": "youtube", "player_client": "android",
    "tvdb_id": "81339", "episode": "2:6",
}


def _banners(body: str) -> list[tuple[str, str]]:
    """Every message the page leads with, in order, as (class, icon): Queued is
    the check-marked banner, the refusal the error."""
    head = _rendered(body).split("<h1>")[0]
    return re.findall(r'<p class="(banner|note|error)"><svg class="i"><use href="#i-([a-z-]+)">',
                      head)


def _grab(episode=6):
    return {"url": VIDEO, "tvdb_id": 81339, "season": 2, "episode": episode,
            "series_title": "Mr Men", "episode_title": "Mr Dizzy"}


def _replace_fails(monkeypatch):
    """/config full or read-only: the temp file may be written, the swap is not."""
    def refuse(src, dst):
        raise OSError("ro")
    monkeypatch.setattr(manualgrab.os, "replace", refuse)


def test_queue_says_whether_it_wrote(tmp_path, monkeypatch):
    path = tmp_path / "manual.json"

    assert manualgrab.queue(path, _grab()) == manualgrab.key_for(81339, 2, 6)

    _replace_fails(monkeypatch)
    assert manualgrab.queue(path, _grab(episode=7)) is None
    assert [g["episode"] for g in queued_grabs(path)] == [6], "the second never got in"


def test_queueing_that_cannot_write_is_not_queued(web_client, monkeypatch):
    client, config_path, _ = web_client
    _mr_men()
    _probing(monkeypatch)
    cfg = web_module.Config.load(config_path)
    _replace_fails(monkeypatch)

    resp = client.post("/grab/queue", data=FORM)

    assert resp.status_code == 500, "not the 302 to the Queued banner"
    assert _banners(resp.get_data(as_text=True)) == [("error", "x")]
    assert queued_grabs(cfg.manual_file) == []


def test_a_failed_queue_ignores_a_queued_param_aimed_at_it(web_client, monkeypatch):
    """The POST reads its own query string like any request, and a form on
    another page can aim one at ?queued=1."""
    client, config_path, _ = web_client
    _mr_men()
    _probing(monkeypatch)
    _replace_fails(monkeypatch)

    resp = client.post("/grab/queue?queued=1", data=FORM)

    assert resp.status_code == 500
    assert _banners(resp.get_data(as_text=True)) == [("error", "x")],         "no success banner beside the error"


def test_queueing_that_can_write_still_redirects_to_the_banner(web_client, monkeypatch):
    client, config_path, _ = web_client
    _mr_men()
    _probing(monkeypatch)
    cfg = web_module.Config.load(config_path)

    resp = client.post("/grab/queue", data=FORM)

    assert resp.status_code == 302 and resp.headers["Location"].endswith("/grab?queued=1")
    assert [g["episode"] for g in queued_grabs(cfg.manual_file)] == [6]
    assert _banners(client.get("/grab?queued=1").get_data(as_text=True)) == [("banner", "check")]


def test_a_record_that_cannot_write_names_the_file(tmp_path, monkeypatch, caplog):
    """Only the outcomes list is lost, so no banner; the log is where it shows."""
    path = tmp_path / "manual.json"
    _replace_fails(monkeypatch)

    with caplog.at_level(logging.WARNING):
        manualgrab.record(path, {"title": "x", "ok": True})

    assert any("manual.json" in r.getMessage() and "outcome" in r.getMessage()
               for r in caplog.records), [r.getMessage() for r in caplog.records]
