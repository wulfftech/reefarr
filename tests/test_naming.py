"""naming.py: the filename, which is the whole trick.

Get this right and Sonarr's normal import path does everything else. Get it
wrong and you own a folder of orphaned mkvs. The placeholder-title cases below
are not hypothetical — 28 Planet America episodes sat in parse-mismatch because
TVDB titles them "Episode 11" and Sonarr's parser reads that as an absolute
episode number, throwing away the S2019E11 in front of it.
"""

from __future__ import annotations

import pytest

from reefarr import naming


def _name(title="Socialist States of America?", season=2026, episode=23, **kw):
    return naming.release_name(
        "Planet America", season, episode, title,
        kw.pop("height", 720), kw.pop("vcodec", "avc1"), kw.pop("acodec", "mp4a"),
        kw.pop("source", "iview"), **kw,
    )


# ── the shape Sonarr expects ─────────────────────────────────────────────────


def test_the_canonical_name():
    assert _name() == (
        "Planet America - S2026E23 - Socialist States of America "
        "[WEBDL-720p][AAC 2.0][h264]-iview"
    )


def test_four_digit_seasons_survive():
    """Planet America numbers its seasons by year, and Sonarr parses that."""
    assert " - S2026E23 - " in _name()


def test_single_digit_season_and_episode_are_padded():
    assert " - S02E05 - " in _name(season=2, episode=5)


def test_illegal_characters_are_stripped_not_the_words_around_them():
    assert _name(title="Socialist States of America?").endswith(
        "America [WEBDL-720p][AAC 2.0][h264]-iview"
    )


def test_slashes_become_dashes_rather_than_vanishing():
    """Deleting them turned "Monday 2/2/2026" into "222026"."""
    assert " - Monday 2-2-2026 [" in _name(title="Monday 2/2/2026")


# ── placeholder titles ───────────────────────────────────────────────────────


@pytest.mark.parametrize("title", [
    "Episode 11", "episode 11", "Episode11", "Ep 11", "Ep. 11", "Episodes 3",
    "TBA", "tbd", "Untitled", "", "   ",
])
def test_placeholder_titles_are_recognised(title):
    assert naming.is_placeholder_title(title)


@pytest.mark.parametrize("title", [
    "Socialist States of America?", "Episode of Care", "The 11th Hour",
    "Part 3", "Episode Eleven",
])
def test_real_titles_are_not_mistaken_for_placeholders(title):
    assert not naming.is_placeholder_title(title)


def test_a_placeholder_title_is_left_out_of_the_name():
    """"Episode 11" makes Sonarr parse the whole name as absolute episode 11,
    season 0 — it has to not be there."""
    assert _name(title="Episode 11", season=2019, episode=11) == (
        "Planet America - S2019E11 [WEBDL-720p][AAC 2.0][h264]-iview"
    )


def test_dropping_the_title_leaves_no_dangling_separator():
    assert " -  [" not in _name(title="Episode 11")
    assert " - [" not in _name(title="Episode 11")


def test_include_title_false_drops_a_perfectly_good_title_too():
    assert _name(include_title=False) == (
        "Planet America - S2026E23 [WEBDL-720p][AAC 2.0][h264]-iview"
    )


def test_the_release_group_survives_dropping_the_title():
    """The trailing -source is how you tell in Sonarr's UI where a file came from."""
    assert _name(title="Episode 11", source="youtube").endswith("-youtube")


# ── the quality rung, which Sonarr believes ──────────────────────────────
#
# Not cosmetic. Sonarr reads the quality out of the release name and keeps it,
# even when mediainfo disagrees: nine Junior Vets files are 640x360 on disk and
# were recorded as WEBDL-480p, because that's what this used to return for
# anything under 700. Nothing self-corrects it afterwards.


@pytest.mark.parametrize("height, tag", [
    (2160, "WEBDL-2160p"),
    (1080, "WEBDL-1080p"),
    (720, "WEBDL-720p"),
    (480, "WEBDL-480p"),
    (360, "SDTV"),
    (240, "SDTV"),
    (None, "SDTV"),
])
def test_a_height_maps_to_the_rung_sonarr_reads(height, tag):
    assert naming.quality_tag(height) == tag


def test_360p_is_not_called_480p():
    """The one that was wrong. `android` is the only YouTube client still handed
    a real URL for a "Made for Kids" video, and what it gets is 360p."""
    assert naming.quality_tag(360) == "SDTV"


def test_an_unknown_height_claims_the_least_rather_than_the_most():
    """A missing height means the probe didn't say. Guessing high writes a
    number into Sonarr's database that nothing will ever correct."""
    assert naming.quality_tag(None) == "SDTV"
    assert naming.quality_tag(0) == "SDTV"
