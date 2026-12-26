"""The Episode splitter page, a series' page, and what each of their buttons leaves.

Both read config.yml and the splitter's files and ask Sonarr nothing. Every button leaves an ask
for the splitter (or, for a rule and a file left out, a write to config.yml through the loader's
own checks) and refuses while the splitter is switched off. A picture is served only when
.split.json lists it, from a name built of two ints and one word.
"""

from __future__ import annotations

import datetime as dt
import re

import pytest
import ruamel.yaml

import reefarr.config as config_mod
from reefarr.split import state
from test_settings_sonarr import settings_client  # noqa: F401
from test_split_state import DIGEST, _finished, _series
from test_web import web_client  # noqa: F401

NOW = dt.datetime.now(dt.timezone.utc)


def _client(settings_client, tmp_path, block="enabled: true"):  # noqa: F811
    client, config_path = settings_client
    split_file = tmp_path / "state" / ".split.json"
    text = config_path.read_text(encoding="utf-8")
    config_path.write_text(text + f"\nsplit_file: {split_file.as_posix()}\nsplit:\n  {block}\n",
                           encoding="utf-8")
    return client, config_path, split_file


def _write(split_file, series=None, flight=False, stopped=False, history=0, st="idle"):
    store = state.Store(split_file, clock=lambda: NOW)
    store.series(295, series or _series())
    store.state(st, "Hey Arnold! 5x18-19" if st != "idle" else "", 12, 874)
    if stopped:
        store.stop(295, 116549, "5x20-21", "import", "Sonarr said no", ["5x21"],
                   "/staging/.split/116549/hold/original.mkv", "/tv/.recyclebin/Hey Arnold!",
                   (NOW + dt.timedelta(days=7)).isoformat())
    if flight:
        store.flight(295, 116547, "5x18-19")
        store.step("check", "done", "same file as measured")
        store.step("hold", "now")
    store.say("approved Hey Arnold!")
    for n in range(history):
        state.record(state.history_path(split_file), {**_finished(n), "at": NOW.isoformat()})


def _text(resp):
    return resp.get_data(as_text=True)


def _facts(page):
    """The value cells of the page's facts table, in order: on /split, Now, Library, Settings."""
    table = page.split('<table class="facts">', 1)[1].split("</table>", 1)[0]
    return re.findall(r'<td data-label="[^"]*">(.*?)</td></tr>', table, re.S)


def _boxes(page, kind):
    """What each <p class="banner|note|error"> on the page holds."""
    return re.findall(rf'<p class="{kind}">(.*?)</p>', page, re.S)


def _row(page, ident):
    """The table row that names the file `ident`."""
    return next(r for r in re.findall(r"<tr>(.*?)</tr>", page, re.S)
                if f'<span class="mono">{ident}</span>' in r)


def _asks(split_file):
    return state.pending_asks(state.asks_path(split_file))


def _stored(config_path):
    return ruamel.yaml.YAML(typ="safe").load(config_path.read_text(encoding="utf-8")).get("split") or {}


# ── /split ───────────────────────────────────────────────────────────────────


def test_the_page_says_what_the_splitter_is_doing_and_what_stopped(settings_client, tmp_path):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path)
    _write(split_file, flight=True, stopped=True, history=2, st="splitting")
    page = _text(client.get("/split"))
    (stopped,) = [b for b in _boxes(page, "error") if '<span class="mono">5x20-21</span>' in b]
    assert "Hey Arnold!" in stopped and "import" in stopped, "the series and the step it stopped at"
    assert 'action="/split/file/116549/put_back"' in page and 'action="/split/file/116549/carry_on"' in page
    assert re.search(r'<h2>[^<]*Hey Arnold! <span class="mono">5x18-19</span></h2>', page), \
        "the file being split heads its steps"
    assert "same file as measured" in page
    assert 'href="/split/295"' in page and '<use href="#i-help">' in page, "its to-approve pill"
    assert page.count('<time class="rel"') >= 3, "the history's and the log's times are drawn"
    assert "approved Hey Arnold!" in page
    assert '<meta http-equiv="refresh" content="30">' in page, "it follows a split going on"


def test_idle_it_waits_without_reloading(settings_client, tmp_path):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path)
    _write(split_file)
    page = _text(client.get("/split"))
    now = _facts(page)[0]
    assert re.findall(r"\d+", now) == ["1"] and 'class="pill' not in now, "one series to approve"
    assert 'http-equiv="refresh"' not in page
    state.Store(split_file, clock=lambda: NOW).series(296, _series(title="Arthur", tvdb=71998))
    assert re.findall(r"\d+", _facts(_text(client.get("/split")))[0]) == ["2"]


def _stamp_only(split_file):
    """A file the splitter has written, with no series in it yet."""
    state.Store(split_file, clock=lambda: NOW).state("idle")


def test_off_never_started_and_idle_are_told_apart(settings_client, tmp_path):  # noqa: F811
    client, config_path, split_file = _client(settings_client, tmp_path)
    never = _facts(_text(client.get("/split")))[0]
    _stamp_only(split_file)
    idle = _facts(_text(client.get("/split")))[0]
    config_path.write_text(config_path.read_text(encoding="utf-8").replace(
        "split:\n  enabled: true", "split:\n  enabled: false"), encoding="utf-8")
    off = _facts(_text(client.get("/split")))[0]
    assert len({never, idle, off}) == 3
    assert '<use href="#i-minus">' in off and 'href="/settings#split"' in off, \
        "off points at the switch"
    assert 'class="pill' not in never and 'href=' not in never
    assert 'class="pill' not in idle and 'href=' not in idle


def test_the_rail_has_the_page_and_marks_it_current(settings_client, tmp_path):  # noqa: F811
    client, _, _ = _client(settings_client, tmp_path)
    page = _text(client.get("/split"))
    assert '<a class="nav" href="/split" aria-current="page">' in page
    assert '<symbol id="i-split"' in page


def test_the_history_is_paged(settings_client, tmp_path):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path)
    _write(split_file, series=_series(state="done", digest=None, files=[]), history=55)

    def rows(url):
        page = _text(client.get(url)).split('<h2 id="history">', 1)[1].split("<h2>", 1)[0]
        return page, page.count('<span class="pill pill-grabbed">')

    page, count = rows("/split?page=2")
    assert count == 5 and 'href="/split?page=1#history"' in page and "page=3" not in page
    assert rows("/split?page=99")[1] == 5, "past the end is the last page"
    page, count = rows("/split?page=x")
    assert count == 50 and 'href="/split?page=2#history"' in page, "unreadable is the first page"


# ── /split/<series> ──────────────────────────────────────────────────────────


def test_a_series_page_offers_the_proposal_it_shows(settings_client, tmp_path):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path)
    _write(split_file)
    page = _text(client.get("/split/295"))
    assert "<h1>Hey Arnold!</h1>" in page
    assert f'name="file" value="116547:{DIGEST}"' in page, "its box carries the file and its digest"
    assert "no moment near the middle" in page, "the file not proposed says why"
    assert 'src="/split/frame/116547/1/before"' in page and 'loading="lazy"' in page
    assert "/split/frame/116547/1/opens" not in page, "only the pictures it lists"


def test_a_series_it_doesnt_know_is_not_found(settings_client, tmp_path):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path)
    _write(split_file)
    assert client.get("/split/999").status_code == 404


# ── the pictures ─────────────────────────────────────────────────────────────


def test_a_listed_picture_is_served_and_nothing_else(settings_client, tmp_path):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path)
    _write(split_file)
    folder = state.pictures_dir(split_file)
    folder.mkdir()
    for which in ("before", "opens"):
        (folder / state.picture_name(116547, 1, which)).write_bytes(b"\xff\xd8\xff jpeg")
    resp = client.get("/split/frame/116547/1/before")
    assert resp.status_code == 200 and resp.mimetype == "image/jpeg"
    for url in ("/split/frame/116547/1/opens",      # on disk, but not listed
                "/split/frame/116547/2/before",     # no such join
                "/split/frame/116548/1/before",     # a file with no cuts
                "/split/frame/116547/1/..",
                "/split/frame/116547/1/before.jpg"):
        assert client.get(url).status_code == 404, url


# ── what the buttons leave ───────────────────────────────────────────────────


def test_nothing_is_asked_while_the_splitter_is_off(settings_client, tmp_path):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path, "enabled: false")
    _write(split_file)
    for url, data in (("/split/295/approve", {"file": f"116547:{DIGEST}"}), ("/split/295/withdraw", {}),
                      ("/split/295/propose", {})):
        assert client.post(url, data=data).headers["Location"].endswith("?done=off"), url
    assert not any(_asks(split_file).values())


@pytest.mark.parametrize("url, kind, key", [("/split/295/withdraw", "withdraw", "295"),
                                            ("/split/295/propose", "propose", "295")])
def test_withdraw_and_propose_are_asked(settings_client, tmp_path, url, kind, key):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path)
    _write(split_file)
    assert client.post(url).status_code == 303
    assert _asks(split_file)[kind] == [key]


def test_a_stopped_file_is_put_back_or_carried_on_and_no_other(settings_client, tmp_path):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path)
    _write(split_file, stopped=True)
    assert client.post("/split/file/116549/put_back").headers["Location"].endswith("/split?done=put_back")
    assert client.post("/split/file/116549/carry_on").status_code == 303
    assert (_asks(split_file)["put_back"], _asks(split_file)["carry_on"]) == (["116549"], ["116549"])
    assert client.post("/split/file/116547/put_back").status_code == 404


# ── the rule, and a file left out ────────────────────────────────────────────


def test_a_rule_is_saved_through_the_loaders_checks(settings_client, tmp_path):  # noqa: F811
    client, config_path, split_file = _client(settings_client, tmp_path)
    _write(split_file)
    resp = client.post("/split/295/rule", data={"rule": "two_cuts", "at": "757.2", "gap_min": "60",
                                                "gap_max": "150", "min_black": "0.1",
                                                "needs_silence": "1", "stretch": "first"})
    assert resp.status_code == 303
    assert _stored(config_path)["series"] == {76271: {"rule": "two_cuts", "at": 757.2}}
    assert config_mod.Config.load(config_path).split.series[76271].at == 757.2


@pytest.mark.parametrize("data, said", [
    ({"rule": "two_cuts"}, "split.series.76271.at is needed for two_cuts"),
    ({"rule": "two_cuts", "at": "10", "gap_min": "90", "gap_max": "90"}, "gap_max has to be more than gap_min"),
    ({"rule": "sideways"}, "split.series.76271.rule has to be one of middle, two_cuts, fixed"),
    ({"rule": "fixed", "at": "-3"}, "split.series.76271.at has to be a number from 0 to 86400"),
    ({"rule": "middle", "min_black": "0.001"}, "split.series.76271.min_black has to be a number from 0.02 to 5"),
])
def test_a_rule_the_loader_would_refuse_is_refused_and_nothing_written(settings_client, tmp_path, data, said):  # noqa: F811
    client, config_path, split_file = _client(settings_client, tmp_path)
    _write(split_file)
    before = config_path.read_bytes()
    resp = client.post("/split/295/rule", data={"needs_silence": "1", **data})
    assert resp.status_code == 400
    (error,) = _boxes(_text(resp), "error")
    assert said in error, "the loader's own reason"
    assert config_path.read_bytes() == before


def test_the_series_that_need_someone_come_first(settings_client, tmp_path):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path)
    _write(split_file)
    state.Store(split_file, clock=lambda: NOW).series(
        296, _series(title="Aardvark", tvdb=1, state="done", digest=None, files=[]))
    page = _text(client.get("/split?show=all"))
    assert page.index('href="/split/295"') < page.index('href="/split/296"'), \
        "to approve before done, whatever the alphabet says"


def test_the_proposal_puts_a_lead_before_a_clean_cut(settings_client, tmp_path):  # noqa: F811
    from test_split_state import _file
    client, _, split_file = _client(settings_client, tmp_path)
    clean, lead = _file(116547), _file(116550)
    lead["ident"] = "5x24-25"
    lead["cuts"][0].update(kind="lead", opens=1.4, start=707.1)
    lead["pieces"][1][0] = 707.1
    _write(split_file, series=_series(files=[clean, lead]))
    page = _text(client.get("/split/295"))
    assert page.index("5x24-25") < page.index("5x18-19")
    assert re.search(r"\b1\.4\b", _row(page, "5x24-25")), "how long the lead is"


def _mis_mapped():
    """A series whose only multi-episode file is too short to hold its episodes."""
    from test_split_state import _file
    short = {**_file(116600, proposed=False), "fit": "short", "reason": "too short for two episodes"}
    return _series(title="Mapped Wrong", tvdb=2, state="nothing to split", digest=None, files=[short])


def test_the_series_list_shows_only_series_with_a_split_waiting_until_asked(settings_client, tmp_path):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path)
    _write(split_file)
    state.Store(split_file, clock=lambda: NOW).series(297, _mis_mapped())
    page = _text(client.get("/split"))
    assert 'href="/split/295"' in page and 'href="/split/297"' not in page
    assert 'href="/split?show=all"' in page, "the button to see them all"
    everything = _text(client.get("/split?show=all"))
    assert 'href="/split/295"' in everything and 'href="/split/297"' in everything
    assert 'href="/split"' in everything, "and the way back"


def test_the_library_counts_do_not_change_with_what_is_shown(settings_client, tmp_path):  # noqa: F811
    from reefarr.web import splitpage
    client, config_path, split_file = _client(settings_client, tmp_path)
    _write(split_file)
    state.Store(split_file, clock=lambda: NOW).series(297, _mis_mapped())
    cfg = config_mod.Config.load(config_path)
    some, every = splitpage.page(cfg, NOW), splitpage.page(cfg, NOW, show="all")
    assert some["library"] == every["library"]
    assert [s["id"] for s in some["series"]] == [295] and len(every["series"]) == 2
    assert some["series_count"] == 2


@pytest.mark.parametrize("approved, state_said, listed", [
    ([116547], "approved", False),
    ([116547], "splitting", False),          # Now has it
    ([116547], "needs attention", True),     # stopped part way: someone has to look
    ([116999], "approved", True),            # a file is still to approve
    ([], "splitting", True),
])
def test_a_series_leaves_the_list_once_every_file_is_approved(approved, state_said, listed):
    from reefarr.web import splitpage
    entry = _series(state=state_said, approved_files={fid: "0" * 64 for fid in approved})
    assert splitpage.waiting(entry) is listed


def test_an_approved_series_is_one_press_away(settings_client, tmp_path):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path)
    store = state.Store(split_file, clock=lambda: NOW)
    entry = _series(state="approved")
    entry["approved_files"] = {f["file_id"]: f["digest"] for f in entry["files"] if f["proposed"]}
    entry["approved"] = entry["digest"]
    store.series(295, entry)
    page = _text(client.get("/split"))
    assert 'href="/split?show=all"' in page and "<th>Rule</th>" not in page, "no table with nothing to approve"
    assert 'href="/split/295"' in _text(client.get("/split?show=all"))


@pytest.mark.parametrize("file, state_said, listed", [
    ({}, "to approve", True),
    ({"proposed": False}, "nothing to split", False),   # a real double file with no cut found
    ({"left_out": True}, "nothing to split", False),
    ({"done": True}, "done", False),
    ({"done": True}, "needs attention", True),          # stopped part way: someone has to look
])
def test_a_series_is_listed_while_it_has_a_split_to_do(file, state_said, listed):
    from reefarr.web import splitpage
    from test_split_state import _file
    assert splitpage.waiting(_series(state=state_said, files=[{**_file(), **file}])) is listed


def test_with_every_series_hidden_the_page_still_offers_them(settings_client, tmp_path):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path)
    state.Store(split_file, clock=lambda: NOW).series(297, _mis_mapped())
    page = _text(client.get("/split"))
    assert 'href="/split?show=all"' in page and 'class="empty"><strong>Nothing found' not in page


def test_a_series_page_lists_the_episodes_each_file_splits_into_and_where(settings_client, tmp_path):  # noqa: F811
    from reefarr.web import splitpage
    client, config_path, split_file = _client(settings_client, tmp_path)
    _write(split_file)
    sp = splitpage.series_page(config_mod.Config.load(config_path), 295, NOW)
    (f,) = sp["proposed"]
    assert [e["title"] for e in f["episodes"]] == ["Beaned", "Old Iron Man"]
    assert len(f["spans"]) == len(f["lengths"]) == 2 and f["spans"][0].startswith("0:00")
    page = _text(client.get("/split/295"))
    assert "Beaned" in page and "Old Iron Man" in page
