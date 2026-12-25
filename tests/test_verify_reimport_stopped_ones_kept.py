"""A reimport that stopped stays on its series' page until it is dismissed, whatever runs after it:
an episode may be without its file, and its report is where that is said."""

from __future__ import annotations

import re

from reefarr.verify import state
from test_settings_sonarr import settings_client  # noqa: F401
from test_verify_page import NOW, _asks, _client, _text, _write
from test_verify_reimport import SWAPPED, _checked, _reimport, rbox  # noqa: F401
from test_web import web_client  # noqa: F401


def _state(box):  # noqa: F811
    return state.read(box.d.cfg.verify_file)


def _stops(box, *pairs):  # noqa: F811
    box.sonarr.result = "failed"
    _reimport(box, *pairs)
    box.sonarr.result = "successful"


def test_a_stopped_jobs_report_outlives_the_job_after_it(rbox):  # noqa: F811
    _checked(rbox, SWAPPED)
    _stops(rbox, (903, 503), (904, 504))
    first = _state(rbox)["reimport"]
    rbox.clock.now = rbox.clock.now.replace(minute=30)
    # one that ends well, then one that is refused
    _reimport(rbox, (903, 503), (904, 504))
    assert _state(rbox)["reimport"] is None and _state(rbox)["stopped"] == [first]
    _reimport(rbox, (901, 503))
    assert _state(rbox)["stopped"] == [first]


def test_two_that_stopped_are_both_kept_and_each_is_dismissed_alone(rbox):  # noqa: F811
    _checked(rbox, SWAPPED)
    _stops(rbox, (903, 503), (904, 504))
    rbox.clock.now = rbox.clock.now.replace(minute=30)
    _stops(rbox, (903, 503), (904, 504))
    old, new = _state(rbox)["stopped"][0], _state(rbox)["reimport"]
    assert old["started"] < new["started"]
    path = state.asks_path(rbox.d.cfg.verify_file)
    assert state.ask(path, "dismiss", state.reimport_job(new), NOW)
    rbox.d.step()
    assert _state(rbox)["reimport"] is None and _state(rbox)["stopped"] == [old]
    assert state.ask(path, "dismiss", state.reimport_job(old), NOW)
    rbox.d.step()
    assert _state(rbox)["stopped"] == []
    assert (rbox.staging / ".reimport").exists(), "what is in staging is the operator's"


def test_a_job_that_is_running_is_not_dismissed(tmp_path):
    store = state.Store(tmp_path / ".verify.json", clock=lambda: NOW)
    store.reimport_began(series_id=77, title="", state="running", step="import", said="",
                         started=NOW.isoformat(), moves=[], report=[])
    store.dismiss(state.reimport_job(store.data["reimport"]))
    assert store.data["reimport"] is not None


# ── the page ─────────────────────────────────────────────────────────────────


def _two_stopped(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path)
    _write(verify_file)
    store = state.Store(verify_file, clock=lambda: NOW)
    for sid, day, said in ((78, 1, "arthur"), (77, 2, "one"), (77, 3, "two")):
        store.reimport_began(series_id=sid, title="", state="stopped", step="import", said=said,
                             started=f"2026-12-0{day}T01:00:00+00:00", moves=[], report=[])
    return client, verify_file


def _jobs(page):
    return re.findall(r'name="job" value="([^"]*)"', page)


def test_every_one_of_the_series_is_listed_newest_first(settings_client, tmp_path):  # noqa: F811
    client, _ = _two_stopped(settings_client, tmp_path)
    page = _text(client.get("/verify/77"))
    assert page.count('data-label="Reimport"') == 2 == len(_jobs(page))
    assert page.index("import: two") < page.index("import: one") and "arthur" not in page


def test_a_dismissed_one_leaves_the_page_at_once(settings_client, tmp_path):  # noqa: F811
    client, verify_file = _two_stopped(settings_client, tmp_path)
    two, one = _jobs(_text(client.get("/verify/77")))
    assert client.post("/verify/77/reimport/dismiss", data={"job": two}).status_code == 303
    assert _asks(verify_file)["dismiss"] == [two]
    assert _jobs(_text(client.get("/verify/77"))) == [one]


def test_only_one_of_the_series_own_can_be_dismissed(settings_client, tmp_path):  # noqa: F811
    client, verify_file = _two_stopped(settings_client, tmp_path)
    (theirs,) = _jobs(_text(client.get("/verify/78")))
    for job in (theirs, "77:1", "", None, "77"):
        client.post("/verify/77/reimport/dismiss", data={"job": job} if job is not None else {})
    assert _asks(verify_file)["dismiss"] == []
