"""Manual grab: a pasted URL, pointed at one episode by hand.

Three things are being tested, and they fail in different ways.

The queue is a file two containers share with no lock between them, so it is
tested the way runrequest is: what happens when it is empty, when it is
nonsense, and when both ends touch it at once.

The ranking is a guess offered to somebody who can see the answer, so what
matters is not that it is always right but that the right answer is *in front*
— and that it stays in front for the case this feature exists for, where the
title carries the series name and the episode name jammed together.

The route is the only place the three meet, and the only place a mistake
reaches a download.
"""

from __future__ import annotations

import html
import json
import pathlib
import re
import types

import pytest

from helpers import queued_grabs
from reefarr import manualgrab
from reefarr import web as web_module
from reefarr.sonarr import Episode

from test_web import _FakeSonarr, web_client  # noqa: F401

VIDEO = "https://www.youtube.com/watch?v=x14GvmeM1hk"


def _ep(season, number, title, has_file=False):
    return Episode(id=season * 100 + number, series_id=1, season=season, number=number,
                   title=title, air_date=None, monitored=True, has_file=has_file)


# ── the queue file ───────────────────────────────────────────────────────


def _grab(tvdb_id=81339, season=2, episode=6, **kw):
    return {"url": VIDEO, "tvdb_id": tvdb_id, "season": season, "episode": episode,
            "series_title": "Mr Men", "episode_title": "Mr Dizzy", **kw}


def test_a_queued_grab_comes_back_out(tmp_path):
    path = tmp_path / "manual.json"
    manualgrab.queue(path, _grab())

    waiting = queued_grabs(path)

    assert len(waiting) == 1
    assert waiting[0]["url"] == VIDEO
    assert waiting[0]["requested"], "the loop sorts on this, so it has to be set"


def test_asking_twice_for_one_episode_queues_one_grab(tmp_path):
    """The same property runrequest gives the Run now button: an impatient
    second press is one grab, and a second *link* for the same gap is somebody
    changing their mind about which video to use."""
    path = tmp_path / "manual.json"
    manualgrab.queue(path, _grab())
    manualgrab.queue(path, _grab(url="https://example.invalid/better"))

    waiting = queued_grabs(path)

    assert len(waiting) == 1
    assert waiting[0]["url"] == "https://example.invalid/better"


def test_two_episodes_of_one_series_are_two_grabs(tmp_path):
    path = tmp_path / "manual.json"
    manualgrab.queue(path, _grab(episode=6))
    manualgrab.queue(path, _grab(episode=7))

    assert len(queued_grabs(path)) == 2


def test_taking_claims_and_clears(tmp_path):
    path = tmp_path / "manual.json"
    manualgrab.queue(path, _grab())

    claimed = manualgrab.take(path)

    assert len(claimed) == 1
    assert queued_grabs(path) == [], "a claimed grab must not run twice"


def test_taking_leaves_anything_queued_since_the_read(tmp_path):
    """The window runrequest.take documents: the two containers share this file
    and a grab that landed mid-claim has not been run."""
    path = tmp_path / "manual.json"
    manualgrab.queue(path, _grab(episode=6))

    # the web container queueing between take()'s two reads, which is the
    # window the re-read exists to cover. Anything landing after the re-read is
    # lost and documented as lost — that is the os.replace race runrequest
    # describes, and it is not what this pins.
    original = manualgrab._load
    reads = []

    def racing(target):
        data = original(target)
        reads.append(1)
        if len(reads) == 1:
            manualgrab._load = original          # the nested write reads normally
            manualgrab.queue(path, _grab(episode=7))
            manualgrab._load = racing
        return data

    manualgrab._load = racing
    try:
        claimed = manualgrab.take(path)
    finally:
        manualgrab._load = original

    assert [g["episode"] for g in claimed] == [6]
    assert [g["episode"] for g in queued_grabs(path)] == [7], \
        "the one that arrived mid-claim was never run and must survive"


def test_an_unwritable_queue_claims_nothing(tmp_path):
    """Nothing is claimed that couldn't be cleared, or the same download
    repeats at every poll for as long as /config stays unwritable."""
    path = tmp_path / "manual.json"
    manualgrab.queue(path, _grab())
    original = manualgrab._store
    manualgrab._store = lambda p, data: False
    try:
        assert manualgrab.take(path) == []
    finally:
        manualgrab._store = original
    assert len(queued_grabs(path)) == 1, "it is still waiting, not lost"


@pytest.mark.parametrize("body", ["", "not json at all", "[]", '{"queue": 7}',
                                  '{"queue": {}, "outcomes": "nope"}', "null"])
def test_a_file_edited_into_nonsense_reads_as_empty(tmp_path, body):
    """This file is written by another container and is hand-editable, so every
    shape has to render a page rather than 500 one."""
    path = tmp_path / "manual.json"
    path.write_text(body, encoding="utf-8")

    assert queued_grabs(path) == []
    assert manualgrab.outcomes(path) == []


def test_outcomes_keep_the_last_few_and_drop_the_rest(tmp_path):
    path = tmp_path / "manual.json"
    for n in range(manualgrab.MAX_OUTCOMES + 5):
        manualgrab.record(path, {"series_title": f"show {n}", "state": "grabbed"})

    kept = manualgrab.outcomes(path)

    assert len(kept) == manualgrab.MAX_OUTCOMES
    assert kept[0]["series_title"] == f"show {manualgrab.MAX_OUTCOMES + 4}", "newest first"


def test_recording_an_outcome_leaves_the_queue_alone(tmp_path):
    """Minutes pass between claiming a grab and finishing it — a download runs
    in between — so anything queued in that window survives being told about an
    unrelated result."""
    path = tmp_path / "manual.json"
    manualgrab.take(path)
    manualgrab.queue(path, _grab(episode=9))

    manualgrab.record(path, {"series_title": "Mr Men", "state": "grabbed"})

    assert [g["episode"] for g in queued_grabs(path)] == [9]


def test_a_grab_can_be_taken_back_before_it_is_claimed(tmp_path):
    path = tmp_path / "manual.json"
    manualgrab.queue(path, _grab())

    manualgrab.forget(path, manualgrab.key_for(81339, 2, 6))

    assert queued_grabs(path) == []


# ── the guess ────────────────────────────────────────────────────────────


LIBRARY = [
    {"tvdbId": 81339, "title": "Mr Men", "id": 423},
    {"tvdbId": 82409, "title": "The Mr Men Show", "id": 424},
    {"tvdbId": 7, "title": "Mr Bean", "id": 7},
    {"tvdbId": 8, "title": "Bluey", "id": 8},
]


def test_the_series_whose_name_is_inside_the_title_wins():
    """The case this feature was written for. A re-uploader writes "Mr Men, Mr
    Dizzy", and the library holds both "Mr Men" and "The Mr Men Show" — whose
    ratios against that title are within 0.02 of each other, and both of which
    names_series calls a match, because one name is a subset of the other.

    The phrase test is what separates them: "mr men" sits inside the title
    whole, "the mr men show" does not.
    """
    ranked = manualgrab.rank_series("Mr Men, Mr Dizzy", LIBRARY)

    assert ranked[0]["title"] == "Mr Men"


def test_every_series_is_offered_not_a_shortlist():
    """The guess is corrected by somebody who can see the video, so a shortlist
    that happens to exclude the right answer is worse than a long list with it
    in second place."""
    ranked = manualgrab.rank_series("something nothing matches", LIBRARY)

    assert len(ranked) == len(LIBRARY)


def test_the_episode_named_in_the_title_wins():
    episodes = [_ep(2, 4, "Mr Worry"), _ep(2, 5, "Mr Uppity"),
                _ep(2, 6, "Mr Dizzy"), _ep(2, 7, "Mr Topsy Turvy")]

    ranked = manualgrab.rank_episodes("Mr Men, Mr Dizzy", episodes)

    assert (ranked[0].season, ranked[0].number) == (2, 6)


def test_the_episode_guess_has_no_threshold():
    """fuzzy_threshold is the bar for acting on a title unsupervised, and this
    is the opposite of unsupervised. "Mr Men, Mr Dizzy" against "Mr Dizzy"
    scores 0.696 — under the 0.82 a run needs, and a perfectly clear answer to
    somebody looking at both."""
    from reefarr import matcher

    assert matcher.title_ratio("Mr Men, Mr Dizzy", "Mr Dizzy") < 0.82
    ranked = manualgrab.rank_episodes("Mr Men, Mr Dizzy", [_ep(2, 6, "Mr Dizzy")])
    assert ranked, "it still has to be offered"


# ── reaching the video ───────────────────────────────────────────────────


def test_the_client_that_answers_is_the_one_that_gets_stored(monkeypatch):
    """Not a preference — a fact about the video, discovered by asking.

    The default client is refused for a great many older uploads with "This
    video is not available", which reads as a video that has been taken down.
    android answers for the same URL. Whichever one worked has to travel with
    the grab, because the loop downloading with a different client is the loop
    fetching something the page never showed anybody.
    """
    asked = []

    def fake_probe(url, extra=None, timeout=None):
        clients = ((extra or {}).get("extractor_args", {})
                   .get("youtube", {}).get("player_client") or [""])
        asked.append(clients[0])
        if clients[0] != "android":
            return None, "This video is not available"
        return {"title": "Mr Men, Mr Dizzy", "duration": 437}, None

    monkeypatch.setattr("reefarr.sources.base.probe_or_reason", fake_probe)

    info, stored, reason = manualgrab.probe_clients(VIDEO)

    assert info["title"] == "Mr Men, Mr Dizzy"
    assert stored == {"player_client": "android"}
    assert asked[0] == "", "the default is tried first — it is what every source uses"
    assert reason == ""


def test_a_video_no_client_can_read_says_what_it_was_told(monkeypatch):
    monkeypatch.setattr("reefarr.sources.base.probe_or_reason",
                        lambda url, extra=None, timeout=None: (None, "Private video"))

    info, stored, reason = manualgrab.probe_clients(VIDEO)

    assert info is None and stored == {}
    assert "Private video" in reason, "yt-dlp's own words, not ours"


# ── the page ─────────────────────────────────────────────────────────────


def _probing(monkeypatch, title="Mr Men, Mr Dizzy", duration=437):
    # probe_within, not probe_or_reason under it: the route asks for the look-up
    # in a child process (see test_grab_look_timeout), and a patch made
    # here does not reach another process
    monkeypatch.setattr(
        manualgrab, "probe_within",
        lambda url, timeout=None, budget=None, credentials_file=None: (
            {"title": title, "duration": duration, "id": "x14GvmeM1hk",
             "upload_date": "20220307", "height": 480, "vcodec": "h264",
             "acodec": "aac", "extractor_key": "Youtube"}, {}, ""))


def _mr_men(with_episodes=True):
    _FakeSonarr.series = [
        {"tvdbId": 81339, "title": "Mr Men", "id": 423, "monitored": True},
        {"tvdbId": 82409, "title": "The Mr Men Show", "id": 424, "monitored": True},
    ]
    if with_episodes:
        _FakeSonarr.episodes_by_series_id = {
            423: [_ep(2, 5, "Mr Uppity"), _ep(2, 6, "Mr Dizzy"), _ep(2, 7, "Mr Topsy Turvy")],
            424: [_ep(1, 1, "Flying")],
        }


def _facts(body: str) -> list[str]:
    """The rendered values of the "What that is" table, row by row: title,
    length, posted, where.

    The cells, not the page: every one of these values is also sitting in a
    hidden input for the round trip, so a substring search over the body cannot
    tell a rendered value from a carried one.
    """
    table = re.search(r'<table class="facts">.*?<tbody>(.*?)</tbody>', body, re.S)
    assert table, "no facts table"
    cells = re.findall(r'<td data-label="[^"]*">(.*?)</td>', table.group(1), re.S)
    return [re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", c))).strip() for c in cells]


def _marked_rail_link(body: str) -> str:
    """Where the one rail link carrying aria-current goes.

    Each anchor is bounded at its own </a>. An earlier version of this split the
    page on '<a class="nav"' and searched the segment, which made the LAST
    link's segment run to the end of the document — and the manual-grab page
    has /grab in every form action on it, so asserting that was in it passed
    whichever link was actually marked. That is the same shape of hole the
    review found in the assertion this replaced.
    """
    rail = re.search(r'<nav class="rail".*?</nav>', body, re.S)
    assert rail, "no rail on the page"
    hrefs = [re.search(r'href="([^"]*)"', attrs).group(1)
             for attrs, _label in re.findall(r'<a class="nav"([^>]*)>(.*?)</a>',
                                             rail.group(0), re.S)
             if 'aria-current="page"' in attrs]
    assert len(hrefs) == 1, f"{len(hrefs)} rail links marked: {hrefs}"
    return hrefs[0]


def _selected(body: str, value: str):
    """The text of the <option> with this value, if it is the selected one.

    Reads the rendered page rather than the route's return, because "is it
    offered" and "is it the guess" are different claims and only the second one
    is what the ranking is for.
    """
    found = re.search(rf'<option value="{re.escape(value)}"([^>]*)>(.*?)</option>', body, re.S)
    if not found or "selected" not in found.group(1):
        return None
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", found.group(2)))).strip()


def test_the_page_draws_before_anything_is_pasted(web_client):
    client, _, _ = web_client

    resp = client.get("/grab")

    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert 'action="/grab/look"' in body and 'name="url"' in body, "the box to paste into"
    assert '<table class="facts">' not in body, "and nothing looked up yet"


@pytest.mark.parametrize("pasted, says", [
    ("", "paste the address"),
    ("mr dizzy", "http:// or https://"),
    ("https://u:p@evil.example/v", "login in it"),
])
def test_an_address_that_isnt_one_is_refused_before_any_request(web_client, pasted, says):
    """Refused on the page rather than handed to yt-dlp. This box has no auth in
    front of it, so what goes into a subprocess and into an href is checked
    first — and the refusal never quotes the value back."""
    client, _, _ = web_client

    resp = client.post("/grab/look", data={"url": pasted})
    body = resp.get_data(as_text=True)

    assert resp.status_code == 400
    assert says in body
    if "@" in pasted:
        # everything else goes back in the box so a typo can be fixed; a value
        # whose problem is the credential in it does not. See _typed_back.
        assert "evil.example" not in body and "u:p" not in body


def test_looking_one_up_offers_the_right_series_and_episode(web_client, monkeypatch):
    client, _, _ = web_client
    _mr_men()
    _probing(monkeypatch)

    body = client.post("/grab/look", data={"url": VIDEO}).get_data(as_text=True)

    assert "Mr Men, Mr Dizzy" in body, "the real title, so the reader can check it"
    # the *selected* option, not merely a present one. The previous version of
    # this ended in `or "2:6" in body`, which the unselected option satisfies —
    # so pre-selecting the worst-ranked episode instead of the best passed it.
    assert _selected(body, "81339") == "Mr Men"
    chosen = _selected(body, "2:6")
    assert chosen and "Mr Dizzy" in chosen, f"pre-selected {chosen!r}"


def test_queueing_writes_the_grab_the_loop_will_run(web_client, monkeypatch):
    client, config_path, _ = web_client
    _mr_men()
    _probing(monkeypatch)
    cfg = web_module.Config.load(config_path)

    resp = client.post("/grab/queue", data={
        "url": VIDEO, "video_title": "Mr Men, Mr Dizzy", "video_id": "x14GvmeM1hk",
        "duration": "437", "height": "480", "vcodec": "h264", "acodec": "aac",
        "source": "youtube", "player_client": "android",
        "tvdb_id": "81339", "episode": "2:6",
    })

    assert resp.status_code == 302
    waiting = queued_grabs(cfg.manual_file)
    assert len(waiting) == 1
    grab = waiting[0]
    assert grab["tvdb_id"] == 81339 and grab["season"] == 2 and grab["episode"] == 6
    assert grab["episode_title"] == "Mr Dizzy", "taken from Sonarr, not from the form"
    assert grab["ytdl"] == {"player_client": "android"}, "the client that answered travels with it"


def test_the_video_id_keeps_its_case_on_the_way_through(web_client, monkeypatch):
    """A YouTube id is case-sensitive and it is half of the staging ledger's
    key. Folded, the ledger stops recognising the file it recorded, and the
    next scheduled run reads this grab's download as somebody else's and
    fetches over it.

    Caught end to end rather than by reading the code: _text is a sort key and
    casefolds, which is invisible until you look at what got queued.
    """
    client, config_path, _ = web_client
    _mr_men()
    _probing(monkeypatch)
    cfg = web_module.Config.load(config_path)

    client.post("/grab/queue", data={
        "url": VIDEO, "video_title": "Mr Men, Mr Dizzy", "video_id": "x14GvmeM1hk",
        "source": "youtube", "tvdb_id": "81339", "episode": "2:6",
    })

    grab = queued_grabs(cfg.manual_file)[0]
    assert grab["video_id"] == "x14GvmeM1hk"
    assert grab["video_title"] == "Mr Men, Mr Dizzy"


def test_queueing_against_an_episode_sonarr_hasnt_got_is_refused(web_client, monkeypatch):
    client, config_path, _ = web_client
    _mr_men()
    _probing(monkeypatch)
    cfg = web_module.Config.load(config_path)

    resp = client.post("/grab/queue", data={
        "url": VIDEO, "video_title": "Mr Men, Mr Dizzy", "source": "youtube",
        "tvdb_id": "81339", "episode": "9:99",
    })

    assert resp.status_code == 400
    assert queued_grabs(cfg.manual_file) == [], "nothing queued that can't be filed"


def test_changing_the_series_redraws_that_series_episodes(web_client, monkeypatch):
    """The second submit on the same form. Changing the series changes which
    episodes exist, and this page has no framework to fetch them with."""
    client, config_path, _ = web_client
    _mr_men()
    _probing(monkeypatch)
    cfg = web_module.Config.load(config_path)

    # the fields the page actually emits, taken from the look step rather than
    # hand-written, so the test cannot drift from what the form carries
    carry = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"',
                            client.post("/grab/look", data={"url": VIDEO}).get_data(as_text=True)))
    assert carry.get("posted") == "2022-03-07", "precondition: the page carries it"

    body = client.post("/grab/queue", data={
        **carry, "tvdb_id": "82409", "episode": "2:6", "restep": "1",
    }).get_data(as_text=True)

    assert "Flying" in body, "the other series' episodes are what is offered now"
    assert queued_grabs(cfg.manual_file) == [], "re-drawing queues nothing"
    # the whole "What that is" table has to survive the round trip, not most of
    # it: grab_queue read a `posted` field the carry never emitted, so this one
    # value blanked while Title and Length came back intact.
    #
    # Read out of the CELL, not out of the page. The carry now emits a hidden
    # input holding the same date, so `"2022-03-07" in body` is true even when
    # the visible row renders an em dash — which is how the first version of
    # this assertion passed with the bug still in.
    assert _facts(body)[:3] == ["Mr Men, Mr Dizzy", "7m 17s", "2022-03-07"]


def test_a_queued_grab_can_be_dropped_from_the_page(web_client):
    client, config_path, _ = web_client
    cfg = web_module.Config.load(config_path)
    manualgrab.queue(cfg.manual_file, _grab())

    client.post("/grab/forget", data={"key": manualgrab.key_for(81339, 2, 6)})

    assert queued_grabs(cfg.manual_file) == []


def test_the_rail_marks_manual_grab_on_every_one_of_its_routes(web_client, monkeypatch):
    """Including the POSTs, which re-render rather than redirecting — the same
    bug the Settings routes had. See test_nav."""
    client, _, _ = web_client
    _mr_men()
    _probing(monkeypatch)

    carry = {"url": VIDEO, "video_title": "Mr Men, Mr Dizzy", "source": "youtube",
             "tvdb_id": "81339", "episode": "2:6"}
    for resp in (client.get("/grab"),
                 client.post("/grab/look", data={"url": VIDEO}),
                 client.post("/grab/look", data={"url": "nonsense"}),
                 # the two that re-render rather than redirecting, which is
                 # where this class of bug lives. Without these, mapping
                 # grab_queue to the wrong rail page passed.
                 client.post("/grab/queue", data={**carry, "restep": "1"}),
                 client.post("/grab/queue", data={**carry, "episode": "9:99"}),
                 client.post("/grab/forget", data={"key": "nope"},
                             follow_redirects=True)):
        assert _marked_rail_link(resp.get_data(as_text=True)) == "/grab"


# ── the fetch loop's half ────────────────────────────────────────────────
#
# grab_manual is the only code in the project that writes a file into the
# library on the strength of one person's say-so, so what it does *not* check
# matters as much as what it does. These pin both.


class _FakeImport:
    state = "imported"
    detail = "imported"


def _runner(tmp_path, monkeypatch, *, downloads=True, episodes=None, has_series=True):
    """A Runner wired to fakes, for the grab path only.

    The download and the import are the two things that touch the world, so
    both are stood in for; everything between them is the real code.
    """
    from test_probecache import make_cfg
    from reefarr import runner as runner_mod
    from reefarr.runner import Runner

    cfg = make_cfg(tmp_path)
    cfg.staging_dir = tmp_path / "staging"
    cfg.staging_dir.mkdir(parents=True, exist_ok=True)
    cfg.sonarr_staging_dir = "/staging"

    fetched = []

    def fake_download(cand, staging_dir, stem, config, progress_hook=None):
        fetched.append({"url": cand.url, "stem": stem, "opts": dict(cand.ytdl_opts)})
        if not downloads:
            return None
        made = pathlib.Path(staging_dir) / f"{stem}.mkv"
        made.write_text("video", encoding="utf-8")
        return made

    imported = []

    def fake_import(sonarr, path, sonarr_dir, **kw):
        imported.append(path.name)
        return _FakeImport()

    monkeypatch.setattr(runner_mod, "download", fake_download)
    monkeypatch.setattr(runner_mod.staging, "import_file", fake_import)

    sonarr = types.SimpleNamespace(
        series_by_tvdb=lambda t: ({"tvdbId": t, "title": "Mr Men", "id": 423}
                                  if has_series else None),
        episodes=lambda sid: episodes if episodes is not None else
            [_ep(2, 6, "Mr Dizzy")],
        # the shape _parse_check actually reads: `episodes`, each with
        # seasonNumber/episodeNumber. Sonarr agreeing with us is the default
        # here; the tests that want disagreement override it.
        parse=lambda name: {"episodes": [{"seasonNumber": 2, "episodeNumber": 6}]},
    )
    runner = Runner(cfg, sonarr=sonarr, dry_run=False, verify_parse=False)
    return runner, fetched, imported


def _payload(**kw):
    return {"url": VIDEO, "tvdb_id": 81339, "season": 2, "episode": 6,
            "series_title": "Mr Men", "episode_title": "Mr Dizzy",
            "video_title": "Mr Men, Mr Dizzy", "video_id": "x14GvmeM1hk",
            "duration": 437, "height": 480, "vcodec": "h264", "acodec": "aac",
            "source": "youtube", "ytdl": {"player_client": "android"}, **kw}


def test_a_grab_downloads_and_hands_the_file_to_sonarr(tmp_path, monkeypatch):
    runner, fetched, imported = _runner(tmp_path, monkeypatch)

    outcome = runner.grab_manual(_payload())

    assert outcome["state"] == "grabbed"
    assert len(fetched) == 1 and fetched[0]["url"] == VIDEO
    assert imported == [fetched[0]["stem"] + ".mkv"]


def test_the_file_is_named_for_the_episode_the_person_chose(tmp_path, monkeypatch):
    """Not for the video. The whole point is that the video's own title has
    nothing to do with where Sonarr will file it."""
    runner, fetched, _ = _runner(tmp_path, monkeypatch)

    runner.grab_manual(_payload())

    stem = fetched[0]["stem"]
    assert "S02E06" in stem
    assert "Mr Men" in stem
    assert "Mr Dizzy" in stem, "Sonarr's episode title, not the uploader's"


def test_the_client_that_answered_is_used_for_the_download(tmp_path, monkeypatch):
    """Probing with android and then downloading with the default would fetch a
    different thing, or nothing — the page proved which client works."""
    runner, fetched, _ = _runner(tmp_path, monkeypatch)

    runner.grab_manual(_payload())

    clients = fetched[0]["opts"].get("extractor_args", {}).get("youtube", {})
    assert clients.get("player_client") == ["android"]


def test_a_grab_is_refused_for_drm_however_it_was_asked_for(tmp_path, monkeypatch):
    """The one check a person's say-so does not override. Nothing about
    choosing a video makes an encrypted stream downloadable."""
    runner, fetched, _ = _runner(tmp_path, monkeypatch)

    outcome = runner.grab_manual(_payload(has_drm=True))

    assert outcome["state"] == "refused" and "DRM" in outcome["detail"]
    assert fetched == [], "and nothing was fetched"


def test_a_short_video_is_not_refused_for_being_short(tmp_path, monkeypatch):
    """The duration floor exists to catch a *source* offering a clip. Somebody
    pasting a link has looked at it, and a floor derived from a listing this
    video isn't in has nothing to say about it."""
    runner, fetched, _ = _runner(tmp_path, monkeypatch)

    outcome = runner.grab_manual(_payload(duration=12))

    assert outcome["state"] == "grabbed"
    assert len(fetched) == 1


def test_a_grab_does_not_spend_the_run_budget(tmp_path, monkeypatch):
    """max_per_run stops a cycle storming a provider. One deliberate grab is
    not a storm, and refusing it because a scheduled run had been busy would be
    the wrong answer to the wrong question."""
    runner, _, _ = _runner(tmp_path, monkeypatch)
    runner.budget = 0

    outcome = runner.grab_manual(_payload())

    assert outcome["state"] == "grabbed"
    assert runner.budget == 0, "not spent either"


def test_an_episode_sonarr_no_longer_has_is_an_outcome_not_a_crash(tmp_path, monkeypatch):
    """Minutes pass between queueing and running, and the queue file outlives a
    restart. The series can have been edited in between."""
    runner, fetched, _ = _runner(tmp_path, monkeypatch, episodes=[])

    outcome = runner.grab_manual(_payload())

    assert outcome["state"] == "failed" and "S02E06" in outcome["detail"]
    assert fetched == []


def test_a_series_sonarr_no_longer_has_is_an_outcome_too(tmp_path, monkeypatch):
    runner, fetched, _ = _runner(tmp_path, monkeypatch, has_series=False)

    outcome = runner.grab_manual(_payload())

    assert outcome["state"] == "failed"
    assert fetched == []


def test_a_download_that_fails_says_so_rather_than_importing_nothing(tmp_path, monkeypatch):
    runner, _, imported = _runner(tmp_path, monkeypatch, downloads=False)

    outcome = runner.grab_manual(_payload())

    assert outcome["state"] == "failed" and "download failed" in outcome["detail"]
    assert imported == [], "nothing was handed to Sonarr"


def test_the_staging_ledger_records_what_the_file_came_from(tmp_path, monkeypatch):
    """So the next scheduled run doesn't see this file in staging and either
    download over it or hand it to a different episode. See staging.Ledger."""
    runner, fetched, _ = _runner(tmp_path, monkeypatch)

    runner.grab_manual(_payload())

    assert runner.ledger.came_from(fetched[0]["stem"] + ".mkv", "youtube:x14GvmeM1hk")


def test_a_grab_that_blows_up_comes_back_as_an_outcome(tmp_path, monkeypatch):
    """run_manual is what the loop calls, and the page has to be able to show
    what happened — an exception here would otherwise leave a reader watching a
    queue that had already emptied."""
    runner, _, _ = _runner(tmp_path, monkeypatch)
    monkeypatch.setattr(runner, "grab_manual",
                        lambda grab: (_ for _ in ()).throw(RuntimeError("sonarr fell over")))

    outcome = runner.run_manual(_payload())

    assert outcome["state"] == "failed"
    assert "sonarr fell over" in outcome["detail"]
    assert outcome["series_title"] == "Mr Men", "enough to show which one it was"


def test_nothing_about_a_manual_grab_reaches_the_status_cache(tmp_path, monkeypatch):
    """The point of the feature, stated as a test. An entry there is a claim
    about what a source found for a series, and no source found this."""
    runner, _, _ = _runner(tmp_path, monkeypatch)
    recorded = []
    monkeypatch.setattr(runner.status, "record",
                        lambda *a, **kw: recorded.append(a))

    outcome = runner.grab_manual(_payload())

    assert outcome["state"] == "grabbed", "precondition: it did the thing"
    assert recorded == [], "a manual grab is not a source finding something"

# ── what a hostile or hand-edited input reaches ──────────────────────────
#
# This page has no auth by design, so a form field here is an untrusted string
# that ends up inside a filename. The queue file is hand-editable and lives on
# /config, and the fetch loop reads it — so the loop has to refuse independently
# of whatever the page refused. Three layers, pinned separately.


@pytest.mark.parametrize("hostile", [
    "../../../config/pwned",     # walks out of the staging dir
    "a/b",                       # a separator anywhere at all
    "$SONARR_API_KEY",           # yt-dlp expand_path()s the outtmpl
    "%(description)s",           # ...and treats % as a template directive
    "x" * 200,                   # unbounded length in a path component
    "with space",
])
def test_the_page_refuses_an_id_that_is_not_one(hostile):
    """The boundary. yt-dlp's ids and extractor keys are one alphabet, so an
    allow-list costs nothing and a deny-list would have to think about each of
    these separately."""
    assert web_module._handle(hostile) == ""
    assert web_module._handle(hostile, "manual") == "manual"


def test_a_real_youtube_id_survives_the_boundary():
    assert web_module._handle("x14GvmeM1hk") == "x14GvmeM1hk"
    assert web_module._handle("a-b_C9") == "a-b_C9"


@pytest.mark.parametrize("hostile", ["../../../config/pwned", "$SONARR_API_KEY",
                                     "%(description)s", "a/b"])
def test_the_temp_stem_cannot_leave_the_staging_directory(hostile, tmp_path, ydl):
    """The loop's own refusal, which is the one that matters: the queue file is
    hand-editable, so the page having refused something proves nothing here.

    yt-dlp runs expand_path() over the outtmpl and then os.makedirs() on its
    dirname, so a separator creates directories on the way out and a "$" writes
    an environment variable into the name — and SONARR_API_KEY is in this
    container's environment.
    """
    import os

    from test_probecache import make_cfg
    from reefarr import downloader
    from reefarr.sources import Candidate

    # through download() itself, not through the helper: a test that calls the
    # scrubber directly still passes with the call site reverted, which is
    # exactly what happened the first time this was written.
    cand = Candidate(source="youtube", id=hostile, url="https://example.invalid/v")
    cfg = make_cfg(tmp_path)
    ydl.opts_seen.clear()
    downloader.download(cand, tmp_path, "Some Show - S01E01", cfg)

    assert ydl.opts_seen, "precondition: a YoutubeDL was constructed"
    outtmpl = ydl.opts_seen[0]["outtmpl"]["default"]

    assert os.path.dirname(outtmpl) == str(tmp_path), f"escaped to {outtmpl}"
    assert os.path.expandvars(outtmpl) == outtmpl, "an env var would have expanded in"
    assert "%(" not in outtmpl.replace("%(ext)s", ""), "a template directive got in"


def test_the_release_name_sanitises_the_source_like_the_titles(tmp_path):
    """naming sanitised two of its three free-text inputs. The third was safe
    only because it used to be one of three hard-coded names, which stopped
    being true when a form started supplying it."""
    from reefarr import naming

    stem = naming.release_name("Mr Men", 2, 6, "Mr Dizzy", 480, "h264", "aac",
                               "x/../../../config/y")

    assert "/" not in stem and "\\" not in stem


def test_a_legitimate_title_keeps_its_dollar_and_percent():
    """Why the temp stem gets its own scrub instead of widening sanitise():
    these are real titles and Sonarr should see them intact."""
    from reefarr import naming

    stem = naming.release_name("100% Wolf", 1, 1, "Ca$h", 480, "h264", "aac", "youtube")

    assert "100% Wolf" in stem and "Ca$h" in stem


def test_a_hostile_id_does_not_reach_the_queue(web_client, monkeypatch):
    """End to end: the page is where it should be stopped."""
    client, config_path, _ = web_client
    _mr_men()
    _probing(monkeypatch)
    cfg = web_module.Config.load(config_path)

    client.post("/grab/queue", data={
        "url": VIDEO, "video_title": "Mr Men, Mr Dizzy",
        "video_id": "../../../config/pwned", "source": "a/b",
        "tvdb_id": "81339", "episode": "2:6",
    })

    grab = queued_grabs(cfg.manual_file)[0]
    assert grab["video_id"] == "", "refused rather than carried"
    assert grab["source"] == "manual", "and the source falls back to a safe name"


# ── a queue entry that isn't a grab ──────────────────────────────────────


@pytest.mark.parametrize("junk", [None, "https://youtu.be/x", 7, []])
def test_a_queue_entry_that_is_not_a_dict_is_ignored(tmp_path, junk):
    """_load's docstring promises every arm returns something usable. It was
    checking the container and not the entries, so pending_keyed() did .get() on a
    string and the page 500'd."""
    path = tmp_path / "manual.json"
    path.write_text(json.dumps({"queue": {"81339:2:6": junk}, "outcomes": []}),
                    encoding="utf-8")

    assert queued_grabs(path) == []
    assert manualgrab.take(path) == []


def test_junk_in_the_queue_does_not_take_real_grabs_down_with_it(tmp_path):
    """take() clears the file before the caller sees the entries, so raising on
    one bad entry destroyed every good one it had just claimed — and the fetch
    loop lost them with no record anywhere."""
    path = tmp_path / "manual.json"
    manualgrab.queue(path, _grab(episode=6))
    data = json.loads(path.read_text(encoding="utf-8"))
    data["queue"]["81339:2:9"] = "not a grab"
    path.write_text(json.dumps(data), encoding="utf-8")

    claimed = manualgrab.take(path)

    assert [g["episode"] for g in claimed] == [6], "the real one survived"
    assert queued_grabs(path) == []


def test_a_page_load_survives_a_hand_edited_queue(web_client):
    client, config_path, _ = web_client
    cfg = web_module.Config.load(config_path)
    pathlib.Path(cfg.manual_file).parent.mkdir(parents=True, exist_ok=True)
    pathlib.Path(cfg.manual_file).write_text(
        json.dumps({"queue": {"81339:2:6": None}, "outcomes": ["nope"]}), encoding="utf-8")

    assert client.get("/grab").status_code == 200


# ── grab_manual's remaining guards ───────────────────────────────────────


def test_a_dry_run_downloads_nothing(tmp_path, monkeypatch):
    """Deleting the dry-run guard from grab_manual left the whole suite green,
    which means `reefarr run --dry-run` with a grab queued would have
    downloaded it and handed it to Sonarr."""
    runner, fetched, imported = _runner(tmp_path, monkeypatch)
    runner.dry_run = True

    outcome = runner.grab_manual(_payload())

    assert outcome["state"] == "dry-run"
    assert fetched == [] and imported == []


def test_a_filename_sonarr_would_misread_is_refused(tmp_path, monkeypatch):
    """The parse check _fulfil keeps, kept here for the same reason: the
    episode title is free text and Sonarr reads "Part 3" or a stray "1x04" in
    it as numbering that overrides the SxxExx we put there on purpose."""
    runner, fetched, _ = _runner(tmp_path, monkeypatch)
    runner.verify_parse = True
    # Sonarr reads it as a different episode, and the title-less retry too
    runner.sonarr.parse = lambda name: {
        "episodes": [{"seasonNumber": 1, "episodeNumber": 4}],
    }

    outcome = runner.grab_manual(_payload())

    assert outcome["state"] == "refused"
    assert "misread" in outcome["detail"]
    assert fetched == [], "and nothing was downloaded"


def test_the_parse_check_lets_a_name_sonarr_reads_correctly_through(tmp_path, monkeypatch):
    runner, fetched, _ = _runner(tmp_path, monkeypatch)
    runner.verify_parse = True

    outcome = runner.grab_manual(_payload())

    assert outcome["state"] == "grabbed" and len(fetched) == 1


def test_the_strip_says_something_is_happening_during_a_grab(tmp_path, monkeypatch):
    """The strip is on every page and reads "idle" until something says
    otherwise. _fulfil never has to say it because run() does; this path has no
    run() over it, so the whole import wait showed as nobody home."""
    runner, _, _ = _runner(tmp_path, monkeypatch)
    seen = []
    real_stage = runner.progress.stage
    monkeypatch.setattr(runner.progress, "stage",
                        lambda text: (seen.append(runner.progress.snapshot().get("state")
                                                  if hasattr(runner.progress, "snapshot") else "set"),
                                      real_stage(text))[1])

    runner.run_manual(_payload())

    assert seen, "precondition: the import wait restates the stage"


def test_the_web_checks_addresses_and_handles_with_manualgrabs_own_rules():
    """check_url and HANDLE moved here from the web package so the loop side
    can hold what it reads back to the same rules. The web keeps its old names
    as imports of these — not copies, which would drift, and a copy loosened on
    one side is a hole the other side thinks is closed."""
    assert web_module.grab_url is manualgrab.check_url
    assert web_module._HANDLE is manualgrab.HANDLE
    assert manualgrab.check_url("https://www.youtube.com/watch?v=jMC66Cq9Hd4") == (
        "https://www.youtube.com/watch?v=jMC66Cq9Hd4", "")
    assert manualgrab.check_url("http://u:p@h/x")[0] == ""
    assert manualgrab.HANDLE.match("jMC66Cq9Hd4")
    assert not manualgrab.HANDLE.match("a/../b")
