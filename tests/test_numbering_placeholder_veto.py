"""A number on a placeholder-titled episode, in a season the listing shows is misnumbered.

The case is Bondi Vet (tvdb 158701). Its re-upload channel labels each
video "Season N Ep M", and from season 7 those labels are not TVDB's: the channel's
"Season 7 Ep 8", Cook Islands, is TVDB's S07E10. TVDB has placeholder titles in that
season ("Episode 3", "Episode 8"). numbering_match has two checks on a claimant, and
both stand aside for a placeholder title: _outranked_by_title, because "Episode 8" is no
more like one video than another, and _title_names, because a placeholder can't be the
claimant's own title. So where its title names the series, the Cook Islands video
takes S07E08 on its number alone.

`placeholder_numbering_veto: true` on a series refuses that claim when a video in the same
listing, numbered for the same season (the claimant among them), is named for a different
episode than the one its number names. That is the season's numbers shown not to be
TVDB's, and a placeholder has nothing else to vouch for it. Off unless a series sets it.

The fixture is synthetic, built from what is recorded about it, because the channel
can't be listed from here. Its invented titles name the series and carry TVDB's names;
the two real titles it keeps do neither. Pinned:

* the case, end to end: off, S07E03 and S07E08 take videos that are other episodes; on,
  neither does, and nothing else the runner plans changes
* the rule, in a small world: what shows a season misnumbered, and what doesn't
* the measurement: on every recorded listing in tests/fixtures it changes nothing, and
  on the one whose numbers are known not to be TVDB's (The Mr. Men Show) it refuses every
  claim a placeholder title would have let stand, each of them wrong
* config.yml, the runner and the series form carry the setting, off by default
"""

from __future__ import annotations

import functools
import json
from pathlib import Path

import pytest
from helpers import candidate, episode
from test_web import _FakeSonarr, web_client  # noqa: F401

import reefarr.runner as runner_mod
from reefarr import matcher, numbering
from reefarr import web as web_module
from reefarr.config import Config, SeriesSpec, SourceSpec
from reefarr.runner import Runner
from reefarr.sources.tenplay import TenplaySource

FIXTURES = Path(__file__).parent / "fixtures"
BONDI_VET = FIXTURES / "bondivet_synthetic_2026_11_22.json"


# ── the case, as the fixture has it ─────────────────────────────────────────


def _bondi_vet():
    """(series title, the listing, Sonarr's episodes, what each video holds) from the fixture."""
    data = json.loads(BONDI_VET.read_text(encoding="utf-8"))
    videos = [candidate(source="youtube", ident=v["id"], title=v["title"], duration=v["duration"])
              for v in data["videos"]]
    episodes = [episode(season=e["season"], number=e["number"], title=e["title"], air=e["air_date"],
                        ident=e["season"] * 100 + e["number"], monitored=e["monitored"],
                        has_file=e["has_file"])
                for e in data["episodes"]]
    holds = {v["id"]: [tuple(pair) for pair in v["is"]] if v["is"] else None for v in data["videos"]}
    return data["series"]["title"], videos, episodes, holds


def _ep(episodes, season, number):
    return next(e for e in episodes if (e.season, e.number) == (season, number))


def test_the_fixture_is_the_recorded_case():
    """S07E08 is a placeholder, S07E10 is Cook Islands, and the one video that claims
    S07E08 is the Cook Islands video: or the tests below prove nothing about the case."""
    series, videos, episodes, holds = _bondi_vet()
    assert _ep(episodes, 7, 8).title == "Episode 8" and _ep(episodes, 7, 3).title == "Episode 3"
    assert _ep(episodes, 7, 10).title == "Cook Islands"
    [claimant] = [v for v in videos if matcher.claimed_numbering(v, series) == (7, 8)]
    assert "Cook Islands" in claimant.title and holds[claimant.id] == [(7, 10)]


def test_the_matcher_takes_cook_islands_for_s07e08_unless_the_series_asks():
    series, videos, episodes, _ = _bondi_vet()
    s07e08 = _ep(episodes, 7, 8)

    hit = matcher.numbering_match(s07e08, videos, series, listing=videos, episodes=episodes)
    assert hit is not None and "Cook Islands" in hit[0].title, "precondition: the gap, as recorded"
    assert matcher.numbering_match(s07e08, videos, series, listing=videos, episodes=episodes,
                                   placeholder_veto=False) == hit
    assert matcher.numbering_match(s07e08, videos, series, listing=videos, episodes=episodes,
                                   placeholder_veto=True) is None


class _Listing:
    """The source as the runner sees it: the fixture's listing, and a probe that finds
    what the listing said (a dry run never downloads)."""

    name = "youtube"
    ytdl_opts: dict = {}

    def __init__(self, cands):
        self._cands = cands

    def enumerate(self, limit):
        return self._cands[:limit]

    def resolve(self, cand):
        return cand


class _Sonarr:
    def __init__(self, title, episodes):
        self.series = {"id": 7, "tvdbId": 158701, "title": title, "monitored": True}
        self.all = episodes

    def series_by_tvdb(self, tvdb_id):
        return self.series

    def wanted(self, series_id, seasons=None, seasons_from=None, ignore_air_date=False, ended=False):
        return [e for e in self.all if e.season and e.monitored and not e.has_file]

    def episodes(self, series_id):
        return list(self.all)


def _planned(tmp_path, monkeypatch, **spec):
    """What a dry cycle plans for the fixture's series: {(season, number): video}."""
    title, videos, episodes, _ = _bondi_vet()
    cfg = Config(
        sonarr_url="http://sonarr.invalid", sonarr_api_key="key",
        staging_dir=tmp_path / "staging", sonarr_staging_dir="/downloads/reefarr",
        series=[SeriesSpec(tvdb_id=158701, sources=[
            SourceSpec(type="youtube", options={"url": "https://www.youtube.com/@reuploads"})], **spec)],
        probe_cache=tmp_path / "probe-cache.json", catalogue_cache=tmp_path / "catalogue-cache.json",
        max_per_run=10_000,
    )
    monkeypatch.setattr(runner_mod, "build", lambda *a, **kw: _Listing(videos))
    runner = Runner(cfg, _Sonarr(title, episodes), dry_run=True, verify_parse=False)
    plans, real = [], runner._plan
    runner._plan = lambda *a, **kw: plans.append(real(*a, **kw)) or plans[-1]
    runner.run()
    by_id = {e.id: e for e in episodes}
    return {(by_id[eid].season, by_id[eid].number): cand for eid, (cand, _) in plans[0].assignments.items()}


def test_left_as_it_ships_two_placeholder_episodes_take_other_episodes_videos(tmp_path, monkeypatch):
    """The default: nothing on the series, so the gap is as it was found."""
    _, _, _, holds = _bondi_vet()
    landed = _planned(tmp_path, monkeypatch)

    assert holds[landed[(7, 3)].id] == [(7, 4)], "S07E03 took S07E04's video"
    assert holds[landed[(7, 8)].id] == [(7, 10)], "S07E08 took Cook Islands, S07E10's"


def test_with_the_veto_neither_does_and_nothing_else_the_runner_plans_changes(tmp_path, monkeypatch):
    off = _planned(tmp_path / "off", monkeypatch)
    on = _planned(tmp_path / "on", monkeypatch, placeholder_numbering_veto=True)

    assert {k: v.id for k, v in off.items() if k not in {(7, 3), (7, 8)}} == {k: v.id for k, v in on.items()}
    assert (7, 3) in off and (7, 8) in off


def test_with_the_veto_every_video_planned_is_the_episode_it_lands_on(tmp_path, monkeypatch):
    _, _, _, holds = _bondi_vet()
    on = _planned(tmp_path, monkeypatch, placeholder_numbering_veto=True)

    assert on, "precondition: the series matches at all"
    for slot, video in on.items():
        assert holds[video.id] == [slot], f"S{slot[0]:02d}E{slot[1]:02d} took {video.title!r}"


def test_the_two_recorded_titles_name_no_series_so_their_numbers_are_not_read():
    """'Dog Jumps Out Of Moving Car | Season 3 Ep 9' is S03E09 and says so, but a number
    is only read in a title that names the series (names_series), and this doesn't. So the
    case above stands on the fixture's invented titles, which carry "Bondi Vet": whether the
    channel's own do is not recorded. The 2368-second two-episode upload states no number."""
    series, videos, _, _ = _bondi_vet()
    dog = next(v for v in videos if v.id == "EOqeapbRLec")
    penguin = next(v for v in videos if v.id == "7HJhJJT1d9s")

    assert numbering.parse(dog.title) == (3, 9) and matcher.claimed_numbering(dog, series) is None
    assert numbering.parse(penguin.title) is None and penguin.duration == 2368


# ── the rule, in a small world ──────────────────────────────────────────────

SHOW = "Harbour Vet"


def _e(season, number, title):
    return episode(season=season, number=number, title=title, air="2015-07-06", ident=season * 100 + number)


def _vid(season, number, name=None):
    """A video the way the channel labels them, with the name it gives it, or none."""
    title = f"{SHOW} Season {season} Ep {number}" + (f" | {name}" if name else "")
    return candidate(source="youtube", ident=f"v{season}-{number}-{name}", title=title, duration=2600)


def _match(ep, videos, episodes, veto=True, listing=None):
    return matcher.numbering_match(ep, videos, SHOW, listing=listing if listing is not None else videos,
                                   episodes=episodes, placeholder_veto=veto)


SEASON_7 = [_e(7, 1, "Shark Bay"), _e(7, 2, "Episode 2"), _e(7, 3, "Koala Hospital"),
            _e(7, 4, "Cook Islands"), _e(7, 5, "Night Shift")]


def test_a_claimant_named_for_another_episode_is_refused_on_a_placeholder():
    """The recorded case, alone: the one video claiming E02 is Cook Islands, which is E04."""
    s07e02 = SEASON_7[1]
    videos = [_vid(7, 2, "Cook Islands")]

    assert _match(s07e02, videos, SEASON_7, veto=False) is not None, "precondition: the number alone stands"
    assert _match(s07e02, videos, SEASON_7) is None


def test_a_neighbour_named_for_another_episode_is_enough():
    """The claimant names nothing ("Season 7 Ep 2" and no name), but the channel's Ep 3 is
    Cook Islands, which is E04: the season's numbers are not TVDB's, and the label is the
    same number that has just been shown wrong."""
    s07e02 = SEASON_7[1]
    videos = [_vid(7, 2), _vid(7, 3, "Cook Islands")]

    assert _match(s07e02, videos, SEASON_7, veto=False)[0] is videos[0], "precondition"
    assert _match(s07e02, videos, SEASON_7) is None


def test_a_season_whose_numbers_agree_keeps_its_placeholder_claims():
    """Every titled video in the season names the episode its number names, and the one
    on the placeholder names something TVDB doesn't have: no reason to doubt the number."""
    s07e02 = SEASON_7[1]
    videos = [_vid(7, 1, "Shark Bay"), _vid(7, 2, "Turtle Tide"), _vid(7, 3, "Koala Hospital"),
              _vid(7, 4, "Cook Islands")]

    assert _match(s07e02, videos, SEASON_7)[0] is videos[1]


def test_another_seasons_numbers_say_nothing_about_this_one():
    """Season 6 is misnumbered (its Ep 1 is E02's); season 7 is not looked at for it."""
    season_6 = [_e(6, 1, "Wombat Burrow"), _e(6, 2, "Sea Eagle")]
    s07e02 = SEASON_7[1]
    videos = [_vid(6, 1, "Sea Eagle"), _vid(7, 2, "Turtle Tide")]

    assert _match(s07e02, videos, season_6 + SEASON_7)[0] is videos[1]
    assert _match(season_6[0], videos, season_6 + SEASON_7, veto=False) is None, \
        "precondition: season 6's video is refused for naming another episode"


def test_a_channel_that_only_labels_shows_nothing():
    """No video names an episode, so nothing can show the numbers wrong, and the number
    is all there is: the case numbering was written for."""
    s07e02 = SEASON_7[1]
    videos = [_vid(7, n) for n in range(1, 6)]

    assert _match(s07e02, videos, SEASON_7)[0] is videos[1]


def test_the_season_is_read_from_the_whole_listing():
    """The video that shows the season misnumbered has already been taken by the episode
    its title names, so it is not among the candidates still free. Whether a channel's
    numbers are TVDB's is a fact about the channel, and numbering_match asks `listing`."""
    s07e02 = SEASON_7[1]
    label, witness = _vid(7, 2), _vid(7, 3, "Cook Islands")

    assert _match(s07e02, [label], SEASON_7, listing=[label])[0] is label, "precondition"
    assert _match(s07e02, [label], SEASON_7, listing=[label, witness]) is None


def test_a_titled_episode_is_left_to_the_checks_it_already_has():
    """E05 has a real title, so _outranked_by_title and _title_names already speak for it;
    the veto adds nothing there, in a misnumbered season or out of one."""
    s07e05 = SEASON_7[4]
    for videos in ([_vid(7, 5, "Turtle Tide")],
                   [_vid(7, 5, "Turtle Tide"), _vid(7, 3, "Cook Islands")]):
        assert _match(s07e05, videos, SEASON_7) == _match(s07e05, videos, SEASON_7, veto=False)
        assert _match(s07e05, videos, SEASON_7) is not None


def test_a_number_sonarr_does_not_have_shows_nothing():
    """There is no episode to hold the video's title against, so it is no evidence."""
    s07e02 = SEASON_7[1]
    videos = [_vid(7, 2), _vid(7, 9, "Cook Islands")]

    assert _match(s07e02, videos, SEASON_7)[0] is videos[0]


def test_without_the_series_episode_list_nothing_changes():
    s07e02 = SEASON_7[1]
    videos = [_vid(7, 2, "Cook Islands")]

    assert _match(s07e02, videos, None)[0] is videos[0]


def test_a_number_that_is_not_two_ints_in_the_listing_is_no_evidence_and_does_not_raise():
    """Candidate.numbering is a field anything can set, and the catalogue cache is a
    file anyone can edit: the runner's waited_on says why a raise here is a failed series."""
    s07e02 = SEASON_7[1]
    label = _vid(7, 2)
    odd = [candidate(source="youtube", ident=f"odd{n}", title=f"{SHOW} | Cook Islands", numbering=value)
           for n, value in enumerate(([7, 4], ([7], 4), "S07E04", {"season": 7}, 7))]

    assert _match(s07e02, [label], SEASON_7, listing=[label, *odd])[0] is label


def test_the_log_says_which_video_showed_the_season_misnumbered(caplog):
    s07e02 = SEASON_7[1]
    videos = [_vid(7, 2), _vid(7, 3, "Cook Islands")]

    with caplog.at_level("DEBUG", logger=matcher.log.name):
        _match(s07e02, videos, SEASON_7)

    said = " ".join(r.getMessage() for r in caplog.records)
    assert videos[1].title in said and "S07E03" in said and "S07E04" in said, said


# ── measured on every recorded listing ──────────────────────────────────────


@functools.cache
def _recorded():
    """{what: (series title, listing, Sonarr's episodes)} for every recorded listing in
    tests/fixtures that has the series' episodes recorded beside it."""
    out = []
    mrmen = json.loads((FIXTURES / "mrmen_2026_09_28.json").read_text(encoding="utf-8"))
    out.append(("The Mr. Men Show playlists", mrmen["series_title"],
                [candidate(source="youtube", ident=c["id"], title=c["title"], duration=c["duration"])
                 for c in mrmen["claimants"]],
                [episode(season=e["season"], number=e["number"], title=e["title"], air=e["air_date"],
                         ident=e["season"] * 100 + e["number"], has_file=e["has_file"],
                         monitored=e["monitored"]) for e in mrmen["episodes"]]))

    classic = json.loads((FIXTURES / "mrmen_classic_channel_2026_09_28.json").read_text(encoding="utf-8"))
    classic_eps = [episode(season=e["season"], number=e["number"], title=e["title"], air=e["air_date"],
                           ident=e["season"] * 100 + e["number"]) for e in classic["episodes"]]
    out.append(("the Mr Men channel", classic["series"]["title"],
                [candidate(source="youtube", ident=v["id"], title=v["title"], duration=v["duration"])
                 for v in classic["videos"]], classic_eps))
    trimmed = json.loads((FIXTURES / "mrmenofficial_videos_2026_09_28.json").read_text(encoding="utf-8"))
    out.append(("the Mr Men channel, 40 deep", classic["series"]["title"],
                [candidate(source="youtube", ident=v["id"], title=v["title"], duration=v["duration"])
                 for v in trimmed["first_40"] + trimmed["further_in"]], classic_eps))
    cached = json.loads((FIXTURES / "catalogue_cache_2026_10_04.json").read_text(encoding="utf-8"))
    out.append(("the Mr Men catalogue cache", classic["series"]["title"],
                [candidate(source=c["source"], ident=c["id"], title=c["title"], duration=c["duration"])
                 for c in cached["81339:youtube"]["candidates"]], classic_eps))

    tenplay = json.loads((FIXTURES / "tenplay_the_loud_house_2026_10_08.json").read_text(encoding="utf-8"))
    src = TenplaySource(tenplay["show"])
    src._get = lambda path, params=None, text=False: next(
        r["body"] for r in tenplay["responses"] if (r["path"], r["params"], r["text"]) == (path, params, text))
    loud = json.loads((FIXTURES / "sonarr_the_loud_house_2026_10_08.json").read_text(encoding="utf-8"))
    out.append(("10's Loud House", loud["title"], src.enumerate(10_000),
                [episode(season=e["season"], number=e["number"], title=e["title"], air=e["air_date"], ident=n)
                 for n, e in enumerate(loud["episodes"], 1)]))
    return {what: rest for what, *rest in out}


RECORDED = ("The Mr. Men Show playlists", "the Mr Men channel", "the Mr Men channel, 40 deep",
            "the Mr Men catalogue cache", "10's Loud House")


def _every_episode(series, listing, episodes, veto):
    return {e.id: matcher.numbering_match(e, listing, series, listing=listing, episodes=episodes,
                                          placeholder_veto=veto)
            for e in episodes if e.season}


@pytest.mark.parametrize("what", RECORDED)
def test_on_every_recorded_listing_it_changes_nothing(what):
    """Every episode Sonarr has, against the whole listing, with the veto and without.
    None of these Sonarr lists has a placeholder title, which is why: the four 10
    listings with no Sonarr list beside them can't move it either, since every card
    that states a number has no title to name an episode with (test_tenplay)."""
    assert set(RECORDED) == set(_recorded())
    series, listing, episodes = _recorded()[what]
    assert _every_episode(series, listing, episodes, True) == _every_episode(series, listing, episodes, False)


def test_where_the_numbers_are_known_wrong_it_refuses_what_a_placeholder_would_let_stand():
    """The Mr. Men Show's playlists, whose printed numbers are not TVDB's (see
    test_numbering_names_another_episode). Make each episode a claimant's number names a
    placeholder, one at a time: without the veto every claimant takes it, and each is the
    wrong video, since its own title names an episode with a file. With the veto, none."""
    series, claimants, episodes = _recorded()["The Mr. Men Show playlists"]
    stood = refused = 0
    for cand in claimants:
        season, number = numbering.parse(cand.title)
        blanked = [episode(season=e.season, number=e.number, title=f"Episode {e.number}", air="2008-09-01",
                           ident=e.id) if (e.season, e.number) == (season, number) else e for e in episodes]
        slot = next(e for e in blanked if (e.season, e.number) == (season, number))
        off = matcher.numbering_match(slot, claimants, series, listing=claimants, episodes=blanked)
        on = matcher.numbering_match(slot, claimants, series, listing=claimants, episodes=blanked,
                                     placeholder_veto=True)
        stood += off is not None and off[0] is cand
        refused += off is not None and on is None
    assert (stood, refused) == (8, 8)


# ── config.yml, and the series form ─────────────────────────────────────────


def _load(tmp_path, monkeypatch, series):
    import reefarr.config as config_mod

    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: {"series": series})
    path = tmp_path / "config.yml"
    path.write_text("ignored, safe_load is stubbed", encoding="utf-8")
    return config_mod.Config.load(path)


SOURCE = {"type": "youtube", "url": "https://www.youtube.com/@reuploads"}


def test_off_unless_a_series_says_so(tmp_path, monkeypatch):
    assert SeriesSpec.__dataclass_fields__["placeholder_numbering_veto"].default is False
    cfg = _load(tmp_path, monkeypatch, [{"tvdb_id": 158701, "sources": [SOURCE]}])
    assert cfg.series[0].placeholder_numbering_veto is False


@pytest.mark.parametrize("value", [True, False])
def test_config_yml_turns_it_on_or_off(tmp_path, monkeypatch, value):
    cfg = _load(tmp_path, monkeypatch, [{"tvdb_id": 158701, "placeholder_numbering_veto": value,
                                         "sources": [SOURCE]}])
    assert cfg.series[0].placeholder_numbering_veto is value


@pytest.mark.parametrize("value", ["true", "yes", 1, [True], {"on": True}])
def test_anything_but_true_or_false_is_refused_by_name(tmp_path, monkeypatch, value):
    """A typo read as off would let the very matches it is there to stop back in, with
    nothing said: so it stops the load, by name, as a bad shape does."""
    with pytest.raises(SystemExit, match="series 158701: placeholder_numbering_veto has to be true or false"):
        _load(tmp_path, monkeypatch, [{"tvdb_id": 158701, "placeholder_numbering_veto": value,
                                       "sources": [SOURCE]}])


FORM = {"s1_type": "youtube", "s1_value": "https://www.youtube.com/@reuploads"}


def test_the_form_writes_it_only_when_ticked():
    assert "placeholder_numbering_veto" not in web_module._entry_from_form(158701, FORM)
    entry = web_module._entry_from_form(158701, {**FORM, "placeholder_numbering_veto": "1"})
    assert entry["placeholder_numbering_veto"] is True


def test_it_survives_a_round_trip_through_the_edit_form():
    entry = {"tvdb_id": 158701, "placeholder_numbering_veto": True, "sources": [dict(SOURCE)]}

    assert web_module._form_refusal(entry) is None, "the form owns the key, so it can save the series"
    form = web_module._form_from_entry(entry)
    assert form["placeholder_numbering_veto"] == "1"
    assert web_module._entry_from_form(158701, form)["placeholder_numbering_veto"] is True

    form = web_module._form_from_entry({**entry, "placeholder_numbering_veto": False})
    assert "placeholder_numbering_veto" not in web_module._entry_from_form(158701, form)


def test_the_add_form_offers_it_unticked(web_client):  # noqa: F811
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Missing Show", "monitored": True}]

    flat = " ".join(client.get("/series/2").get_data(as_text=True).split())
    start = flat.index('<input type="checkbox" name="placeholder_numbering_veto"')

    assert "checked" not in flat[start:flat.index(">", start) + 1]


def test_the_edit_form_shows_it_ticked(web_client):  # noqa: F811
    client, config_path, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Missing Show", "monitored": True}]
    client.post("/series/2", data={"s1_type": "iview", "s1_value": "bluey",
                                   "placeholder_numbering_veto": "1", "confirm": "1"})

    import ruamel.yaml
    doc = ruamel.yaml.YAML().load(config_path.read_text(encoding="utf-8"))
    assert next(s for s in doc["series"] if s["tvdb_id"] == 2)["placeholder_numbering_veto"] is True
    flat = " ".join(client.get("/series/2/edit").get_data(as_text=True).split())
    start = flat.index('<input type="checkbox" name="placeholder_numbering_veto"')
    assert "checked" in flat[start:flat.index(">", start) + 1]
