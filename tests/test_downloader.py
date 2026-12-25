"""downloader.py: picking the right file out of what yt-dlp left behind, and
sweeping up what a dead run leaves for the next one.
"""

from __future__ import annotations

import os
import time
import types

from helpers import candidate

from reefarr.downloader import _cleanup_stale, _produced_path, download, temp_stem


# ── Defect 4: _produced_path must never pick a format-fragment intermediate ──


def test_produced_path_prefers_merge_extension_over_leftover_fragments(tmp_path):
    stem = ".tvg-youtube-abc123"
    # the video-only fragment is deliberately the BIGGEST file here — under the
    # old suffix-only filter it sorted before .mkv and would have been chosen
    (tmp_path / f"{stem}.f137.mp4").write_bytes(b"v" * 10_000)
    (tmp_path / f"{stem}.f251.webm").write_bytes(b"a" * 500)
    (tmp_path / f"{stem}.part").write_bytes(b"x")
    (tmp_path / f"{stem}.mkv").write_bytes(b"m" * 2_000)

    result = _produced_path({}, tmp_path, stem, merge_ext="mkv")

    assert result == tmp_path / f"{stem}.mkv"


def test_produced_path_never_returns_a_format_fragment_even_without_merge_ext(tmp_path):
    stem = ".tvg-youtube-abc123"
    (tmp_path / f"{stem}.f137.mp4").write_bytes(b"v" * 10_000)  # biggest, but a fragment
    (tmp_path / f"{stem}.mkv").write_bytes(b"m" * 2_000)

    result = _produced_path({}, tmp_path, stem, merge_ext=None)

    assert result == tmp_path / f"{stem}.mkv"


def test_produced_path_falls_back_to_largest_survivor_when_merge_ext_absent(tmp_path):
    stem = ".tvg-x-1"
    # neither of these matches the (wrong) configured merge extension, so the
    # fallback has to pick between them on size alone
    (tmp_path / f"{stem}.jpg").write_bytes(b"j" * 100)
    (tmp_path / f"{stem}.mp4").write_bytes(b"m" * 2_000)

    result = _produced_path({}, tmp_path, stem, merge_ext="mkv")

    assert result == tmp_path / f"{stem}.mp4"


def test_produced_path_prefers_requested_downloads_when_the_file_exists(tmp_path):
    stem = ".tvg-x-1"
    real = tmp_path / f"{stem}.mkv"
    real.write_bytes(b"m")
    (tmp_path / f"{stem}.f137.mp4").write_bytes(b"v" * 10_000)  # would win on size alone

    info = {"requested_downloads": [{"filepath": str(real)}]}
    result = _produced_path(info, tmp_path, stem, merge_ext="mkv")

    assert result == real


def test_produced_path_returns_none_when_nothing_survives(tmp_path):
    stem = ".tvg-nothing-here"
    assert _produced_path({}, tmp_path, stem) is None


# ── Defect 3: stale .tvg-* cleanup ────────────────────────────────────────────


def _age(path, seconds_old):
    stamp = time.time() - seconds_old
    os.utime(path, (stamp, stamp))


def test_cleanup_removes_old_leaves_fresh_and_leaves_foreign_file_alone(tmp_path):
    old = tmp_path / ".tvg-dead-run.mp4"
    old.write_bytes(b"x")
    _age(old, 7 * 3600)  # older than the 6h threshold — abandoned

    fresh = tmp_path / ".tvg-brand-new.mp4"
    fresh.write_bytes(b"x")  # untouched mtime — "now"

    stranger = tmp_path / "sonarr-import-in-progress.mkv"
    stranger.write_bytes(b"x")
    _age(stranger, 7 * 3600)  # old too, but not ours to touch regardless of age

    _cleanup_stale(tmp_path, keep_stem=".tvg-current-download")

    assert not old.exists()
    assert fresh.exists()
    assert stranger.exists()


def test_cleanup_never_touches_the_current_run_even_if_it_looks_old(tmp_path):
    current = tmp_path / ".tvg-current-download.part"
    current.write_bytes(b"x")
    _age(current, 7 * 3600)  # a slow download looks "old" too — must not matter

    _cleanup_stale(tmp_path, keep_stem=".tvg-current-download")

    assert current.exists()


# ── download(): the two fixes working together through the real function ────


def test_download_renames_the_muxed_file_and_leaves_the_fragment_behind(tmp_path, ydl):
    cfg = types.SimpleNamespace(ytdl_format="bv*+ba/b", ytdl_merge_format="mkv", ytdl_extra_opts={})
    cand = candidate(source="youtube", ident="abc123")
    stem = ".tvg-youtube-abc123"

    # yt-dlp is faked (extract_info does nothing on disk), so we plant what a
    # real run would have left behind: a video-only fragment from a mux that
    # died, and the actual finished file.
    (tmp_path / f"{stem}.f137.mp4").write_bytes(b"v" * 10_000)
    (tmp_path / f"{stem}.mkv").write_bytes(b"m" * 100)

    ydl.queue.append({})  # no requested_downloads -> forces the glob fallback

    result = download(cand, tmp_path, "My Show - S01E01 - x", cfg)

    assert result == tmp_path / "My Show - S01E01 - x.mkv"
    assert result.exists()
    assert (tmp_path / f"{stem}.f137.mp4").exists()  # fragment never chosen, never touched
    assert ydl.calls == [(cand.url, True)]


# ── the temp stem, named from outside download() ────────────────────────────


_CFG = types.SimpleNamespace(ytdl_format="bv*+ba/b", ytdl_merge_format="mkv", ytdl_extra_opts={})


def test_temp_stem_is_the_name_it_always_was_and_holds_to_its_alphabet():
    """The plain case pins the format every leftover already on disk carries —
    a changed shape would orphan them from their own retries. The hostile one
    is the reason _stem_safe exists: "/" and ".." walk out of staging, "%" is a
    template directive and "$" expands the API key into a filename."""
    assert temp_stem("youtube", "abc123") == ".tvg-youtube-abc123"
    assert temp_stem("you/tube", "$SONARR_API_KEY/../%(title)s") == ".tvg-youtube-SONARR_API_KEYtitles"


def test_temp_stem_is_the_stem_download_actually_writes_to(tmp_path, ydl):
    """Anything protecting another download's temps names them with
    temp_stem(). If download() built its own name instead, the two could drift
    by a character, and the protection would silently protect nothing. Read
    back from the options yt-dlp was really given, with an id that needed
    cleaning, so a drift in either half shows."""
    cand = candidate(source="youtube", ident="a/b$c")
    ydl.queue.append({})
    download(cand, tmp_path, "My Show - S01E01 - x", _CFG)
    outtmpl = ydl.opts_seen[-1]["outtmpl"]["default"]
    assert outtmpl == str(tmp_path / f"{temp_stem(cand.source, cand.id)}.%(ext)s")


def test_download_spares_its_own_old_temps_by_the_same_stem(tmp_path, ydl):
    """The cleanup's own keep_stem has to be the stem the download writes to,
    or a resumed download's week-old .part is swept as it starts."""
    cand = candidate(source="youtube", ident="abc123")
    mine = tmp_path / f"{temp_stem(cand.source, cand.id)}.mkv.part"
    mine.write_bytes(b"x")
    _age(mine, 7 * 3600)
    ydl.queue.append({})
    download(cand, tmp_path, "My Show - S01E01 - x", _CFG)
    assert mine.exists()


# ── keep_stems: a sibling's temps, protected by name rather than by age ─────


def test_keep_stems_protect_a_siblings_idle_stream_and_nothing_else(tmp_path, ydl):
    """One stream of a bv*+ba pair can sit untouched for hours while the other
    trickles, so a sibling download's .f137 looks as dead as a real leftover
    by age alone. Named in keep_stems it stays; a leftover nobody named still
    goes, so the protection didn't just switch the cleanup off. Through
    download() itself, so the parameter has to be passed on to be honoured."""
    sibling = tmp_path / ".tvg-yt-sib.f137.mp4"
    sibling.write_bytes(b"v")
    _age(sibling, 7 * 3600)
    dead = tmp_path / ".tvg-yt-gone.f137.mp4"
    dead.write_bytes(b"v")
    _age(dead, 7 * 3600)

    ydl.queue.append({})
    download(candidate(source="youtube", ident="abc123"), tmp_path, "My Show - S01E01 - x", _CFG,
             keep_stems=(".tvg-yt-sib",))

    assert sibling.exists()
    assert not dead.exists()


def test_without_keep_stems_an_old_sibling_goes_as_it_always_did(tmp_path, ydl):
    """The default is today's cleanup, unchanged: nothing is protected that
    wasn't before."""
    sibling = tmp_path / ".tvg-yt-sib.f137.mp4"
    sibling.write_bytes(b"v")
    _age(sibling, 7 * 3600)
    ydl.queue.append({})
    download(candidate(source="youtube", ident="abc123"), tmp_path, "My Show - S01E01 - x", _CFG)
    assert not sibling.exists()


def test_also_keep_matches_a_stem_exactly_not_as_a_prefix(tmp_path):
    """keep_stem is a prefix match and errs towards keeping. also_keep names
    other downloads, and a prefix there would let ".tvg-yt-abc" shelter
    ".tvg-yt-abcd"'s dead files for ever. The bare stem and the stem-then-dot
    are both its own; anything longer is somebody else's."""
    files = {name: tmp_path / name for name in (
        ".tvg-yt-abc", ".tvg-yt-abc.part", ".tvg-yt-abc.f251.webm", ".tvg-yt-abcd.part",
    )}
    for path in files.values():
        path.write_bytes(b"x")
        _age(path, 7 * 3600)

    _cleanup_stale(tmp_path, keep_stem=".tvg-current-download", also_keep=[".tvg-yt-abc"])

    assert files[".tvg-yt-abc"].exists()
    assert files[".tvg-yt-abc.part"].exists()
    assert files[".tvg-yt-abc.f251.webm"].exists()
    assert not files[".tvg-yt-abcd.part"].exists()


def test_a_blank_or_foreign_also_keep_name_protects_nothing(tmp_path):
    """These names will come from a file somebody can edit. A blank one is the
    stem of everything here plus a ".", so taken at its word it would turn the
    cleanup off for good; a None would raise out of the download. Neither is
    a temp stem, so neither is used."""
    dead = tmp_path / ".tvg-yt-gone.part"
    dead.write_bytes(b"x")
    _age(dead, 7 * 3600)

    _cleanup_stale(tmp_path, keep_stem=".tvg-current-download", also_keep=["", None, "."])

    assert not dead.exists()
