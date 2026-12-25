"""The cutoff-unmet cache: the fetch loop writes it, the web UI reads it.

Why it exists is a measurement. Sonarr has no per-series endpoint for "how
many episodes are below their quality cutoff", only the library-wide
`wanted/cutoff` list, and on an instance of a few hundred series that one query
took 29 of the 31 seconds a /manage load cost — for one column on eighteen
rows. So the loop asks once a cycle and the page reads a file.

Which makes the reads the interesting half: this file is in the shared /config
volume, it is hand-editable, and a page that 500s over an optional column
would be a worse outcome than a page without it.
"""

from __future__ import annotations

import json

from reefarr import cutoffcache


class _Sonarr:
    """Answers cutoff_unmet_counts, or raises. Nothing else is asked of it."""

    def __init__(self, counts=None, raises=None):
        self.counts, self.raises, self.asked = counts or {}, raises, 0

    def cutoff_unmet_counts(self):
        self.asked += 1
        if self.raises is not None:
            raise self.raises
        return self.counts


# ── what the loop writes ────────────────────────────────────────────────────


def test_what_is_written_reads_back_keyed_by_sonarrs_series_id(tmp_path):
    """JSON has no integer keys, and the caller looks these up by the numeric
    id off a series record — so the conversion has to happen on the way back
    out or every lookup misses."""
    path = tmp_path / "cutoff.json"
    cutoffcache.write(path, {7: 4, 9: 0})

    cache = cutoffcache.read(path)

    assert cache["counts"] == {7: 4, 9: 0}
    assert cache["at"].endswith("+00:00")


def test_the_write_is_atomic_and_leaves_no_temporary_behind(tmp_path):
    """Same pattern as every other cache here: a loop killed mid-write leaves
    the last good answer rather than half a file nothing can read."""
    path = tmp_path / "cutoff.json"
    cutoffcache.write(path, {7: 1})

    assert not (tmp_path / "cutoff.json.tmp").exists()
    assert json.loads(path.read_text(encoding="utf-8"))["counts"] == {"7": 1}


def test_a_refresh_stores_what_sonarr_said(tmp_path):
    path = tmp_path / "cutoff.json"
    sonarr = _Sonarr({3: 12})

    assert cutoffcache.refresh(path, sonarr) is True
    assert cutoffcache.read(path)["counts"] == {3: 12}


def test_a_refresh_sonarr_refuses_keeps_the_last_good_answer(tmp_path):
    """A cycle that just finished downloading must not fail over a column, and
    week-old counts are a better answer than none — the page shows their age."""
    path = tmp_path / "cutoff.json"
    cutoffcache.write(path, {3: 12})

    assert cutoffcache.refresh(path, _Sonarr(raises=ConnectionError("refused"))) is False
    assert cutoffcache.read(path)["counts"] == {3: 12}


def test_an_unwritable_cache_is_not_an_exception(tmp_path):
    """The loop calls this last, after the work, and a read-only /config is not
    a reason to lose the cycle's report."""
    path = tmp_path / "nope"
    path.mkdir()  # a directory where the file goes: every open() of it fails

    cutoffcache.write(path, {3: 1})  # no raise


# ── what the page can be handed ─────────────────────────────────────────────


def test_no_cache_at_all_reads_as_no_cache(tmp_path):
    """Which the page draws as an em dash per row: not asked yet, rather than
    zero, which is a real answer about a series."""
    assert cutoffcache.read(tmp_path / "never-written.json") == {}


def test_a_cache_that_is_not_a_mapping_reads_as_no_cache(tmp_path):
    path = tmp_path / "cutoff.json"
    path.write_text("[1, 2, 3]", encoding="utf-8")

    assert cutoffcache.read(path) == {}


def test_a_truncated_cache_reads_as_no_cache(tmp_path):
    path = tmp_path / "cutoff.json"
    path.write_text('{"counts": {"7": 4', encoding="utf-8")

    assert cutoffcache.read(path) == {}


def test_counts_that_are_not_a_mapping_read_as_a_cache_with_nothing_in_it(tmp_path):
    """`at` is still true — the loop did ask — so the column renders, and every
    row in it renders the zero that an absent id means."""
    path = tmp_path / "cutoff.json"
    path.write_text('{"at": "2026-09-26T04:00:00+00:00", "counts": "lots"}', encoding="utf-8")

    cache = cutoffcache.read(path)

    assert cache["counts"] == {}
    assert cache["at"] == "2026-09-26T04:00:00+00:00"


def test_one_unreadable_entry_is_one_missing_count(tmp_path):
    """A hand edit that leaves a word where a count goes takes that series'
    number off the column, not the whole column."""
    path = tmp_path / "cutoff.json"
    path.write_text(json.dumps({"at": "2026-09-26T04:00:00+00:00",
                                "counts": {"7": 4, "nine": 2, "11": "lots", "12": 6}}),
                    encoding="utf-8")

    assert cutoffcache.read(path)["counts"] == {7: 4, 12: 6}


def test_a_timestamp_of_the_wrong_kind_reads_as_never(tmp_path):
    """The page puts `at` in a <time datetime=...> and asks the `ago` filter
    for it. A number there is not a time, and the honest reading of a cache
    that can't say when it was made is that nobody knows."""
    path = tmp_path / "cutoff.json"
    path.write_text('{"at": 1758800000, "counts": {"7": 4}}', encoding="utf-8")

    assert cutoffcache.read(path)["at"] is None


def test_a_count_that_is_not_a_number_does_not_stop_the_loop(tmp_path):
    """This is called from the fetch loop's cycle, outside the block that
    catches a failed run — so anything raised here stops a daemon that was
    working, over a column on one page."""
    path = tmp_path / "cutoff.json"

    assert cutoffcache.refresh(path, _Sonarr({3: "lots"})) is False  # and no raise

    assert cutoffcache.read(path) == {}


def test_a_refresh_over_an_unwritable_path_is_not_an_exception(tmp_path):
    path = tmp_path / "nope"
    path.mkdir()

    assert cutoffcache.refresh(path, _Sonarr({3: 1})) is False  # and no raise
