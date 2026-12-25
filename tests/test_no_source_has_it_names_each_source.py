"""A "no source has it" row names each source on one line, and tells two of one type apart.

A row names a source when its listing stopped at its catalogue_limit, and when a
title_strip on it would make some of the series' unmatched episodes exact titles, and a
log line beside each names it too. A source is named by its label, and by its type when
it has none (SourceSpec.label), so two of one type with no label would read the same: a
playlist and a channel added on the series form with Label left blank, or two
CuriosityStream collections the Manage shows scan added (manage.source_entry writes no
label). "youtube stopped at its catalogue_limit of 40 ...; youtube stopped at its
catalogue_limit of 40 ..." doesn't say which to raise. So where another source of the
series would read the same, each is numbered by its place in `sources:`, as Config.load's
refusals number a source: "source 2 (youtube)". A name no other source shares reads as
it is.

A label is a field on the series form, which any page on the LAN can post to, and a line
of config.yml, and the form keeps it as posted but for its ends. A row is kept in the
status cache, drawn on the tracked-series page and printed as a line of the one-shot
report, and the log is read a line at a time, so a line break, an escape or a
right-to-left override in a label would split a report line or forge a log line. The
name is one line of printable characters, cut at nearmiss.ROW_CHARS, as a row shows a
title (nearmiss.on_a_row), and a label with nothing printable in it is no label.
"""

from __future__ import annotations

import dataclasses
import logging

from helpers import candidate, episode

import reefarr.runner as runner_mod
from test_cataloguecache import make_runner
from reefarr.config import SeriesSpec, SourceSpec
from reefarr.manage import source_entry
from reefarr.nearmiss import ROW_CHARS
from reefarr.sources import Source
from reefarr.sources.curiositystream import CuriositystreamSource

SHOW = "Deep Planet"
NOBODY = episode(season=1, number=9, title="Not In Any Listing", air="2020-03-04", ident=109)
# what a row says after the name of a source whose listing stopped at its limit
STOPPED = " stopped at its catalogue_limit of {} and may have more further in: raise it to look further"
# a label as a POST from any page on the LAN can save one, and the one line a row
# and the log make of it
HOSTILE = "off‮icial\nERROR forged line\x1b[31m"
ONE_LINE = "official ERROR forged line[31m"


def _stopped(name: str, limit: int) -> str:
    return name + STOPPED.format(limit)


def _warnings(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


def _named_in_warnings(caplog) -> list[str]:
    """The name each catalogue_limit warning gives its source, in the order logged."""
    return [said.removeprefix("  ").split(": stopped at its catalogue_limit")[0] for said in _warnings(caplog)]


def _suggested(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if "title_strip" in r.getMessage()]


def _plan(tmp_path, spec, wanted, caplog, **cfg):
    """(the plan, {episode id: its row's detail} for each episode it left unmatched),
    with what the log said in caplog."""
    runner = make_runner(tmp_path, max_probes_per_run=0, **cfg)
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="reefarr.runner"):
        plan = runner._plan(spec, wanted, SHOW)
    return plan, {ep.id: runner._fulfil(spec, SHOW, ep, plan).detail for ep in wanted if ep.id not in plan.assignments}


# ── two collections the scan added ───────────────────────────────────────────


def _collections(monkeypatch, by_series: dict[str, list[tuple[str, str, int]]]):
    """CuriosityStream's series endpoint, answering for each collection id with its
    episodes, each (media id, title, number)."""

    def answer(source):
        return {"id": int(source.series), "title": SHOW,
                "media": [{"id": media_id, "title": title, "duration": 1500,
                           "episode_number_display": f"Episode {number}"}
                          for media_id, title, number in by_series[source.series]]}

    monkeypatch.setattr(CuriositystreamSource, "_get", answer)


def _scanned(key: str, season: int) -> SourceSpec:
    """A sources: entry exactly as the Manage shows scan writes one, which has no label."""
    entry = source_entry({"platform": "curiositystream", "key": key, "season": season})
    assert entry is not None and "label" not in entry, entry
    return SourceSpec(type=entry["type"], options={k: v for k, v in entry.items() if k != "type"})


FIRST = [("101", "Abyssal Plains", 1), ("102", "Coral Cities", 2), ("103", "Kelp Forests", 3),
         ("104", "Ice Shelves", 4)]
SECOND = [("201", "Polar Night", 1), ("202", "Ring Of Fire", 2), ("203", "Salt Flats", 3),
          ("204", "Sky Islands", 4)]


def test_two_collections_the_scan_added_are_numbered_by_their_place(tmp_path, monkeypatch, caplog):
    _collections(monkeypatch, {"11": FIRST, "22": SECOND})
    spec = SeriesSpec(tvdb_id=85545, sources=[_scanned("11", 1), _scanned("22", 2)])

    plan, rows = _plan(tmp_path, spec, [NOBODY], caplog, catalogue_limit=3)

    assert rows[NOBODY.id] == ("no source has it; " + _stopped("source 1 (curiositystream)", 3) + "; "
                               + _stopped("source 2 (curiositystream)", 3))
    assert _named_in_warnings(caplog) == ["source 1 (curiositystream)", "source 2 (curiositystream)"]
    assert plan.full_listings == [("source 1 (curiositystream)", 3), ("source 2 (curiositystream)", 3)]


def test_and_a_row_says_which_of_the_two_stopped(tmp_path, monkeypatch, caplog):
    """Only the second collection is as long as the limit, and the row says it was
    the second: the first's name would read the same."""
    _collections(monkeypatch, {"11": FIRST[:2], "22": SECOND})
    spec = SeriesSpec(tvdb_id=85545, sources=[_scanned("11", 1), _scanned("22", 2)])

    _, rows = _plan(tmp_path, spec, [NOBODY], caplog, catalogue_limit=3)

    assert rows[NOBODY.id] == "no source has it; " + _stopped("source 2 (curiositystream)", 3)
    assert _named_in_warnings(caplog) == ["source 2 (curiositystream)"]


# ── a playlist and a channel added with no label ─────────────────────────────


def _playlist_and_channel(label: str | None = None) -> SeriesSpec:
    """Two YouTube sources as the series form writes them with Label left blank
    (web._parse_source writes no label then), or the first with `label`."""
    first = {"url": "https://www.youtube.com/playlist?list=PLx"}
    if label is not None:
        first["label"] = label
    channel = {"url": "https://www.youtube.com/@SomeChannel"}
    return SeriesSpec(tvdb_id=4243, sources=[SourceSpec(type="youtube", options=first),
                                             SourceSpec(type="youtube", options=channel)])


def _uploads(tag: str, count: int) -> dict:
    """yt-dlp's flat listing of `count` videos, none of them anything NOBODY is called."""
    return {"entries": [{"id": f"{tag}{i}", "title": f"{tag} upload {i}",
                         "url": f"https://www.youtube.com/watch?v={tag}{i}"} for i in range(count)]}


EPS = [episode(season=1, number=n, title=t, air=None, ident=100 + n)
       for n, t in enumerate(["Dog Days", "Cat Naps", "Bird Song", "Fish Tales"], 1)]


def _decorated(tag: str, decorate) -> dict:
    """yt-dlp's flat listing of a video for each of EPS, its title decorated."""
    return {"entries": [{"id": f"{tag}{ep.number}", "title": decorate(ep.title),
                         "url": f"https://www.youtube.com/watch?v={tag}{ep.number}"} for ep in EPS]}


def test_a_playlist_and_a_channel_with_no_label_read_the_default_40_deep(tmp_path, ydl, caplog):
    ydl.queue.extend([_uploads("p", 40), _uploads("c", 40)])

    plan, rows = _plan(tmp_path, _playlist_and_channel(), [NOBODY], caplog)

    assert rows[NOBODY.id] == ("no source has it; " + _stopped("source 1 (youtube)", 40) + "; "
                               + _stopped("source 2 (youtube)", 40))
    assert _named_in_warnings(caplog) == ["source 1 (youtube)", "source 2 (youtube)"]
    assert plan.full_listings == [("source 1 (youtube)", 40), ("source 2 (youtube)", 40)]


def test_a_title_strip_suggested_for_each_names_the_one_it_goes_on(tmp_path, ydl, caplog):
    """The playlist puts its club's name in front of each title and the channel its
    own after, so each has a title_strip of its own to suggest."""
    ydl.queue.extend([_decorated("p", lambda title: f"Furry Friends Club: {title}"),
                      _decorated("c", lambda title: f"{title} - Official Channel Upload")])

    plan, rows = _plan(tmp_path, _playlist_and_channel(), EPS, caplog)

    assert _suggested(caplog) == [
        "  source 1 (youtube): a title_strip of 'Furry Friends Club: ' would make 4 of the 4 unmatched "
        "episodes exact titles",
        "  source 2 (youtube): a title_strip of ' - Official Channel Upload' would make 4 of the 4 unmatched "
        "episodes exact titles"]
    assert [(name, literal) for name, literal, _has, _fixes in plan.title_strips] == [
        ("source 1 (youtube)", "Furry Friends Club: "), ("source 2 (youtube)", " - Official Channel Upload")]
    for ep in EPS:
        assert ("; a title_strip of 'Furry Friends Club: ' on source 1 (youtube) would make 4 of these exact "
                "titles") in rows[ep.id], rows[ep.id]
        assert ("; a title_strip of ' - Official Channel Upload' on source 2 (youtube) would make 4 of these "
                "exact titles") in rows[ep.id], rows[ep.id]


# ── which names read the same ────────────────────────────────────────────────


class _Lists(Source):
    """Lists the videos it is given, in order, and probes nothing."""

    name = "youtube"

    def __init__(self, videos):
        self.videos = videos

    def enumerate(self, limit):
        return [dataclasses.replace(video) for video in self.videos[:limit]]

    def resolve(self, cand):
        return None


def _all_full(tmp_path, monkeypatch, caplog, *sources: tuple[str, dict], limit: int = 3) -> str:
    """NOBODY's row when each of `sources`, a (type, options) pair, lists exactly
    `limit` videos, none of them NOBODY. What the log said is in caplog."""
    listings, specs = {}, []
    for n, (kind, options) in enumerate(sources):
        url = f"https://example.invalid/{n}"
        listings[url] = [candidate(source=kind, ident=f"v{n}-{i}", title=f"Upload {n}-{i}") for i in range(limit)]
        specs.append(SourceSpec(type=kind, options={"url": url, **options}))
    monkeypatch.setattr(runner_mod, "build", lambda kind, options, *rest: _Lists(listings[options["url"]]))
    _, rows = _plan(tmp_path, SeriesSpec(tvdb_id=1, sources=specs), [NOBODY], caplog, catalogue_limit=limit)
    return rows[NOBODY.id]


def _row_naming(*names: str, limit: int = 3) -> str:
    return "no source has it; " + "; ".join(_stopped(name, limit) for name in names)


def test_a_name_no_other_source_has_reads_as_it_is(tmp_path, monkeypatch, caplog):
    """A labelled source, and one of each type with no label: no two read the same,
    so none is numbered."""
    row = _all_full(tmp_path, monkeypatch, caplog, ("youtube", {"label": "playlist"}), ("youtube", {}),
                    ("iview", {}))

    assert row == _row_naming("playlist", "youtube", "iview")
    assert _named_in_warnings(caplog) == ["playlist", "youtube", "iview"]


def test_a_label_that_reads_as_another_source_s_name_is_numbered_with_it(tmp_path, monkeypatch, caplog):
    """A YouTube source labelled "youtube" reads as one with no label, and an iview
    source and a YouTube one can both be labelled "news". The numbers are places in
    the whole of `sources:`."""
    row = _all_full(tmp_path, monkeypatch, caplog, ("youtube", {"label": "youtube"}), ("iview", {}),
                    ("youtube", {}), ("iview", {"label": "news"}), ("youtube", {"label": "news"}))

    names = ["source 1 (youtube)", "iview", "source 3 (youtube)", "source 4 (news)", "source 5 (news)"]
    assert row == _row_naming(*names)
    assert _named_in_warnings(caplog) == names


def test_two_labels_that_read_the_same_on_a_row_are_numbered(tmp_path, monkeypatch, caplog):
    """What reads the same is what the row shows, not what config.yml holds: a label
    with a line break in it reads as one with a space there, two long labels that
    differ only past the cut read alike, and a label with nothing printable in it
    reads as the type it names the source by."""
    long = "abcdefghij" * 9
    row = _all_full(tmp_path, monkeypatch, caplog, ("youtube", {"label": "Main\nChannel"}),
                    ("youtube", {"label": "Main Channel"}), ("youtube", {"label": long + "one"}),
                    ("youtube", {"label": long + "two"}), ("youtube", {"label": " ‮\x1b "}), ("youtube", {}))

    cut = long[:ROW_CHARS] + "…"
    names = ["source 1 (Main Channel)", "source 2 (Main Channel)", f"source 3 ({cut})", f"source 4 ({cut})",
             "source 5 (youtube)", "source 6 (youtube)"]
    assert row == _row_naming(*names)
    assert _named_in_warnings(caplog) == names


# ── a label is one line ──────────────────────────────────────────────────────


def test_a_label_goes_on_the_row_and_in_the_log_as_one_line_of_printable_characters(tmp_path, monkeypatch, caplog):
    """A right-to-left override and an escape are dropped, and a line break is a
    space, as in a title on a row: the warning can't start a second log line, and
    the row can't split the one-shot report's."""
    row = _all_full(tmp_path, monkeypatch, caplog, ("youtube", {"label": HOSTILE}))

    [said] = _warnings(caplog)
    assert row == _row_naming(ONE_LINE)
    assert said.startswith(f"  {ONE_LINE}: stopped at its catalogue_limit of 3 and may have more further in. ")
    assert row.isprintable() and said.isprintable()


def test_and_in_a_title_strip_suggested_for_it(tmp_path, ydl, caplog):
    ydl.queue.append(_decorated("p", lambda title: f"Furry Friends Club: {title}"))
    spec = SeriesSpec(tvdb_id=4244, sources=[SourceSpec(type="youtube", options={
        "url": "https://www.youtube.com/playlist?list=PLx", "label": HOSTILE})])

    _, rows = _plan(tmp_path, spec, EPS, caplog)

    [said] = _suggested(caplog)
    assert said == (f"  {ONE_LINE}: a title_strip of 'Furry Friends Club: ' would make 4 of the 4 unmatched "
                    "episodes exact titles")
    assert said.isprintable()
    for ep in EPS:
        assert (f"; a title_strip of 'Furry Friends Club: ' on {ONE_LINE} would make 4 of these exact "
                "titles") in rows[ep.id], rows[ep.id]
        assert rows[ep.id].isprintable(), rows[ep.id]


def test_a_long_label_is_cut_as_a_long_title_is(tmp_path, monkeypatch, caplog):
    label = "abcdefghij" * 10

    row = _all_full(tmp_path, monkeypatch, caplog, ("youtube", {"label": label}))

    shown = label[:ROW_CHARS] + "…"
    assert row == _row_naming(shown)
    assert _named_in_warnings(caplog) == [shown]


def test_a_label_with_nothing_printable_in_it_is_no_label(tmp_path, monkeypatch, caplog):
    """Blanks and an escape, which config.yml can hold and the series form would
    trim to nothing: the source is named by its type, as one with no label is."""
    row = _all_full(tmp_path, monkeypatch, caplog, ("youtube", {"label": " \x1b‮ "}))

    assert row == _row_naming("youtube")
    assert _named_in_warnings(caplog) == ["youtube"]


def test_a_later_source_whose_type_is_not_text_does_not_stop_the_first(tmp_path, ydl, caplog):
    """Config.load wants a type: and leaves it to sources.build to say whether
    there is one, which happens only when the plan gets to that source. A bare 5
    is a number to YAML. The first source matches the one episode wanted, the plan
    is done before it gets to the second, and naming the first, which reads every
    source's name, doesn't stop it."""
    wanted = episode(season=1, number=1, title="Alpha One", air=None, ident=101)
    ydl.queue.append({"entries": [{"id": "a", "title": "Alpha One", "url": "https://www.youtube.com/watch?v=a"}]})
    spec = SeriesSpec(tvdb_id=4245, sources=[
        SourceSpec(type="youtube", options={"url": "https://www.youtube.com/playlist?list=PLx"}),
        SourceSpec(type=5, options={"url": "https://example.invalid/5"})])

    plan, rows = _plan(tmp_path, spec, [wanted], caplog)

    assert (plan.assignments[wanted.id][0].id, rows) == ("a", {})
