"""Title cards as evidence (reefarr/verify/cards.py): what a title is read as, where cards sit,
and when a read may say a file is its own episode or another's.

The thresholds were set on Tish Tash season 1 and The Loud House season 3; what is pinned here is the behaviour they buy, with made-up titles."""

from __future__ import annotations

from reefarr.verify import cards
from reefarr.verify import verdict as v

TITLES = {1: "Play With Us", 2: "Germ Busters", 3: "The Tish Tash Detective Agency",
          4: "Home", 5: "Mathematics Jail", 6: "Dino-Kite"}


def frame(t, *lines):
    return {"t": t, "lines": [[text, 90.0, 0, 10 * i] for i, text in enumerate(lines)]}


def test_a_title_is_matched_whatever_its_case_or_punctuation():
    assert cards.similarity(cards.normalise("DINO-KITE"), cards.normalise("Dino-Kite")) == 1.0
    assert cards.similarity(cards.normalise("Don't Be Sad"), cards.normalise("don t be sad")) == 1.0


def test_a_title_inside_a_longer_line_is_found():
    line = cards.normalise('CAST - "THE MAD SCIENTIST"')
    assert cards.similarity(line, cards.normalise("The Mad Scientist")) == 1.0


def test_two_episodes_with_one_title_say_nothing_for_each_other():
    forms = cards.title_forms({1: "Part 1", 2: "Part 1", 3: "Germ Busters"})
    assert set(forms) == {3}


def test_a_short_title_is_read_only_as_a_whole_line():
    forms = cards.title_forms({4: "Home"})
    assert cards.reads([frame(10, "Home")], forms)[4][0] == 1.0
    assert cards.reads([frame(10, "Home sweet home")], forms)[4][0] == 0.0, "inside a longer line"


def test_a_frame_of_low_confidence_reads_nothing():
    noisy = {"t": 5, "lines": [["Germ Busters", 12.0, 0, 0]]}
    assert cards.reads([noisy], cards.title_forms(TITLES))[2][0] == 0.0


def test_adjacent_lines_are_read_as_one_title():
    forms = cards.title_forms({3: "The Tish Tash Detective Agency"})
    found = cards.reads([frame(16, "The Tish Tash", "Detective Agency")], forms)
    assert found[3][0] == 1.0


# ── the slots ────────────────────────────────────────────────────────────────


def _season(n, at, length=600.0, titles=None):
    """n surveyed files, file i holding its own title at `at` seconds."""
    titles = titles or {i: t for i, t in zip(range(1, 7), TITLES.values())}
    forms = cards.title_forms(titles)
    surveyed = {i: (length, [frame(at, titles[i]), frame(at + 40, "a sign")]) for i in range(1, n + 1)}
    return surveyed, forms, {i: [i] for i in range(1, n + 1)}


def test_files_that_read_their_title_in_one_place_make_a_slot():
    surveyed, forms, claimed = _season(3, 96.0)
    found = cards.slots(surveyed, forms, claimed)
    assert len(found) == 1
    low, high = found[0]
    assert low < 96 / 600 < high


def test_one_file_alone_is_not_a_slot():
    surveyed, forms, claimed = _season(1, 96.0)
    assert cards.slots(surveyed, forms, claimed) == []


def test_titles_read_in_two_places_make_two_slots():
    titles = {1: "Play With Us", 2: "Germ Busters"}
    forms = cards.title_forms(titles)
    surveyed = {i: (600.0, [frame(30, titles[i]), frame(300, titles[i])]) for i in (1, 2)}
    assert len(cards.slots(surveyed, forms, {1: [1], 2: [2]})) == 2


def test_a_window_is_never_narrower_than_the_least():
    assert cards.window((0.16, 0.161), 600.0) == (96.3 - 4.0, 96.3 + 4.0) or \
        cards.window((0.16, 0.161), 600.0)[1] - cards.window((0.16, 0.161), 600.0)[0] >= cards.SLOT_LEAST - 0.01


def test_only_the_seconds_not_read_yet_are_wanted():
    first = cards.wanted([(0.15, 0.17)], 600.0, set())
    assert first and all(90 <= t <= 102 for t in first)
    assert cards.wanted([(0.15, 0.17)], 600.0, set(first)) == []


def test_only_frames_inside_a_slot_count():
    frames = [frame(96, "Play With Us"), frame(300, "Germ Busters")]
    kept = cards.in_slots(frames, [(0.15, 0.17)], 600.0)
    assert [f["t"] for f in kept] == [96]


def test_text_most_files_show_is_dropped_once_there_are_enough_files():
    many = {i: [frame(10, "The Loud House", f"Story {i}")] for i in range(6)}
    assert "the loud house" in cards.common(many)
    assert cards.common({i: many[i] for i in range(3)}) == set(), "too few files to tell by"
    assert cards.without(many[0], {"the loud house"})[0]["lines"][0][0] == "Story 0"


# ── the verdict ──────────────────────────────────────────────────────────────


def scored(**sims):
    return {int(k[1:]): [s, 16.0, f"read {k}"] for k, s in sims.items()}


def test_an_own_title_clear_of_every_other_is_a_match():
    got = cards.judge(scored(e1=1.0, e2=0.3), 1)
    assert got["verdict"] == v.MATCHES and got["other"] is None


def test_an_own_title_close_to_another_is_not_a_match():
    assert cards.judge(scored(e1=0.85, e2=0.8), 1)["verdict"] == v.CANT_TELL


def test_another_title_read_where_the_own_is_not_is_an_accusation():
    got = cards.judge(scored(e1=0.2, e2=0.95), 1)
    assert got["verdict"] == v.LOOKS_LIKE and got["other"] == 2 and got["at"] == 16.0


def test_a_poorly_read_other_title_does_not_accuse():
    assert cards.judge(scored(e1=0.2, e2=0.8), 1)["verdict"] == v.CANT_TELL


def test_an_own_title_that_is_half_there_does_not_let_another_accuse():
    assert cards.judge(scored(e1=0.7, e2=0.95), 1)["verdict"] == v.CANT_TELL


def test_the_files_other_episodes_are_not_rivals():
    both = cards.judge(scored(e1=0.9, e2=0.95), 1, also=(2,))
    assert both["verdict"] == v.MATCHES


def test_nothing_read_is_no_card_at_all():
    assert cards.judge(scored(e1=0.1, e2=0.2), 1) is None
    assert cards.judge(scored(e2=0.9), 1) is None, "the episode has no title that can speak"


def test_a_title_is_never_found_inside_another_word():
    assert cards.similarity("embrace daylight savings", "race day") < 0.8
    assert cards.similarity("storyboard by tea treatman", "tea treat") < 0.8
    assert cards.similarity("cast the mad scientist collin dean", "the mad scientist") == 1.0


def test_reads_that_chain_from_file_to_file_are_not_one_slot():
    titles = {1: "Play With Us", 2: "Germ Busters", 3: "Glacier Biscuit"}
    forms = cards.title_forms(titles)
    # file 1 reads its title every few percent of a file, and file 2 once somewhere in that range
    chained = [frame(t, titles[1]) for t in range(30, 570, 20)]
    surveyed = {1: (600.0, chained), 2: (600.0, [frame(300, titles[2])])}
    found = cards.slots(surveyed, forms, {1: [1], 2: [2]})
    assert all(high - low <= cards.SLOT_WIDEST + 2 * cards.SLOT_SPREAD for low, high in found)
    assert found != [(0.0, 1.0)]


def test_a_slot_never_asks_for_a_frame_at_the_end_of_a_file():
    asked = cards.wanted([(0.97, 1.0)], 600.0, set())
    assert asked and max(asked) <= 599.0


def test_a_title_in_a_stylised_card_that_reads_as_junk_does_not_accuse_the_next_episode():
    scores = {1: [0.2, 16.0, "junk"], 2: [0.55, 16.0, "pipg oreams"]}
    assert cards.judge(scores, 1) is None


def test_a_read_keeps_the_line_as_the_picture_gave_it():
    forms = cards.title_forms({6: "Dino-Kite"})
    assert cards.reads([frame(15, "DINO KITE")], forms)[6][2] == "DINO KITE"


# ── a title is all its words ─────────────────────────────────────────────────


def _card(titles, own, *lines):
    forms = cards.title_forms(titles)
    return cards.judge(cards.reads([frame(20, *lines)], forms), own)


def test_a_sign_that_shares_most_of_a_title_but_not_a_word_of_it_accuses_nothing():
    titles = {1: "Move It or Lose It", 2: "Hello Bikini Bottom!", 3: "Krusty Krab Training Video"}
    got = _card(titles, 1, "City of Bikini Bottom")
    assert got is None or got["verdict"] != v.LOOKS_LIKE
    assert _card(titles, 1, "HELLO BIKINI BOTTOM!")["other"] == 2, "the whole title still accuses"


def test_a_title_is_clear_of_a_rival_that_shares_all_but_a_word_of_it():
    titles = {1: "The Sewers of Bikini Bottom", 2: "Hello Bikini Bottom!", 3: "Gone"}
    assert _card(titles, 1, "The Sewers of Bikini Bottom")["verdict"] == v.MATCHES


def test_words_run_together_on_a_card_are_still_held():
    titles = {1: "Mermaid Man and Barnacle Boy", 2: "Plankton's Army"}
    assert _card(titles, 1, "Mermaidman and Barnacleboy")["verdict"] == v.MATCHES
    assert _card(titles, 2, "MERMAIDMAN AND BARNACLEBOY")["other"] == 1


def test_a_word_read_slightly_wrong_is_held_and_a_short_word_is_not_counted():
    title = cards.normalise("Journey to Bikini Bottom")
    assert cards.words_held(cards.normalise("Journey to Bikinni Botom"), title) == 1.0
    assert cards.words_held(cards.normalise("Journey Bikini Bottom"), title) == 1.0
    assert cards.words_held(cards.normalise("Journey Bikini"), title) == 2 / 3


def test_part_of_a_title_read_on_its_own_says_nothing():
    titles = {1: "Move It or Lose It", 2: "Hello Bikini Bottom!", 3: "Krusty Krab Training Video"}
    assert _card(titles, 1, "Bikini Bottom") is None
