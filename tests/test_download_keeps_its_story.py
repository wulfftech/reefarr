"""A 10 download that is one story of two keeps that story, and its row says how.

download() hands a candidate with a `half` to halves.keep_half after yt-dlp
has finished, with the download's own extraction, and renames what comes back
(the story, or the whole half-hour where the cut couldn't be told) into
staging under the episode's release name. What happened goes on the row that
reports the download: the queue child's finished report, which is the
download queue page's row, and the run's row when it downloads inline. Every
other download is as it was: keep_half is never asked, and download() is
called without the note list, keyword and all, so a stand-in written for the
old call still fits.
"""

from __future__ import annotations

import types

from helpers import candidate, episode
from test_fetchone import Child, FakeDownload, payload
from test_queue_runner import TVDB, cand, rig
from test_tenplay_ad_breaks import COME_SALE_AWAY
from test_tenplay_halves_cut import FakeTools

from reefarr import downloader, halves

_CFG = types.SimpleNamespace(ytdl_format="b", ytdl_merge_format="mkv", ytdl_extra_opts={})
TEMP = ".tvg-tenplay-tpv220616upbok-2"


def _tools(monkeypatch, lengths, cut):
    """keep_half run against FakeTools, and what it was asked."""
    tools = FakeTools(lengths, cut=cut)
    asked = []
    real = halves.keep_half

    def keep_half(path, info, half, **kw):
        asked.append((path.name, half))
        return real(path, info, half, run=tools)
    monkeypatch.setattr(downloader.halves, "keep_half", keep_half)
    return asked


def _downloaded(tmp_path, ydl):
    ydl.queue.append({"hls_media_playlist_data": COME_SALE_AWAY})
    (tmp_path / f"{TEMP}.mp4").write_bytes(b"the whole half-hour")


def test_the_story_is_what_goes_into_staging(tmp_path, ydl, monkeypatch):
    asked = _tools(monkeypatch, {f"{TEMP}.mp4": 1350.0}, cut=(676.0, 674.0))
    _downloaded(tmp_path, ydl)
    notes: list[str] = []

    result = downloader.download(candidate(source="tenplay", ident="tpv220616upbok-2", half=2),
                                 tmp_path, "The Loud House - S01E35 - Come Sale Away", _CFG, notes=notes)

    assert asked == [(f"{TEMP}.mp4", 2)]
    assert result == tmp_path / "The Loud House - S01E35 - Come Sale Away.mp4"
    assert result.read_bytes() == b"story"
    assert sorted(p.name for p in tmp_path.iterdir()) == [result.name]
    assert notes == ["the second story, cut at its middle ad break, 11:16 of 22:30"]


def test_where_it_can_t_be_cut_the_whole_half_hour_goes_in_and_says_why(tmp_path, ydl, monkeypatch):
    _tools(monkeypatch, {f"{TEMP}.mp4": 1400.0}, cut=(676.0, 724.0))
    _downloaded(tmp_path, ydl)
    notes: list[str] = []

    result = downloader.download(candidate(source="tenplay", ident="tpv220616upbok-2", half=2),
                                 tmp_path, "The Loud House - S01E35 - Come Sale Away", _CFG, notes=notes)

    assert result.read_bytes() == b"the whole half-hour"
    assert notes == ["kept the whole half-hour: the download is 23:20 long and its playlist 22:30, "
                     "so the playlist's times aren't the file's"]


def test_a_video_with_no_half_is_never_cut(tmp_path, ydl, monkeypatch):
    asked = _tools(monkeypatch, {}, cut=None)
    _downloaded(tmp_path, ydl)

    result = downloader.download(candidate(source="tenplay", ident="tpv220616upbok-2"), tmp_path, "S", _CFG)

    assert asked == [] and result.read_bytes() == b"the whole half-hour"


def test_a_story_left_by_an_earlier_cut_is_never_taken_for_the_download(tmp_path):
    # yt-dlp says nothing about where it wrote: the fallback looks, and the
    # largest file that isn't a fragment or a cut is the download
    (tmp_path / f"{TEMP}.mp4").write_bytes(b"x" * 10)
    (tmp_path / f"{TEMP}.cut1.mkv").write_bytes(b"x" * 100)
    (tmp_path / f"{TEMP}.cut2.mkv").write_bytes(b"x" * 100)
    assert downloader._produced_path({}, tmp_path, TEMP, "mkv") == tmp_path / f"{TEMP}.mp4"


# ── the rows ─────────────────────────────────────────────────────────────


class _Halving(FakeDownload):
    """A download that keeps a story and says so, as the real one does."""

    def __call__(self, cand, staging_dir, stem, cfg, progress_hook=None, keep_stems=(), notes=None):
        self.notes = notes
        if notes is not None:
            notes.append("the second story, cut at its middle ad break, 11:16 of 22:30")
        return super().__call__(cand, staging_dir, stem, cfg, progress_hook, keep_stems)


def test_the_queue_s_row_says_which_story_it_kept(tmp_path):
    child = Child(tmp_path, download=_Halving())
    child.run(payload(half=2))
    assert child.report()["outcome"]["detail"] == (
        "imported; the second story, cut at its middle ad break, 11:16 of 22:30")


def test_a_whole_download_is_called_as_it_always_was(tmp_path):
    # FakeDownload takes no notes: asked for any, it would raise
    child = Child(tmp_path, download=FakeDownload())
    child.run(payload())
    assert child.report()["outcome"]["detail"] == "imported"


def test_an_inline_download_s_row_says_which_story_it_kept(tmp_path, monkeypatch):
    runner, world = rig(tmp_path, monkeypatch, eps={TVDB: [episode(2, 5, "Mr Uppity")]},
                        listings={TVDB: [cand("v5", "Mr Uppity", half=2)]})

    def download(c, staging_dir, stem, config, progress_hook=None, notes=None, **kw):
        world.downloads.append(c)
        notes.append("kept the whole half-hour: its stream has no ad break in it")
        made = staging_dir / f"{stem}.mkv"
        made.write_bytes(b"video")
        return made
    monkeypatch.setattr("reefarr.runner.download", download)

    [result] = runner.run()
    assert result.status == "grabbed"
    assert result.detail.endswith(" -> sonarr; kept the whole half-hour: its stream has no ad break in it")


def test_an_inline_download_with_no_half_is_called_without_notes(tmp_path, monkeypatch):
    runner, world = rig(tmp_path, monkeypatch, eps={TVDB: [episode(2, 5, "Mr Uppity")]},
                        listings={TVDB: [cand("v5", "Mr Uppity")]})
    [result] = runner.run()
    assert result.status == "grabbed" and "notes" not in world.downloads[0].kw
    assert result.detail.endswith(" -> sonarr")
