# Filenames and importing

Sonarr only imports names it can parse. Get the name right and it does everything else.

```
Planet America - S2026E23 - Socialist States of America [WEBDL-720p][AAC 2.0][h264]-iview
```

| Part of the name | What it does |
|---|---|
| `S2026E23` | A four-digit season. Sonarr parses it |
| `[WEBDL-720p]` | Derived from the actual pixel height of the actual file |
| `-iview` | Lands in Sonarr as the release group, so at a glance you can see which episodes came from here and which came from a tracker |
| No `?` | It's gone off the end of the title, because CIFS shares accept illegal characters right up until the day they don't |

Before spending a single byte of bandwidth, Reefarr hands the proposed name to Sonarr's own
`/parse` endpoint and asks what it makes of it. If Sonarr reads it as a different episode,
nothing downloads and you get told why. Turns out you can just **ask**. If Sonarr doesn't
answer the question at all, the download goes ahead without the check (the debug log says so):
it is there to catch a name Sonarr would read wrong, and no answer isn't one.

The episode title is the part most likely to break that, because it's free text and Sonarr reads
numbering out of it. TVDB titles unnamed episodes `Episode 11`, and Sonarr reads a trailing
"Episode 11" as *absolute episode 11*, throws away the `S2019E11` in front of it, and matches
nothing - 28 Planet America episodes sat in `parse-mismatch` on exactly that. So placeholder
titles are left out of the name, and if the parse check fails anyway, it's asked a second time
with the title dropped entirely before giving up. Sonarr matches on `SxxExx` and renames to your
scheme on import, so a name without the title imports identically.

## Checking Sonarr actually took it

A good name is necessary but it isn't proof. Once, a 685 MB Tom Scott episode sat in
staging for five days: Sonarr had parsed the name correctly, the `DownloadedEpisodesScan` just
never took, and sending the identical scan again imported it straight away. Nothing noticed,
because the scan was fire-and-forget and the grab was logged as a success the moment it was sent.

So sending the scan is no longer the end of it. Reefarr follows Sonarr's command until it
finishes, then checks that the file has **left staging**. The import mode is Move, so a file that has
gone is the proof; a scan that imported nothing still "completes". If the file is still
there, it scans once more. If Sonarr still won't take it, the episode is `unimported`: a problem,
with Sonarr's own rejection reason in the detail (from its manual-import preview, e.g. "Not an
upgrade for existing episode file(s)"), and the file stays exactly where it is for a person to
look at.

A slow import isn't treated as stuck. Sonarr runs disk-heavy commands one at a time, so a scan can
wait behind one of its own torrent imports, and a multi-GB file then has to copy to the NAS. If
the command is still running after ten minutes, the episode is still reported as `grabbed`, with
"not confirmed yet" in the detail, and the next sweep looks again. No second scan is sent while
the first is running. It wouldn't do any harm, because Sonarr folds an identical scan into the one
it already has, but it gains nothing either. The web UI's progress line says "waiting for Sonarr
to import …" for the whole wait, so a long wait doesn't read as a stopped loop. With the download
queue on, the download's own process does the waiting, and the Downloads list says "Sonarr is
importing it" instead; nothing else waits behind it.

Three more things close the loop (see `reefarr/staging.py`):

- **Every full cycle starts with a staging sweep**, so the first cycle after a restart includes
  one. A dry run skips it, because a sweep sends real scans. Any finished file of ours older than
  five minutes gets one more scan. Only files named by this project are touched, and nothing is
  ever deleted. With the download queue on (see below), a file one of its downloads is still
  handing to Sonarr is left out by name, however old it is: that download asks Sonarr for it
  itself, and a second scan of it would be a second notification about it too. Once that
  download has finished, a file still sitting there is an ordinary leftover again.
- **Whatever the sweep still can't hand over is shown on the tracked-series page**, as a note
  listing each file and Sonarr's reason. A leftover can belong to no series any more (its episode
  got a file some other way, or its name no longer matches), so without that note it would only
  ever be in the log.
- **A file that's already staged is imported, not downloaded again, but only if it's provably the
  same video.** A release name says nothing about *which* upload it came from, so two videos from
  one channel at the same quality share a name. `config/.staging-ledger.json` records which
  candidate each staged file came from. A leftover is reused only for that candidate, costing no
  budget; for any other match it's downloaded over, the way it always was.
  A ledger that can't be read at all, whether it's truncated, garbage, or nested too deep to
  decode, counts as an empty one, which vouches for nothing: every leftover is downloaded over
  instead of reused. That costs some bandwidth and budget, and no file is removed or imported
  because of it. The next save replaces the file. An empty cache costs the same kind of thing, a
  re-probe or a re-listing, and nothing worse.
