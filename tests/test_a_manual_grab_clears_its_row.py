"""After a manual grab imports, its episode's row says so rather than "no source has it".

The tracked-series rows are read from the status cache, and a manual grab deliberately
writes nothing there: an entry there is a claim about what a source found. So the row
went on saying "no source has it" until the next run (seen on
Mr Men S02E06). The grab's own outcome (manualgrab.outcomes) carries the episode's slot
now, and a "grabbed" one newer than the Run that wrote the row overlays it, as the
download queue's events already do.
"""

from __future__ import annotations

import json
import re
import time

from reefarr import manualgrab
from reefarr.statuscache import StatusStore

from test_web import _FakeSonarr, _result, web_client  # noqa: F401
from test_pump import clock, spawn  # noqa: F401


def _outcome(tmp_path, state, at, key=None):
    (tmp_path / "manual.json").write_text(json.dumps({"pending": {}, "outcomes": [{
        "url": "https://example.test/v", "series_title": "Already Configured", "season": 1,
        "episode": 1, "episode_title": "ep", "state": state, "detail": "x.mkv -> sonarr",
        "key": key or manualgrab.key_for(1, 1, 1), "at": at}]}), encoding="utf-8")


def _row(web_client, tmp_path):  # noqa: F811
    client, _, status_path = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]
    store = StatusStore(status_path)
    store.record(1, [_result(status="no-match", detail="no source has it")])
    store.save()
    return client


def _landed(body: str) -> list[str]:
    """The status cell's count of what landed: the number after the check mark."""
    return re.findall(r'<span><svg class="i ok" aria-hidden="true"><use href="#i-check"></use></svg>'
                      r'(\d+)', body)


def _later():
    return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() + 120))


def test_a_grab_newer_than_the_run_shows_on_the_row(web_client, tmp_path):  # noqa: F811
    client = _row(web_client, tmp_path)
    _outcome(tmp_path, "grabbed", _later())

    body = client.get("/").get_data(as_text=True)

    assert "no source has it" not in body, "the run's reason is no longer the row's"
    assert _landed(body) == ["1"], "it is counted with what landed"


def test_a_grab_older_than_the_run_leaves_it(web_client, tmp_path):  # noqa: F811
    client = _row(web_client, tmp_path)
    _outcome(tmp_path, "grabbed", "2001-01-01T00:00:00+00:00")

    assert "no source has it" in client.get("/").get_data(as_text=True)


def test_a_grab_that_failed_leaves_it(web_client, tmp_path):  # noqa: F811
    client = _row(web_client, tmp_path)
    _outcome(tmp_path, "failed", _later())

    assert "no source has it" in client.get("/").get_data(as_text=True)


def test_a_grab_of_another_episode_leaves_it(web_client, tmp_path):  # noqa: F811
    client = _row(web_client, tmp_path)
    _outcome(tmp_path, "grabbed", _later(), key=manualgrab.key_for(1, 1, 2))

    assert "no source has it" in client.get("/").get_data(as_text=True)


def test_the_outcome_carries_its_slot():
    from reefarr.runner import _slot_of
    assert _slot_of({"tvdb_id": 1, "season": 2, "episode": 6}) == manualgrab.key_for(1, 2, 6)
    assert _slot_of({"tvdb_id": "1", "season": 2, "episode": 6}) is None


def test_a_grabs_outcome_carries_its_slot_whichever_way_it_ends(tmp_path, monkeypatch):
    from test_manualgrab import _payload, _runner
    runner, _, _ = _runner(tmp_path, monkeypatch)

    grabbed = runner.run_manual(_payload())

    def blow_up(grab):
        raise ValueError("no")
    monkeypatch.setattr(runner, "grab_manual", blow_up)
    failed = runner.run_manual(_payload())

    assert grabbed["state"] == "grabbed"
    assert grabbed["key"] == failed["key"] == manualgrab.key_for(81339, 2, 6)


def test_the_download_queues_outcome_for_a_manual_grab_carries_its_slot(tmp_path, clock, spawn):
    from test_pump import open_pump, over_cap_entry, qcfg, seed_over_cap, stem_for
    cfg = qcfg(tmp_path)
    manual = over_cap_entry(kills=1, origin="manual", source_type=None, source="abciview",
                            video_id="ZW1234A001S00", stem=stem_for(5, "abciview"),
                            url="https://iview.abc.net.au/video/ZW1234A001S00")
    seed_over_cap(cfg, {"81189:2:5": manual})

    open_pump(cfg, clock, spawn).tick(cfg)

    outcomes = json.loads(cfg.manual_file.read_text(encoding="utf-8"))["outcomes"]
    assert [o["key"] for o in outcomes] == ["81189:2:5"]
