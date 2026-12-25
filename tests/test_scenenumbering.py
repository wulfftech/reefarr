"""Writing the numbers Sonarr's parser expects to read, not the ones we mean.

Nine We Bare Bears episodes were matched correctly and then refused at the last
step: Reefarr wrote S04E06 and Sonarr's /parse answered S03E45. Sonarr reads
a release name the way the scene would, so on a scene-mapped series the SxxExx
in a filename is a *scene* number and gets translated to TVDB on the way in.
Writing TVDB numbers there means writing them twice-translated.

The mapping observed in production, which is what these numbers come from:
    S04E06,07,08 -> S03E45,46,47      S04E10,13..17 -> S04E02,05..09
"""

from __future__ import annotations

from reefarr.sonarr import Episode, Sonarr

from helpers import episode


def _ep(**kw) -> Episode:
    return episode(**kw)


# ── release_numbers: which pair goes in the filename ─────────────────────────


def test_no_scene_mapping_writes_sonarrs_own_numbers():
    """The normal case, and almost every series."""
    ep = _ep(season=4, number=6)
    assert ep.release_numbers == (4, 6)


def test_a_scene_mapping_is_what_gets_written():
    ep = _ep(season=3, number=45)
    ep.scene_season, ep.scene_number = 4, 6
    assert ep.release_numbers == (4, 6)


def test_an_unverified_mapping_is_not_trusted():
    """Sonarr inferred it rather than being told. Acting on a guess is how you
    write a filename that confidently matches a different episode."""
    ep = _ep(season=3, number=45)
    ep.scene_season, ep.scene_number = 4, 6
    ep.scene_unverified = True
    assert ep.release_numbers == (3, 45)


def test_half_a_mapping_is_not_a_mapping():
    """Season without episode (or the reverse) can't address anything."""
    ep = _ep(season=3, number=45)
    ep.scene_season = 4
    assert ep.release_numbers == (3, 45)


# ── reading it off Sonarr's episode resource ─────────────────────────────────


def _episodes_from(payload: dict) -> list[Episode]:
    sonarr = Sonarr("http://sonarr:8989", "key")
    sonarr._get = lambda path, **params: [payload]
    return sonarr.episodes(1)


def _row(**kw) -> dict:
    row = {
        "id": 1, "seriesId": 1, "seasonNumber": 3, "episodeNumber": 45,
        "title": "Lil' Squid", "airDate": "2017-09-11",
        "monitored": True, "hasFile": False,
    }
    row.update(kw)
    return row


def test_scene_fields_are_read_off_the_episode_resource():
    ep, = _episodes_from(_row(sceneSeasonNumber=4, sceneEpisodeNumber=6))
    assert (ep.scene_season, ep.scene_number) == (4, 6)
    assert ep.release_numbers == (4, 6)


def test_absent_scene_fields_read_as_no_mapping():
    ep, = _episodes_from(_row())
    assert (ep.scene_season, ep.scene_number) == (None, None)
    assert ep.release_numbers == (3, 45)


def test_zero_means_no_mapping_not_season_zero():
    """Some Sonarr versions send 0 rather than null. Season 0 is specials, and
    E0 doesn't exist — neither is a number worth writing into a filename."""
    ep, = _episodes_from(_row(sceneSeasonNumber=0, sceneEpisodeNumber=0))
    assert (ep.scene_season, ep.scene_number) == (None, None)
    assert ep.release_numbers == (3, 45)


def test_junk_in_the_scene_fields_reads_as_no_mapping():
    ep, = _episodes_from(_row(sceneSeasonNumber="", sceneEpisodeNumber=None))
    assert ep.release_numbers == (3, 45)


def test_the_unverified_flag_is_carried_through():
    ep, = _episodes_from(
        _row(sceneSeasonNumber=4, sceneEpisodeNumber=6, unverifiedSceneNumbering=True)
    )
    assert ep.scene_unverified is True
    assert ep.release_numbers == (3, 45)
