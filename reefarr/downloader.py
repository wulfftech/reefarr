"""Actually pulling the file down."""

from __future__ import annotations

import logging
import re
import time
from pathlib import Path

from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError

from . import halves, ytdlopts
from .sources import Candidate
from .sources.base import declares_drm

log = logging.getLogger(__name__)

# nothing outside the download queue legitimately takes longer than this. past
# it, a leftover .tvg-* file is dead, not slow — safe to sweep before the next
# attempt. The queue's downloads run side by side and for their whole cap (24h
# by default), and one stream of a bv*+ba pair can sit untouched for hours while
# the other trickles, so a sibling's cleanup would take it for dead. Those are
# protected by name, not by age: download()'s keep_stems, which the queue's
# child and a Runner with a queue attached both pass. Attached includes a queue
# switched off that still drains what it holds, and a read-only view of the
# file, so "off" isn't enough: only with no queue at all (switched off and
# emptied, or no queue file beside a one-shot run) does nothing pass it, and
# then this threshold is the whole rule, as it always was.
_STALE_AGE_SECONDS = 6 * 3600

# yt-dlp's per-format intermediate marker: bv*+ba downloads video and audio to
# separate files (".tvg-...-f137.mp4", ".tvg-...-f251.webm") before muxing them,
# and only deletes those once the mux succeeds
_FORMAT_FRAGMENT_RE = re.compile(r"\.f\d+$")
# and halves.keep_half's two stories of a half-hour, "<temp stem>.cut1.mp4",
# which are never the download yt-dlp made
_CUT_RE = re.compile(re.escape(halves.CUT_SUFFIX) + r"\d$")


class _Logger:
    """yt-dlp shouts into stdout by default. Route it somewhere civilised.

    `opts` is the option dict the download runs under, set once it is merged.
    It can hold a login (a CuriosityStream or 10 source's, or a pasted 10
    episode's), and yt-dlp's lines are whatever yt-dlp was given, so each one
    is put through ytdlopts.redact before it reaches the log. yt-dlp has no
    reason to repeat a password; "never logged" shouldn't rest on that.
    """

    def __init__(self):
        self.opts: dict | None = None

    def _said(self, msg) -> str:
        return ytdlopts.redact(str(msg), self.opts)

    def debug(self, msg):
        if not str(msg).startswith("[debug]"):
            log.debug("%s", self._said(msg))

    def info(self, msg):
        log.debug("%s", self._said(msg))

    def warning(self, msg):
        log.debug("yt-dlp: %s", self._said(msg))

    def error(self, msg):
        log.error("yt-dlp: %s", self._said(msg))


# Everything outside this goes, rather than being picked out one character at a
# time. The temp name is internal, never shown and gone on rename, so it owes
# nothing to readability and can be held to an alphabet.
#
# naming.sanitise is the wrong tool here and has to be: it names the files
# Sonarr imports, so it leaves "$" and "%" alone — "100% Wolf" and "Ca$h" are
# real titles. This name goes somewhere those two characters are not inert. The
# comment on download() says the boring temp name exists so nothing arbitrary
# reaches the outtmpl, which was only ever true of the title: cand.id has been
# in that template all along, and it became reachable from a form when the
# manual-grab page started carrying one. yt-dlp runs expand_path() over the
# template and then os.makedirs() on its dirname, so "/" and ".." walk out of
# the staging directory creating directories on the way, "%" is a template
# directive, and "$" expands an environment variable into the filename — with
# SONARR_API_KEY in this container's environment, that writes the key into a
# name on a volume the web container can read.
_STEM_UNSAFE = re.compile(r"[^A-Za-z0-9_-]")


def _stem_safe(text: str) -> str:
    """One half of the temp stem, reduced to an alphabet. "" for nothing left,
    which still composes into a usable name because the other half and the
    ".tvg-" prefix are there."""
    return _STEM_UNSAFE.sub("", str(text or ""))[:96]


def temp_stem(source: str, video_id: str) -> str:
    """The name, less its extension, that download() has yt-dlp write to.

    A function rather than a line inside download() because something other
    than download() has to be able to name these files: protecting another
    download's temps from _cleanup_stale (keep_stems) means knowing what they
    are called without downloading anything. Two copies of this f-string would
    drift, and a protected name that is one character off protects nothing —
    the sibling's files are deleted exactly as if nobody had asked.
    """
    # .tvg- is from the project's first name. It stays: a partial download already in
    # staging carries it, and the sweep and the resume both find files by it
    return f".tvg-{_stem_safe(source)}-{_stem_safe(video_id)}"


def download(cand: Candidate, staging_dir: Path, stem: str, cfg, progress_hook=None,
             keep_stems=(), notes: list[str] | None = None) -> Path | None:
    """Fetch to a temp name, then rename. Returns the final path.

    Downloading straight to the release name would mean feeding an arbitrary episode
    title through yt-dlp's outtmpl, and a title with a '%' in it turns into a
    template directive. So: boring temp name, rename afterwards.

    progress_hook, if given, is handed to yt-dlp as a progress hook — that's the
    only place the byte counts behind the web UI's "downloading now" can come from.

    keep_stems are other downloads' temp stems (see temp_stem) that the stale
    cleanup below must leave alone however old their files look. The download
    queue's child passes every other active entry's, and a Runner with a queue
    attached passes the queue's on the downloads it still does inline. Nobody
    else passes any, and the empty default is the cleanup exactly as it was.

    A candidate with a `half` (one story of a two-story half-hour on 10, see
    halves.py) keeps only that story: the whole half-hour is downloaded, cut
    at its middle ad break, and the story is what is renamed into place. Where
    the cut can't be told or doesn't come out right, the whole half-hour is,
    as it always was. Either way what happened is appended to `notes`, for
    the row that reports this download; only a caller with a half to keep
    passes it, so every other call is today's, keyword and all.
    """
    staging_dir.mkdir(parents=True, exist_ok=True)
    tmp_stem = temp_stem(cand.source, cand.id)
    _cleanup_stale(staging_dir, tmp_stem, keep_stems)

    logger = _Logger()
    opts = {
        "format": cfg.ytdl_format,
        "merge_output_format": cfg.ytdl_merge_format,
        "outtmpl": {"default": str(staging_dir / f"{tmp_stem}.%(ext)s")},
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "updatetime": False,
        "retries": 5,
        "fragment_retries": 10,
        "concurrent_fragment_downloads": 4,
        "logger": logger,
    }
    if progress_hook is not None:
        opts["progress_hooks"] = [progress_hook]
    # the config's own options stay last, so one that sets its own hooks still
    # wins — and the source's beat the global ones, which is the entire point of
    # having them: `player_client: android` on the one channel that needs it must
    # not become `player_client: android` for every series in the library.
    opts = ytdlopts.merge(opts, cfg.ytdl_extra_opts, cand.ytdl_opts)
    # what the log lines below are redacted against: the merged options, so a
    # login from any layer is withheld, wherever it came from
    logger.opts = opts
    # Set after the merge, so no option in config.yml replaces it. The probe checked
    # for DRM (matcher.confirm refuses a video that has it), but the download
    # extracts the video again, and a stream that turned DRM'd between the two
    # would have gone to yt-dlp's downloader, and to ffmpeg for SAMPLE-AES. This
    # refuses it at the download, the same check the probe makes; it never
    # works around one.
    refused: list[str] = []
    opts["match_filter"] = _refusing_drm(refused)

    try:
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(cand.url, download=True)
    except DownloadError as exc:
        log.error("download failed for %s: %s", cand, ytdlopts.redact(str(exc), opts))
        return None
    if refused:
        log.error("download refused for %s: %s", cand, refused[0])
        return None

    produced = _produced_path(info, staging_dir, tmp_stem, cfg.ytdl_merge_format)
    if produced is None:
        log.error("yt-dlp reported success but produced no file for %s", cand)
        return None
    if cand.half is not None:
        # from this download's own extraction, so the breaks are the ones in
        # the stream that was just downloaded
        produced, said = halves.keep_half(produced, info, cand.half)
        log.info("%s: %s", cand, said)
        if notes is not None:
            notes.append(said)

    final = staging_dir / f"{stem}{produced.suffix}"
    if final.exists():
        final.unlink()
    produced.rename(final)
    return final


def _refusing_drm(refused: list[str]):
    """A yt-dlp match_filter that refuses a video declaring DRM, as it is extracted
    for the download: the video's has_drm, and the key lines 10 keeps in its media
    playlists (sources.base.declares_drm), as the probe decides it. What it
    refused is put in `refused`, so download() can say so rather than "produced no
    file"."""

    def check(info, *, incomplete=False):
        # the probe's own rule (sources.base.probe_or_reason, apply_probe): the video's
        # has_drm, or a key line in a format's playlist. A format yt-dlp marks DRM'd
        # on its own is one yt-dlp leaves out of the choice, as it did at the probe.
        marked = isinstance(info, dict) and (info.get("has_drm") is True or declares_drm(info))
        if marked:
            refused.append("the stream is DRM-protected, and it is refused")
            return "DRM-protected: refused"
        return None

    return check


def _produced_path(info: dict, staging_dir: Path, temp_stem: str, merge_ext: str | None = None) -> Path | None:
    """Ask yt-dlp where it put the thing; fall back to looking for it ourselves.

    The glob fallback used to trust suffix alone (".part"/".ytdl" excluded, anything
    else in). A per-format intermediate like ".tvg-...-f137.mp4" has a normal-looking
    suffix and sorts before ".mkv" alphabetically, so a mux that dies mid-way would
    get its video-only fragment renamed into place as the "finished" episode — Sonarr
    would import a silent file and be none the wiser. So: drop anything still carrying
    the .fNNN marker first, then prefer the configured merge extension if it's present,
    and otherwise fall back to the largest survivor — a merged file is always bigger
    than any single fragment that went into it.
    """
    for dl in (info or {}).get("requested_downloads") or []:
        path = dl.get("filepath")
        if path and Path(path).exists():
            return Path(path)

    candidates = []
    for m in staging_dir.glob(f"{temp_stem}.*"):
        # .part/.ytdl mean the download died halfway and nobody told us
        if m.suffix in (".part", ".ytdl"):
            continue
        if _FORMAT_FRAGMENT_RE.search(m.stem) or _CUT_RE.search(m.stem):
            continue
        candidates.append(m)
    if not candidates:
        return None

    if merge_ext:
        exact = [m for m in candidates if m.suffix == f".{merge_ext.lstrip('.')}"]
        if exact:
            return exact[0]

    return max(candidates, key=lambda m: m.stat().st_size)


def _cleanup_stale(staging_dir: Path, keep_stem: str, also_keep=()) -> None:
    """Sweep our own dead temp files before adding another one to the pile.

    Scoped tightly to the ".tvg-" prefix — this directory is shared with Sonarr's
    import path, and deleting a stranger's file would be worse than leaving junk.
    Age, not a lock, is what marks something abandoned: a file this run is actively
    writing is always younger than the threshold, and excluding keep_stem covers the
    edge case of a file for this exact download already existing when we start.

    keep_stem is matched as a bare prefix, which also spares ".tvg-x-abcd.*" when
    the stem is ".tvg-x-abc". That errs towards keeping, and tightening it would
    change what every download already does, so it stays. also_keep is matched
    exactly — the stem itself or the stem then a "." — because it names other
    downloads, and a prefix there would let one sibling's name shelter an
    unrelated dead file for ever. Empty unless the caller has siblings to
    protect (see download's keep_stems): only the download queue does.

    Anything in also_keep that isn't a string starting ".tvg-" is dropped
    before it is used: those names will come from a file somebody can edit, and
    a blank one would otherwise match every temp here as its stem plus a ".",
    quietly turning the cleanup off for good.
    """
    also_keep = tuple(s for s in also_keep if isinstance(s, str) and s.startswith(".tvg-"))
    cutoff = time.time() - _STALE_AGE_SECONDS
    for path in staging_dir.glob(".tvg-*"):
        if path.name.startswith(keep_stem):
            continue
        if any(path.name == s or path.name.startswith(s + ".") for s in also_keep):
            continue
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
                log.info("cleaned up stale temp file %s", path.name)
        except OSError as exc:
            log.debug("couldn't clean up %s: %s", path.name, exc)
