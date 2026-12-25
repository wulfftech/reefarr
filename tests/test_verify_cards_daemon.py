"""Title cards through the reefarr-verify container's turn: the survey, the places cards are
learned, the verdicts, and a program that is not there.

ffmpeg and Tesseract are faked over test_verify_daemon's library: each file holds the number of
the episode it really is, the fake ffmpeg "cuts" a frame that carries that number and its second,
and the fake Tesseract reads the episode's title off a frame inside the card's place (90 to 96
seconds of a 600 second file) and a sign's text anywhere else.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from reefarr.verify import cards, daemon, ocr, state
from reefarr.verify import verdict as v
from test_verify_daemon import NOW, _ask, _episodes, _until_idle, box  # noqa: F401

TITLES = {1: "Pelican Harbour", 2: "Volcano Meadow", 3: "Glacier Biscuit", 4: "Cactus Tramway",
          5: "Orchard Puppet", 6: "Lighthouse Walrus", 7: "Comet Saddle", 8: "Marble Falcon"}
CARD_AT = (90.0, 96.0)


class CardRun:
    """test_verify_daemon's FakeRun, and ffmpeg's cutting of frames and ffprobe's length."""

    def __init__(self, inner):
        self.inner = inner
        self.cut = []
        self.length = 600.0

    def __call__(self, command, timeout, data=None):
        if command[0] == "ffprobe" and "format=duration" in command:
            return SimpleNamespace(returncode=0, stdout=f"{self.length}\n".encode(), stderr=b"")
        if command[0] == "nice" and "ffmpeg" in command and "-filter_complex" not in command:
            # one frame cut by a seek (vision.cut): none past the file's end
            at = float(command[command.index("-ss") + 1])
            path = command[command.index("-i") + 1]
            self.cut.append((path, at, None, 1))
            if at > self.length:
                return SimpleNamespace(returncode=234, stdout=b"", stderr=b"")
            held = open(path, encoding="utf-8").read().strip()
            with open(command[-1], "w", encoding="utf-8") as fh:
                fh.write(f"{held}:{at}:p")
            return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
        if command[0] == "nice" and "ffmpeg" in command:
            first = float(command[command.index("-ss") + 1])
            path = command[command.index("-i") + 1]
            graph = command[command.index("-filter_complex") + 1]
            step = float(graph.split("fps=1/")[1].split(",")[0])
            count = int(command[command.index("-frames:v") + 1])
            held = open(path, encoding="utf-8").read().strip()
            self.cut.append((path, first, step, count))
            folder = command[-1].rsplit("n%05d.jpg", 1)[0]
            for k in range(count):
                at = first + k * step
                for prefix in ("p", "n"):
                    with open(f"{folder}{prefix}{k + 1:05d}.jpg", "w", encoding="utf-8") as fh:
                        fh.write(f"{held}:{at}:{prefix}")
            return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
        return self.inner(command, timeout, data)


def _tsv(*lines):
    rows = ["level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"]
    for i, text in enumerate(lines):
        for j, word in enumerate(text.split()):
            rows.append(f"5\t1\t{i + 1}\t1\t1\t{j + 1}\t{10 * j}\t{20 * i}\t9\t9\t92\t{word}")
    return "\n".join(rows)


def tesseract(card_in=CARD_AT, titles=TITLES, installed=True):
    seen = []

    def run(command, timeout):
        if not installed:
            raise FileNotFoundError("tesseract")
        if "--version" in command:
            return SimpleNamespace(returncode=0, stdout=b"tesseract 5.3.0\n leptonica", stderr=b"")
        picture = command[command.index("tesseract") + 1]
        seen.append(picture)
        held, at, side = open(picture, encoding="utf-8").read().split(":")
        if side == "n":
            return SimpleNamespace(returncode=0, stdout=_tsv().encode(), stderr=b"")
        text = titles[int(held)] if card_in and card_in[0] <= float(at) <= card_in[1] else "a street sign"
        return SimpleNamespace(returncode=0, stdout=_tsv(text).encode(), stderr=b"")

    run.seen = seen
    return run


@pytest.fixture
def cardbox(box):  # noqa: F811
    box.raw["verify"]["title_cards"] = True
    rows = box.sonarr.episode_rows

    def titled(sid, images=False):
        return [{**row, "title": TITLES[row["episodeNumber"]]} for row in rows(sid, images)]

    box.sonarr.episode_rows = titled
    box.d.run = CardRun(box.run)
    box.d.ocr_run = tesseract()
    return box


def test_a_season_that_shows_its_titles_matches_on_its_cards_as_well(cardbox):
    _ask(cardbox, "77:1")
    _until_idle(cardbox.d, limit=80)
    eps = _episodes(cardbox)
    assert {e["verdict"] for e in eps.values()} == {v.MATCHES}
    assert all(e["card"]["verdict"] == v.MATCHES and "card" in e["basis"] for e in eps.values())
    assert eps["1x03"]["card"]["text"].lower() == "glacier biscuit"
    assert "card" in eps["1x03"]["pictures"]
    season = state.read_results(state.results_path(cardbox.d.cfg.verify_file, 77))["seasons"][1]
    assert season["cards"] == "read"
    assert (state.pictures_dir(cardbox.d.cfg.verify_file) / "503-card.jpg").is_file()


def test_only_a_few_files_are_read_right_through_and_the_rest_at_the_card(cardbox):
    _ask(cardbox, "77:1")
    _until_idle(cardbox.d, limit=80)
    by_file = {}
    for path, first, step, count in cardbox.d.run.cut:
        by_file.setdefault(path, []).append((first, step, count))
    surveyed = [p for p, runs in by_file.items() if any(step == cards.SURVEY_EVERY for _, step, _ in runs)]
    assert len(surveyed) == cards.SURVEY_FILES
    for path, runs in by_file.items():
        if path not in surveyed:
            (first, step, count), = runs
            assert step == cards.SLOT_EVERY and count <= 30 and 80 <= first <= 96, "a short run at the card"


def test_what_was_read_is_kept_so_a_second_check_cuts_nothing(cardbox):
    _ask(cardbox, "77:1")
    _until_idle(cardbox.d, limit=80)
    first = len(cardbox.d.run.cut)
    assert first > 0
    _ask(cardbox, "77:1")
    _until_idle(cardbox.d, limit=80)
    assert len(cardbox.d.run.cut) == first
    kept = state.read_cards(state.cards_path(cardbox.d.cfg.verify_file, 903, 1003), "tesseract-5.3.0")
    assert kept and any("Glacier" in line[0] for f in kept for line in f["lines"])


def test_a_file_filed_as_another_episode_is_accused_by_its_card(cardbox):
    cardbox.sonarr.maps = {1: 1, 2: 2, 3: 4, 4: 3, 5: 5, 6: 6, 7: 7, 8: 8}
    _ask(cardbox, "77")
    _until_idle(cardbox.d, limit=80)
    eps = _episodes(cardbox)
    assert eps["1x04"]["card"]["verdict"] == v.LOOKS_LIKE and eps["1x04"]["card"]["other"] == "1x03"
    assert (eps["1x04"]["verdict"], eps["1x04"]["other"]) == (v.LOOKS_LIKE, "1x03")
    assert "card" in eps["1x04"]["basis"]


def test_a_season_with_no_cards_is_no_evidence_and_says_so(cardbox):
    cardbox.d.ocr_run = tesseract(card_in=None)
    _ask(cardbox, "77:1")
    _until_idle(cardbox.d, limit=80)
    eps = _episodes(cardbox)
    assert {e["verdict"] for e in eps.values()} == {v.MATCHES}
    assert all(e["card"] is None for e in eps.values())
    season = state.read_results(state.results_path(cardbox.d.cfg.verify_file, 77))["seasons"][1]
    assert season["cards"] == "none"
    assert any("no title cards" in line["line"] for line in state.read(cardbox.d.cfg.verify_file)["log"])


def test_tesseract_missing_goes_on_without_cards(cardbox):
    cardbox.d.ocr_run = tesseract(installed=False)
    _ask(cardbox, "77:1")
    _until_idle(cardbox.d, limit=80)
    eps = _episodes(cardbox)
    assert {e["verdict"] for e in eps.values()} == {v.MATCHES}
    assert any("tesseract is not installed" in line["line"]
               for line in state.read(cardbox.d.cfg.verify_file)["log"])


def test_off_it_reads_nothing(cardbox):
    cardbox.raw["verify"]["title_cards"] = False
    seen = cardbox.d.ocr_run.seen
    _ask(cardbox, "77:1")
    _until_idle(cardbox.d, limit=80)
    assert seen == [] and cardbox.d.run.cut == []
    assert all(e["card"] is None for e in _episodes(cardbox).values())


def test_a_file_that_holds_more_stories_than_the_limit_has_no_card_verdict():
    files = {1: list(range(1, cards.MAX_STORIES + 2))}
    raw = {1: {e: [1.0, 16.0, "x"] for e in files[1]}}
    judged = v.judge_season(files, {}, {}, {}, raw)
    assert all(j["card"] is None for j in judged.values())


def test_a_long_file_is_read_a_piece_a_turn_and_a_piece_is_kept(cardbox):
    cardbox.d.run.length = 3600.0
    seen = []
    real = cardbox.d.run.inner

    _ask(cardbox, "77:1")
    steps = _until_idle(cardbox.d, limit=400)
    per_cut = [count for _, _, step, count in cardbox.d.run.cut if step == cards.SURVEY_EVERY]
    assert max(per_cut) <= cards.CHUNK_FRAMES, "no turn reads more than a piece"
    assert len(per_cut) > cards.SURVEY_FILES, "a file took more than one turn"
    assert steps[-1] == "idle" and seen == [] and real is not None


def test_a_file_with_no_size_says_so_and_the_season_goes_on(cardbox):
    cardbox.sonarr.sizes = {3: 0}
    _ask(cardbox, "77:1")
    _until_idle(cardbox.d, limit=80)
    eps = _episodes(cardbox)
    assert eps["1x03"]["card"] is None and "size" in eps["1x03"]["card_said"]
    assert eps["1x04"]["card"]["verdict"] == v.MATCHES


def test_a_title_card_cannot_make_a_still_that_is_sure_into_a_match_it_is_not():
    still = {"verdict": v.LOOKS_LIKE, "other": 4, "own": 1.0, "best": 9.0, "sure": False}
    card = {"verdict": v.MATCHES, "other": None, "own": 0.95, "best": 0.2}
    got = v.combine(still, None, None, card)
    assert got["verdict"] == v.CANT_TELL, "the evidence disagrees: it is not made into either"
