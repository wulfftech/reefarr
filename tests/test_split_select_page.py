"""The series page lists its proposed files with a box each, and acts on the ones ticked.

Approve leaves one ask a file in one write; Ignore and Restore change split.series.<tvdb>.leave_out
in one config.yml write. Every `file` value is hostile: ids are bounded ASCII digits, a digest is the
stored one or the file is dropped, and a file the series does not hold is no file.
"""

from __future__ import annotations

import re

import pytest

import reefarr.web as web_mod
from reefarr.split import state
from test_settings_sonarr import settings_client  # noqa: F401
from test_split_page import _asks, _boxes, _client, _stored, _text
from test_split_state import DIGEST, NOW, _file, _series
from test_web import web_client  # noqa: F401

D2, D3 = "b" * 64, "c" * 64


def _files(by_id=None):
    """Three proposed files, each with a digest of its own, and one the splitter has not proposed."""
    out = []
    for fid, digest in ((116547, DIGEST), (116548, D2), (116549, D3)):
        out.append({**_file(fid), "ident": f"5x{fid - 116529}-{fid - 116528}", "digest": digest,
                    **(by_id or {}).get(fid, {})})
    out.append(_file(116550, proposed=False))
    return out


def _put(split_file, files=None, **series):
    store = state.Store(split_file, clock=lambda: NOW)
    store.series(295, _series(files=files or _files(), **series))
    store.state("idle")


def _form(page, form_id):
    return page.split(f'id="{form_id}"', 1)[1].split("</form>", 1)[0]


def _rows(html):
    return re.findall(r"<tr>(.*?)</tr>", html, re.S)


def _box_values(html):
    return re.findall(r'<input type="checkbox" class="pick-box" name="file" value="([^"]+)"', html)


# ── the page ─────────────────────────────────────────────────────────────────


def test_every_proposed_file_has_a_box_carrying_its_id_and_digest(settings_client, tmp_path):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path)
    _put(split_file)
    form = _form(_text(client.get("/split/295")), "proposal-picks")
    assert _box_values(form) == [f"116547:{DIGEST}", f"116548:{D2}", f"116549:{D3}"]
    assert 'class="pick-all"' in form, "a select-all, in the head"
    assert "<thead><tr><th class=\"pick\">" in form, "the box column is the first"
    for row in _rows(form)[1:]:
        assert row.lstrip().startswith('<td class="pick">'), "and the first cell of each row"


def test_the_boxes_and_both_actions_are_in_one_form_that_posts_to_approve(settings_client, tmp_path):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path)
    _put(split_file)
    page = _text(client.get("/split/295"))
    opening = re.search(r'<form method="post" class="picks" id="proposal-picks" action="([^"]+)"', page)
    assert opening.group(1) == "/split/295/approve"
    form = _form(page, "proposal-picks")
    buttons = re.findall(r"<button([^>]*)>", form)
    assert len(buttons) == 2
    assert all('type="submit"' in b and "pick-act" in b for b in buttons)
    assert [re.search(r'formaction="([^"]+)"', b).group(1) if "formaction" in b else None
            for b in buttons] == [None, "/split/295/ignore"], "Split is the form's own action"
    assert form.index("pick-bar") < form.index("<table"), "the bar sits above the table"


def test_the_old_buttons_are_gone(settings_client, tmp_path):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path)
    _put(split_file)
    page = _text(client.get("/split/295"))
    assert "leave_out" not in page and 'name="digest"' not in page and 'name="file_id"' not in page
    assert page.count('action="/split/295/approve"') == 1, "one form posts to approve"
    assert 'action="/split/295/withdraw"' not in page, "nothing approved yet to withdraw"
    assert 'action="/split/295/propose"' in page, "Refresh stays"


def test_a_queued_file_has_a_pill_and_no_box(settings_client, tmp_path):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path)
    _put(split_file, state="approved", approved=DIGEST, approved_files={116548: D2})
    page = _text(client.get("/split/295"))
    form = _form(page, "proposal-picks")
    assert _box_values(form) == [f"116547:{DIGEST}", f"116549:{D3}"]
    (row,) = [r for r in _rows(form) if "5x19-20" in r]
    assert 'class="pill"' in row and '<use href="#i-clock">' in row
    assert "<input" not in row
    assert 'action="/split/295/withdraw"' in page, "Withdraw Approval stays"


def test_a_file_in_flight_has_its_own_pill_and_no_box(settings_client, tmp_path):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path)
    store = state.Store(split_file, clock=lambda: NOW)
    store.series(295, _series(files=_files(), state="splitting", approved=DIGEST,
                              approved_files={116547: DIGEST, 116548: D2}))
    store.flight(295, 116547, "5x18-19")
    form = _form(_text(client.get("/split/295")), "proposal-picks")
    assert _box_values(form) == [f"116549:{D3}"]
    (flying,) = [r for r in _rows(form) if "5x18-19" in r]
    (queued,) = [r for r in _rows(form) if "5x19-20" in r]
    assert '<use href="#i-play">' in flying and 'pill-new' in flying
    assert '<use href="#i-clock">' in queued and 'pill-new' not in queued
    assert "<input" not in flying and "<input" not in queued


def test_an_ignored_file_is_in_the_ignored_list_and_not_the_proposal(settings_client, tmp_path):  # noqa: F811
    client, config_path, split_file = _client(settings_client, tmp_path)
    _put(split_file, files=_files({116548: {"left_out": True}}))
    page = _text(client.get("/split/295"))
    assert _box_values(_form(page, "proposal-picks")) == [f"116547:{DIGEST}", f"116549:{D3}"]
    ignored = _form(page, "ignored-picks")
    assert 'action="/split/295/restore"' in page.split('id="ignored-picks"', 1)[1][:200]
    assert _box_values(ignored) == ["116548"], "an ignored file is restored by its id alone"
    assert "5x19-20" in ignored and "5x19-20" not in _form(page, "proposal-picks")


def test_no_ignored_files_no_ignored_list(settings_client, tmp_path):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path)
    _put(split_file)
    assert "ignored-picks" not in _text(client.get("/split/295"))


def test_a_series_with_everything_queued_offers_no_selection(settings_client, tmp_path):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path)
    _put(split_file, files=_files()[:1], state="approved", approved=DIGEST,
         approved_files={116547: DIGEST})
    form = _form(_text(client.get("/split/295")), "proposal-picks")
    assert "pick-bar" not in form and "pick-all" not in form and "pick-box" not in form


def test_a_series_with_no_tvdb_cannot_ignore(settings_client, tmp_path):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path)
    _put(split_file, tvdb=None)
    form = _form(_text(client.get("/split/295")), "proposal-picks")
    assert "/split/295/ignore" not in form and len(re.findall(r"<button", form)) == 1


@pytest.mark.parametrize("query, count", [("n=3", "3"), ("n=1", "1"), ("n=0", "0"), ("n=-4", "0"),
                                          ("n=abc", "0"), ("n=99999999999999", "0")])
@pytest.mark.parametrize("done", ["approve", "ignore", "restore"])
def test_the_banner_says_how_many_and_never_echoes_what_it_was_given(settings_client, tmp_path,  # noqa: F811
                                                                    done, query, count):
    client, _, split_file = _client(settings_client, tmp_path)
    _put(split_file)
    (banner,) = _boxes(_text(client.get(f"/split/295?done={done}&{query}")), "banner")
    assert re.findall(r"\d+", banner) == [count]


@pytest.mark.parametrize("done", ["changed", "none"])
def test_a_refusal_is_a_note_and_not_a_banner(settings_client, tmp_path, done):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path)
    _put(split_file)
    page = _text(client.get(f"/split/295?done={done}"))
    assert len(_boxes(page, "note")) == 1 and not _boxes(page, "banner")


def test_the_page_is_the_same_with_the_banner_words_apart(settings_client, tmp_path):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path)
    _put(split_file)
    texts = {done: _boxes(_text(client.get(f"/split/295?done={done}&n=2")), "banner")
             for done in ("approve", "ignore", "restore")}
    assert len({t[0] for t in texts.values()}) == 3, "each action says its own thing"


# ── approve ──────────────────────────────────────────────────────────────────


def test_each_ticked_file_is_one_ask_in_one_write(settings_client, tmp_path, monkeypatch):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path)
    _put(split_file)
    writes = []
    real = state._store_asks
    monkeypatch.setattr(state, "_store_asks", lambda p, d: writes.append(1) or real(p, d))
    resp = client.post("/split/295/approve",
                       data={"file": [f"116547:{DIGEST}", f"116549:{D3}"]})
    assert resp.status_code == 303
    assert resp.headers["Location"].endswith("/split/295?done=approve&n=2")
    assert _asks(split_file)["approve_files"] == [f"295:116547:{DIGEST}", f"295:116549:{D3}"]
    assert not _asks(split_file)["approve"], "never the series-wide ask"
    assert len(writes) == 1


def test_a_file_that_changed_is_not_asked_for_and_the_rest_are(settings_client, tmp_path):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path)
    _put(split_file)
    resp = client.post("/split/295/approve", data={"file": [f"116547:{'f' * 64}", f"116548:{D2}"]})
    assert resp.headers["Location"].endswith("?done=approve&n=1")
    assert _asks(split_file)["approve_files"] == [f"295:116548:{D2}"]


@pytest.mark.parametrize("value", [f"116547:{'f' * 64}", "116547:", "116547", f"116547:{DIGEST.upper()}",
                                   f"116547:{DIGEST} ", f"116547:{D2}"])
def test_only_changed_files_say_the_proposal_changed(settings_client, tmp_path, value):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path)
    _put(split_file)
    resp = client.post("/split/295/approve", data={"file": value})
    assert resp.headers["Location"].endswith("/split/295?done=changed")
    assert not any(_asks(split_file).values())


def test_nothing_ticked_asks_nothing_and_says_so(settings_client, tmp_path):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path)
    _put(split_file)
    resp = client.post("/split/295/approve")
    assert resp.headers["Location"].endswith("/split/295?done=none")
    assert not any(_asks(split_file).values())


@pytest.mark.parametrize("value", [
    f"999999:{DIGEST}",              # a file the series does not hold
    f"116550:{DIGEST}",              # one that is not proposed
    f"0116547:{DIGEST}", f"-1:{DIGEST}", f"１１６５４７:{DIGEST}", f" 116547:{DIGEST}",
    f"116547 :{DIGEST}", f"{'9' * 5000}:{DIGEST}", "", ":", "::", "x:y:z", "../../x:" + DIGEST,
    "116547\x00:" + DIGEST,
])
def test_a_value_that_names_no_proposed_file_is_dropped(settings_client, tmp_path, value):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path)
    _put(split_file)
    resp = client.post("/split/295/approve", data={"file": value})
    assert resp.status_code == 303 and resp.headers["Location"].endswith("?done=none")
    assert not any(_asks(split_file).values())


def test_a_file_already_queued_or_ignored_is_not_asked_again(settings_client, tmp_path):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path)
    _put(split_file, files=_files({116549: {"left_out": True}}), state="approved",
         approved=DIGEST, approved_files={116548: D2})
    resp = client.post("/split/295/approve",
                       data={"file": [f"116548:{D2}", f"116549:{D3}", f"116547:{DIGEST}"]})
    assert resp.headers["Location"].endswith("?done=approve&n=1")
    assert _asks(split_file)["approve_files"] == [f"295:116547:{DIGEST}"]


def test_the_same_file_ticked_twice_is_one_ask(settings_client, tmp_path):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path)
    _put(split_file)
    resp = client.post("/split/295/approve", data={"file": [f"116547:{DIGEST}"] * 3})
    assert resp.headers["Location"].endswith("?done=approve&n=1")
    assert _asks(split_file)["approve_files"] == [f"295:116547:{DIGEST}"]


def test_no_more_values_are_read_than_the_asks_file_keeps(settings_client, tmp_path, monkeypatch):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path)
    _put(split_file)
    monkeypatch.setattr(state, "MAX_FILE_ASKS", 2)
    resp = client.post("/split/295/approve", data={"file": [f"116547:{DIGEST}", f"116548:{D2}",
                                                            f"116549:{D3}"]})
    assert resp.headers["Location"].endswith("?done=approve&n=2")


def test_an_approval_is_refused_while_the_splitter_is_off(settings_client, tmp_path):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path, "enabled: false")
    _put(split_file)
    resp = client.post("/split/295/approve", data={"file": f"116547:{DIGEST}"})
    assert resp.headers["Location"].endswith("?done=off")
    assert not any(_asks(split_file).values())


def test_an_unknown_series_is_not_found(settings_client, tmp_path):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path)
    _put(split_file)
    for action in ("approve", "ignore", "restore"):
        assert client.post(f"/split/999/{action}", data={"file": "116547"}).status_code == 404


# ── ignore and restore ───────────────────────────────────────────────────────


def _count_writes(monkeypatch):
    writes = []
    real = web_mod.update_split_series
    monkeypatch.setattr(web_mod, "update_split_series", lambda *a, **k: writes.append(a) or real(*a, **k))
    return writes


def test_the_files_ticked_are_ignored_in_one_write(settings_client, tmp_path, monkeypatch):  # noqa: F811
    client, config_path, split_file = _client(settings_client, tmp_path)
    _put(split_file)
    writes = _count_writes(monkeypatch)
    resp = client.post("/split/295/ignore", data={"file": [f"116547:{DIGEST}", f"116549:{D3}"]})
    assert resp.status_code == 303 and resp.headers["Location"].endswith("/split/295?done=ignore&n=2")
    assert _stored(config_path)["series"] == {76271: {"leave_out": [116547, 116549]}}
    assert len(writes) == 1


def test_ignoring_keeps_what_was_already_ignored_and_the_rule(settings_client, tmp_path):  # noqa: F811
    client, config_path, split_file = _client(
        settings_client, tmp_path,
        "enabled: true\n  series:\n    76271:\n      rule: fixed\n      at: 700\n      leave_out: [116549]")
    _put(split_file, files=_files({116549: {"left_out": True}}))
    client.post("/split/295/ignore", data={"file": f"116547:{DIGEST}"})
    assert _stored(config_path)["series"] == {76271: {"rule": "fixed", "at": 700,
                                                       "leave_out": [116549, 116547]}}


def test_a_file_is_ignored_once(settings_client, tmp_path):  # noqa: F811
    client, config_path, split_file = _client(settings_client, tmp_path)
    _put(split_file)
    client.post("/split/295/ignore", data={"file": [f"116547:{DIGEST}", f"116547:{DIGEST}", "116547"]})
    assert _stored(config_path)["series"] == {76271: {"leave_out": [116547]}}


def test_the_files_ticked_are_restored_in_one_write(settings_client, tmp_path, monkeypatch):  # noqa: F811
    client, config_path, split_file = _client(
        settings_client, tmp_path, "enabled: true\n  series:\n    76271:\n      leave_out: [116547, 116548, 116549]")
    _put(split_file, files=_files({116547: {"left_out": True}, 116548: {"left_out": True},
                                   116549: {"left_out": True}}))
    writes = _count_writes(monkeypatch)
    resp = client.post("/split/295/restore", data={"file": ["116547", "116549"]})
    assert resp.headers["Location"].endswith("/split/295?done=restore&n=2")
    assert _stored(config_path)["series"] == {76271: {"leave_out": [116548]}}
    assert len(writes) == 1


def test_restoring_the_last_ignored_file_leaves_no_entry(settings_client, tmp_path):  # noqa: F811
    client, config_path, split_file = _client(settings_client, tmp_path)
    _put(split_file)
    client.post("/split/295/ignore", data={"file": f"116547:{DIGEST}"})
    client.post("/split/295/restore", data={"file": "116547"})
    assert not (_stored(config_path).get("series") or {}), "nothing ignored and middle is no entry"


@pytest.mark.parametrize("value", ["999999", "x", "", "１１６５４７", "116547 ", "0116547", "-1",
                                   "9" * 5000, "../../x", "116550", "116547\x00"])
def test_a_value_that_names_no_file_to_change_writes_nothing(settings_client, tmp_path, value):  # noqa: F811
    client, config_path, split_file = _client(
        settings_client, tmp_path, "enabled: true\n  series:\n    76271:\n      leave_out: [116548]")
    _put(split_file, files=_files({116548: {"left_out": True}}))
    before = config_path.read_bytes()
    for action in ("ignore", "restore"):
        resp = client.post(f"/split/295/{action}", data={"file": value})
        assert resp.status_code == 303 and resp.headers["Location"].endswith("?done=none"), action
    assert config_path.read_bytes() == before


def test_a_file_that_is_not_ignored_cannot_be_restored_nor_one_ignored_ignored_again(settings_client, tmp_path):  # noqa: F811
    client, config_path, split_file = _client(
        settings_client, tmp_path, "enabled: true\n  series:\n    76271:\n      leave_out: [116548]")
    _put(split_file, files=_files({116548: {"left_out": True}}))
    before = config_path.read_bytes()
    assert client.post("/split/295/restore", data={"file": "116547"}).headers["Location"].endswith("none")
    assert client.post("/split/295/ignore", data={"file": f"116548:{D2}"}).headers["Location"].endswith("none")
    assert config_path.read_bytes() == before


def test_ignoring_nothing_ticked_says_so(settings_client, tmp_path):  # noqa: F811
    client, config_path, split_file = _client(settings_client, tmp_path)
    _put(split_file)
    before = config_path.read_bytes()
    assert client.post("/split/295/ignore").headers["Location"].endswith("/split/295?done=none")
    assert config_path.read_bytes() == before


def test_a_series_with_no_tvdb_is_refused_and_nothing_written(settings_client, tmp_path):  # noqa: F811
    client, config_path, split_file = _client(settings_client, tmp_path)
    _put(split_file, tvdb=None)
    before = config_path.read_bytes()
    resp = client.post("/split/295/ignore", data={"file": f"116547:{DIGEST}"})
    assert resp.status_code == 400 and len(_boxes(_text(resp), "error")) == 1
    assert config_path.read_bytes() == before


def test_ignoring_works_while_the_splitter_is_off(settings_client, tmp_path):  # noqa: F811
    client, config_path, split_file = _client(settings_client, tmp_path, "enabled: false")
    _put(split_file)
    client.post("/split/295/ignore", data={"file": f"116547:{DIGEST}"})
    assert _stored(config_path)["series"] == {76271: {"leave_out": [116547]}}


def test_the_old_leave_out_address_is_gone(settings_client, tmp_path):  # noqa: F811
    client, config_path, split_file = _client(settings_client, tmp_path)
    _put(split_file)
    before = config_path.read_bytes()
    assert client.post("/split/295/leave_out", data={"file_id": "116547"}).status_code in (404, 405)
    assert config_path.read_bytes() == before
