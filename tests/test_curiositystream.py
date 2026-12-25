"""CuriosityStream: reading a collection, and knowing when not to claim a number.

The listing half is testable without a network or a subscription, because
CuriosityStream's series endpoint is public — the payloads below are trimmed
from real responses for series 2, "Curious Minds: The Internet".
"""

from __future__ import annotations

import pytest

from reefarr import credentials, ytdlopts
from reefarr.sources import build
from reefarr.sources.curiositystream import CuriositystreamSource, series_id


def payload(*media, title="Curious Minds: The Internet"):
    return {"id": 2, "title": title, "is_numbered_series": True, "media": list(media)}


def row(media_id, title, number=None, order=None, duration=158):
    out = {"id": media_id, "title": title, "duration": duration, "year_produced": 2015}
    if number is not None:
        out["episode_number_display"] = f"Episode {number}"
    if order is not None:
        out["collection_order"] = order
    return out


def source(data, season=None, logged_in=False, **kw):
    src = CuriositystreamSource(series="2", season=season, **kw)
    src._get = lambda: data
    if logged_in:
        src.ytdl_opts = {"username": "viewer@example.com", "password": "hunter2"}
    return src


# ── what people actually paste ─────────────────────────────────────────────


@pytest.mark.parametrize("given", [
    "2",
    " 2 ",
    "https://curiositystream.com/series/2",
    "https://app.curiositystream.com/collection/2",
    "https://curiositystream.com/series/2?utm_source=whatever",
])
def test_a_series_id_is_found_in_whatever_was_pasted(given):
    assert series_id(given) == "2"


def test_something_with_no_id_in_it_is_no_id():
    """Not asked for, and so never in a request's address or the warning a failed
    one writes (test_source_addresses_are_checked)."""
    assert series_id("curious-minds") == ""
    assert series_id("https://curiositystream.com/video/2?token=abc") == ""


# ── the listing ────────────────────────────────────────────────────────────


def test_a_collection_becomes_candidates():
    src = source(payload(row(2, "How Did You Develop The Internet?", number=1, order=0)))
    [cand] = src.enumerate(40)
    assert cand.source == "curiositystream"
    assert cand.id == "2"
    assert cand.url == "https://curiositystream.com/video/2"
    assert cand.title == "How Did You Develop The Internet?"
    assert cand.duration == 158


def test_a_candidate_carries_no_air_date():
    """The API has year_produced and nothing finer. Inventing a date from it
    would hand the matcher something that looks like evidence and isn't."""
    src = source(payload(row(2, "Anything", number=1, order=0)))
    assert src.enumerate(40)[0].air_date is None


def test_a_dead_api_lists_nothing_rather_than_raising():
    assert source(None).enumerate(40) == []


def test_a_row_with_no_id_is_skipped():
    src = source(payload({"title": "no id here"}, row(2, "Real", number=1)))
    assert [c.id for c in src.enumerate(40)] == ["2"]


def test_episodes_come_back_in_collection_order():
    src = source(payload(
        row(147, "Third", number=3, order=2),
        row(2, "First", number=1, order=0),
        row(143, "Second", number=2, order=1),
    ), season=1)
    assert [c.title for c in src.enumerate(40)] == ["First", "Second", "Third"]


def test_the_catalogue_limit_keeps_the_start_of_a_collection():
    """Opposite of iview, and for a reason: iview's listing is a catch-up
    window where the newest is what's still there, but a collection is a whole
    show in order and a backfill wants the front of it."""
    src = source(payload(*[row(i, f"Ep {i}", number=i, order=i - 1) for i in range(1, 10)]), season=1)
    assert [c.title for c in src.enumerate(3)] == ["Ep 1", "Ep 2", "Ep 3"]


# ── numbering: only when the config said which season ──────────────────────


def test_a_season_turns_a_stated_episode_number_into_numbering():
    src = source(payload(row(143, "Balancing Privacy", number=2, order=1)), season=1)
    assert src.enumerate(40)[0].numbering == (1, 2)


def test_without_a_season_nothing_is_numbered():
    """"Episode 2" can't be placed on its own, and matcher.numbering_match
    refuses to guess a season — so don't hand it half a claim."""
    src = source(payload(row(143, "Balancing Privacy", number=2, order=1)))
    assert src.enumerate(40)[0].numbering is None


def test_the_stated_number_beats_the_position_in_the_list():
    """A collection carrying a trailer at index 0 shifts collection_order by
    one for everything after it. episode_number_display is the publisher
    saying what the episode is actually called."""
    src = source(payload(row(143, "Balancing Privacy", number=2, order=5)), season=1)
    assert src.enumerate(40)[0].numbering == (1, 2)


def test_the_position_is_used_when_nothing_states_a_number():
    src = source(payload(row(143, "Balancing Privacy", order=1)), season=1)
    assert src.enumerate(40)[0].numbering == (1, 2)  # collection_order is zero-based


def test_a_row_with_neither_number_nor_position_claims_nothing():
    src = source(payload(row(143, "Balancing Privacy")), season=1)
    assert src.enumerate(40)[0].numbering is None


# ── validate: four outcomes, and only one of them refuses a save ───────────


def test_a_series_that_does_not_exist_blocks_the_save():
    verdict = source(None).validate(40)
    assert (verdict.ok, verdict.usable) == (False, False)
    assert "no series with the id" in verdict.summary


def test_a_real_series_with_no_episodes_warns_but_saves():
    verdict = source(payload()).validate(40)
    assert (verdict.ok, verdict.usable) == (True, False)
    assert "lists no episodes" in verdict.summary


def test_no_login_is_a_warning_not_a_refusal():
    """The listing is public, so the id can be checked before a password has
    been typed. But every download would fail, and finding that out an hour
    later from a pile of "download failed" rows is the thing being avoided."""
    verdict = source(payload(row(2, "Anything", number=1, order=0)), season=1).validate(40)
    assert (verdict.ok, verdict.usable) == (True, False)
    assert "no CuriosityStream login is set" in verdict.summary
    assert verdict.counted == 1  # it still says what it found


def test_a_logged_in_collection_with_a_season_is_fine():
    verdict = source(payload(row(2, "Anything", number=1, order=0)),
                     season=1, logged_in=True).validate(40)
    assert (verdict.ok, verdict.usable) == (True, True)
    assert "numbered as season 1" in verdict.summary
    assert verdict.titles == ["Anything"]


def test_a_logged_in_collection_without_a_season_says_titles_only():
    verdict = source(payload(row(2, "Anything", number=1, order=0)), logged_in=True).validate(40)
    assert (verdict.ok, verdict.usable) == (True, True)
    assert "match on title only" in verdict.summary


# ── build() is what actually hands the login over ──────────────────────────


def test_build_merges_the_stored_login_into_the_sources_ytdl_options(tmp_path, monkeypatch):
    for var in credentials.ENV_VARS["curiositystream"]:
        monkeypatch.delenv(var, raising=False)
    store = tmp_path / "credentials.json"
    credentials.save(store, "curiositystream", "viewer@example.com", "hunter2")

    src = build("curiositystream", {"series": "2", "season": 1}, store)

    assert src.ytdl_opts["username"] == "viewer@example.com"
    assert src.ytdl_opts["password"] == "hunter2"


def test_build_without_a_login_still_produces_a_usable_source(tmp_path, monkeypatch):
    """Refusing to build would turn "you haven't set a password yet" into
    "unknown source type"."""
    for var in credentials.ENV_VARS["curiositystream"]:
        monkeypatch.delenv(var, raising=False)
    src = build("curiositystream", {"series": "2"}, tmp_path / "nothing.json")
    assert src.ytdl_opts == {}


def test_a_free_source_is_never_asked_for_a_login(tmp_path):
    src = build("iview", {"show": "planet-america"}, tmp_path / "credentials.json")
    assert src.NETRC_SERVICE is None
    assert src.ytdl_opts == {}


def test_a_password_never_reaches_the_probe_cache_key(tmp_path, monkeypatch):
    """A short hash of a blob whose other fields are knowable is an oracle, and
    it would sit in a cache file next to the probe results."""
    for var in credentials.ENV_VARS["curiositystream"]:
        monkeypatch.delenv(var, raising=False)
    store = tmp_path / "credentials.json"

    credentials.save(store, "curiositystream", "viewer@example.com", "hunter2")
    one = ytdlopts.fingerprint(build("curiositystream", {"series": "2"}, store).ytdl_opts)
    credentials.save(store, "curiositystream", "viewer@example.com", "a different password")
    two = ytdlopts.fingerprint(build("curiositystream", {"series": "2"}, store).ytdl_opts)

    assert one == two
