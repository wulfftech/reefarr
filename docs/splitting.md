# The episode splitter

Sonarr can map one file to more than one episode: a half-hour of two cartoon stories, or an
hour-long double episode. Plex then shows the same file twice, and Sonarr's quality
cutoff, custom formats and upgrades are worked out for the pair rather than for each episode.
The splitter finds those files, works out where each episode ends, and once the operator approves
a file (the page's boxes approve file by file) it cuts it into one file per episode by stream copy and hands the pieces to
Sonarr's ManualImport, each for its own episode. Nothing is re-encoded but, with `smart_cut` on, the
few seconds at the start of a piece where the original has no keyframe near its black (see
[Smart cuts](#smart-cuts)). Every change to the library is Sonarr's own.

It ships off (`split.enabled: false`), and switched on it still changes nothing in the library on
its own: it measures and proposes, and an approval on the Episode splitter page is what starts a
series.

## Which files

A file is a candidate when Sonarr has mapped it to two or more episodes. Its episodes are put in
season and number order, and piece k of the file goes to episode k.

A candidate is only cut when its length can hold the episodes mapped to it. It fails when its
length per episode is under 0.6 of every reference the series has:

- TVDB's runtime for the series;
- the median length of the series' single-episode files;
- with three or more candidates in the series, their median length per episode.

No one reference works alone. Arthur's TVDB runtime is a half-hour while its stories run 11
minutes, and its only single-episode files are its 26-minute one-story specials. Tried on
a real library, about 2% fail, and each one is a mapping problem rather than a
split: a half-hour mapped to four or more episodes, a file holding one
episode and its credits mapped to two, and the like. The page lists them with no cut offered.
Fixing the mapping is Sonarr's job. The short files come to 0.51 of their nearest reference at
most, and the lowest that fits is 0.73.

A file Sonarr has no length for is a candidate with no length, and the measurement gives it one if
the file can be read.

### Files Verification found to hold another episode

A two-story file that Sonarr has on one episode is a candidate too, once Episode Verification has
found the other story in it (`reefarr/split/held.py`). It is measured, cut and imported as the rest
are, with these differences:

- The pieces go in the order the stories run in the file, taken from where each one's TVDB still was
  found. The Loud House's 1x35 file plays 1x36 first. A file where one of the stills wasn't found is
  listed under Not Proposed, and so is one whose cut would put a still in the wrong piece.
- A piece can take the place of a file its episode already has. Sonarr recycles that file whole, so a
  file that is on other episodes as well is never replaced, and nothing is replaced unless Sonarr has
  a recycle bin. Only the original is held in staging.
- Put it back restores the original to the one episode it was on.
- Once the file is split, its season is checked again.

**Split Episodes** on a series' Episode Verification page approves one of these files, after a dialog
that lists the pieces and the files they replace. It is the same approval as Split Selected here. The
button shows once the file has been measured and has a cut. Where the series' rule finds none the row
links to the Split Rule, and any other reason is under Not Proposed here.

## Measuring

For a file of length D holding n episodes, join k is looked for around k·D/n, within
min(12% of D, 35% of D/n) either side. That is wide enough for Octonauts: Above & Beyond's break,
43 s before the middle in every file, and for Arthur's interstitial, and two joins' windows never
meet.

Each window costs one ffmpeg pass, with blackdetect (0.04 s, `pix_th` 0.10) and silencedetect (-45
dB, 0.25 s) together, decoding only that stretch and the 30 s before it (a seek in an mpeg-ts gives no
picture until the next keyframe), and one ffprobe of its video packets. Everything
found is kept: every black, every silence and every keyframe, on the file's own time, and, from the
ffprobe run that reads the file's length, its video stream's codec, profile, level, pixel format,
size, sample aspect ratio, frame rate, field order, time base, tag and colour, which a smart cut is
matched to. The rules are worked out from that, so changing a series' rule never reads a file again.
Under the container's 2-CPU cap, three at a time, a network share gets through about two files a
minute, most of it reading each window and decoding it. That happens once. After that only new and
changed files are measured.

The measurement is kept in `.split-measure.json` (see [State files](state-files.md)), per Sonarr
file id, with the file's size when it was measured. A file whose size has changed is measured
again, and so are one Sonarr has since put on another number of episodes and an entry with anything
wrong in it. A file that can't be measured (one
whose header is damaged, say) is kept as its error, said on the page, and
tried again after a week.

## The rules

A **moment** is a black at least `min_black` long that overlaps a silence: picture and sound both
gone. With `needs_silence: false` any black that long counts, for a series whose music carries
straight over its joins. Each series has one rule:

| Rule | Cuts at | For |
|---|---|---|
| `middle` | the moment nearest k·D/n | most two-story cartoons, and the default |
| `two_cuts` | the moment nearest `at` (within 8 s), then the first moment `gap_min` to `gap_max` after it ends | a stretch between the stories, like Arthur's "A Word From Us Kids" or Ready Jet Go!'s live-action segment |
| `fixed` | a keyframe within 0.5 s of `at` (k·D/n without one), no moment needed | The Loud House, which goes from one story's last shot to the next one's title card with no black between |

For a file of more than two episodes, `at` is the first join's, and join k's is at + (k-1)·D/n.

**Where a piece starts.** A stream copy has to start a piece on a keyframe, and may end it
anywhere. Piece k ends in the middle of the moment's black, and piece k+1 starts on:

1. the last keyframe inside the black, or within a frame (0.05 s) of either edge of it. The last,
   because the detector counts any picture darker than 10% as black, so the start of a "black"
   can be the earlier episode fading out. On the trial file (Hey Arnold! 5x18-19), the first
   keyframe in its black opened piece 2 on "Beaned" still fading; the last opened it on "Old Iron
   Man" fading in;
2. else the last keyframe before the black, at most `lead_seconds` before it. The piece opens with
   that much of the episode before, and the page says so;
3. else the file isn't proposed, and the page says why ("no keyframe within 2 s of the black at
   12:37"). With `smart_cut` on, `middle` and `two_cuts` cut it smart instead (see
   [Smart cuts](#smart-cuts)).

`two_cuts` with its stretch on the first episode, or dropped, is the one exception to the lead:
piece 2 may start on any keyframe after the first moment ends, because it then opens with the end
of the stretch and never with the first episode's story. Arthur's keyframes are exactly 10.43 s
apart, so only a few of its files have one inside the black, and without this it couldn't be
split by stream copy at all.

On a real library, with `middle` for every series but Arthur's (`two_cuts`, `at` 757.2),
Ready Jet Go!'s (`two_cuts`, `at` 725.8, `min_black` 0.04, no silence needed) and The Loud
House's (`fixed`, `at` 675), and a lead of 2 s, this proposes about five files in
six: most cut cleanly, some opening on the end of Arthur's or Ready Jet Go!'s stretch, and a few
with a lead. The rest aren't proposed, or are mapping problems.

## Cutting

Each piece is cut by stream copy on a run of its own, from its keyframe to its end, keeping every
stream but data streams and dropping the original's chapters and container title. Pieces keep the
original's extension; an mp4 is written without an edit list, since with one the muxer hides the
frames between the keyframe and the seek, which are the start of the next episode.

Where an input-side seek lands depends on the file. Measured with ffmpeg 8.0.1, a
seek to the keyframe K plus:

| File | Lands on |
|---|---|
| mkv, H.264 with B-frames | the keyframe before K under 0.2 s; K from 0.2 s |
| mkv, a keyframe on every frame | K at 0.02 s and under; that much past K above it, into the next episode |
| mp4 | K, whatever the offset |
| mpeg-ts | K up to 0.1 s; the keyframe after K from 0.2 s, a second into the next episode |

So no one offset is right, and each later piece's seek is found by trying: a one-frame cut that
keeps the input's timestamps says where a seek to K + 0.01, 0.05, 0.1, 0.2, 0.3, 0.5 and 1 s
lands, and the first on K is used. One a frame later but still in the black is taken; one before
K but still in the black is kept in reserve, and the piece then opens with a little more black.
Once a seek lands past where the piece may start, the file stops.

Every piece is then checked before Sonarr sees it: its length within half a second of its end less
where its seek landed, a keyframe first, and the original's video, audio and subtitle streams,
codec for codec. A piece that fails stops its file.

With `hold_original` on, the original is copied into staging first, as `original<ext>` whatever
Sonarr named it, and the copy has to be the original's size.

## Smart cuts

Off by default (`smart_cut: false`). On, a file the rules would leave out for want of a keyframe at
its black is cut anyway: the piece after the black starts in the middle of it, where the piece
before ends, and is re-encoded from there to the next keyframe and stream-copied from that keyframe
to its end. Only `middle` and `two_cuts` cut smart, and only to a keyframe at most 15 s after the
start. `fixed` has no black to start a piece in, so its files are left out as before. Every file
that has a keyframe at its black is proposed exactly as with the switch off, so switching it on
moves no approval. On a real library that is a few files in a hundred.

The page shows such a cut as "its first 2.5 s re-encoded, to a keyframe", among the files that want
a look first.

**What is matched.** The re-encode is set up from the original's own video stream: codec, profile,
level, pixel format, size (nothing is scaled), sample aspect ratio, frame rate and colour
signalling, with no B-frames (but for the AVI below), at CRF 16 (x264, x265) or qscale 2 (MPEG-2,
MPEG-4). What can't be matched safely is refused, and the page says so: "no keyframe within 2 s of the black at 12:37, and
a smart cut can't match interlaced H.264".

| Codec | Re-encoded by | Profiles it matches | Also refused |
|---|---|---|---|
| H.264 | libx264 | Constrained Baseline, Main, High (8-bit 4:2:0), High 10 (10-bit 4:2:0) | at the cut, a keyframe that isn't an IDR picture (an open GOP): the copy can't start on it with an SPS of its own |
| HEVC | libx265 | Main, Main 10 | |
| MPEG-2 | ffmpeg's mpeg2video | Main, Simple (4:2:0), progressive or interlaced | at the cut: field pictures, repeated fields (soft telecine), progressive frames in a stream flagged interlaced where some frames are interlaced or the picture is an odd number of 16-line rows (240 and 720 lines; not 480, 576 or 1080), a field order or interlacing that changes, DVD-style or SCTE-20 closed captions |
| MPEG-4 (Xvid, DivX) | ffmpeg's mpeg4 | Simple, Advanced Simple | An AVI at 23.976 or 29.97 fps written as a decimal (2997/125, 2997/100) and not as 24000/1001 or 30000/1001. B-frames outside an AVI. B-frames in an AVI: a frame rate other than 24000/1001, 24, 25, 30000/1001, 30, 50, 60000/1001 or 60; audio other than MP3, MP2, AC-3 or PCM; a file that doesn't start at 0; at the cut, audio with uneven times |

In every codec, HDR (PQ or HLG, whose mastering metadata isn't carried over) and a stream with no
frame rate are refused, and interlaced video in every codec but MPEG-2. DivX 3 (msmpeg4v3) and
other codecs are not matched. The container has to be one the piece can be joined in: Matroska for
all four, MP4 for H.264 and HEVC, MPEG-TS for H.264, HEVC and MPEG-2, MPEG program stream (`.mpg`,
`.vob`) for MPEG-2, AVI for MPEG-4.
HEVC in an MP4 has to be tagged `hev1`: an `hvc1` track keeps its parameter sets in its sample
entry alone, and ffmpeg's muxer takes the copied part's own out of its frames, which would then be
decoded with the re-encode's (in a test they came out in the order they were decoded).

A refused file is left out as it is with smart cuts off. A refusal known before approval is the
file's reason on the page, and the splitter's log has one line for each thing that can't be matched,
with how many files have it. One found at the cut stops that file before anything reaches Sonarr,
and its history row says why.

**What frame-exact means here.** The piece starts on the first frame at or after the middle of the
black and holds every frame of the original from there, each once, or the file is refused. The frames before the next
keyframe are re-encoded, so they are close to the original's and not the same bytes; from the
keyframe on they are copied. It does not extend to audio or subtitles, which are copied whole
packet by whole packet (an audio frame is 24 to 36 ms). The piece before ends by time, not by frame
count, as any stream copy does: with B-frames the two can share a frame or two of the black.

**MPEG-2.** An open GOP's leading B-frames are re-encoded and dropped from the copy. Interlaced
video is re-encoded as interlaced frame pictures, the fields the same way up as the decoded frames
say. The stream's own `progressive_sequence` flag decides which the re-encode is, not the file's
label. ffmpeg's encoder unsets it only for interlaced frames, so film coded with it unset (most film on
DVD and broadcast) is re-encoded with it set. An interlaced stream's picture is coded to an even number of
16-line rows, so at an odd number (240 or 720 lines) the two are different sizes: a decoder starts again at the join and
drops a frame, and such film is refused. At 480, 576 and 1080 lines they are the same size and every frame
is there: on ffmpeg 6.1, 21 cuts of film were exact, at 480 and 576 lines in Matroska, MPEG-TS and program streams
and at 1080 in MPEG-TS. Hardware players weren't tried. ATSC (A53) closed captions are carried into the re-encoded frames, and the file is refused if
they are not. A program stream stamps only some frames with a time, so every read of one has ffmpeg
work out the rest (`-fflags +genpts`), and the piece is written as an MPEG-2 program stream. Only
the first picture starting in a packet gets a time there, so each re-encoded picture is stuffed with
zero bytes to 2048, which a decoder skips. That gives most re-encoded frames a time of their own, not
all: one whose picture starts in the last few bytes of a packet gets none, and shares a time. This is
a known limit. Read without `+genpts`, the piece gives one "non monotonically increasing dts" line for
each repeated time, and a player that doesn't work out times can show that frame late. No frame is
lost, and picture and sound are unaffected.

**MPEG-4 with B-frames in an AVI** (`reefarr/split/smartavi.py`). An AVI stores no frame times, only
an order, so this one is cut by counting frames:

- the file is decoded from its start, because a seek into one can decode other pictures: to the
  cut, and for the last piece to the end. The piece is decoded whole as well;
- the re-encode has B-frames as well, so a decoder keeps its one frame of delay across the join;
- the copy starts on the keyframe's own chunk and is unpacked (`mpeg4_unpack_bframes`), so a packed
  bitstream comes out with one frame to a chunk. B-frames that show before the keyframe are dropped
  and the chunks after them moved up;
- the piece stays an AVI;
- the audio has to step by one frame of audio a packet (MP3, MP2, AC-3) or be PCM. A variable
  bit rate MP3 written as if it were constant does not, and is refused: its times drift from the
  sound. Only 2 s either side of the re-encoded stretch is read for this;
- after the join the whole piece is compared with the original, frame count and pictures, the copied
  frames to 45 dB. A packed bitstream that is irregular loses frames on being unpacked, and is refused here. ffmpeg's own
  libxvid writes such streams around a sudden scene change.

A stream copy of such an AVI (a piece with a keyframe at its black, smart cuts on or off) is not
covered by this: ffmpeg can't write the probe that finds where its seek lands, and the file stops at
the cut with "no seek lands on the keyframe".

**How the piece is joined.** The re-encode carries its own parameter sets (H.264's SPS and PPS,
HEVC's VPS, SPS and PPS, MPEG-2's sequence header, MPEG-4's VOL), and the copy has the original's at
its first keyframe and every one after, so a player can start anywhere in the piece:

- H.264: the re-encode takes an SPS and PPS id the original doesn't use, and the original's go in
  front of it, so the piece's codec header holds both and nothing is replaced mid-stream;
- HEVC: an end-of-sequence NAL after the re-encode, so the copy's keyframe starts a coded sequence
  of its own and may take the original's parameter sets again;
- MPEG-2: a sequence end code after the re-encode;
- MPEG-4: the original's VOL in front of each copied keyframe that has none.

Frames that follow the keyframe in the file but show before it (an open GOP's leading pictures) are
dropped from the copy: the re-encode has them. The two parts are joined by ffmpeg's concat demuxer,
the re-encode's length given, so the copy starts on the frame after the re-encode's last, and the
re-encode's decode times are set back by the keyframe's decode delay so they keep rising across the
join. The join goes through MPEG-TS, which puts an access unit delimiter in front of every H.264 and
HEVC frame; they come out again in the piece (but in an MPEG-TS piece, or where the original has its
own), so the copied frames are the original's byte for byte. The audio and subtitles are copied in
one run from the piece's first frame, as in any other piece. An MP4 piece keeps its edit list here:
there is nothing before its first frame for one to hide, and it is what keeps the audio in step with
video whose decode times start before it shows.

**The checks**, on top of every piece's: its video's codec, profile, level, pixel format, size,
sample aspect ratio, frame rate, field order and time base are the original's; its frames are evenly
spaced across the join, both as packets and as decoded frames, with a keyframe where the copy
starts, and decode in the order they show with no errors from the decoder; its audio starts within 0.1 s of its video; and every re-encoded
frame is within 25 dB (PSNR) of the original frame it stands for, the original's picked by their own
times, so a re-encode a frame early or late is caught. Before the re-encode, the frames to be
re-encoded are decoded and, but for MPEG-2, an interlaced one refuses the file: MPEG-4 often says
nothing of its fields but in its frames. A smart piece that fails any of
them stops its file before Sonarr sees anything, as any cut that fails does.

**Measuring again.** The measurement keeps the video stream's description from the ffprobe run it
already makes. A file measured before smart cuts has none, so with `smart_cut` on, a file that would
be cut smart is measured again, after every file never measured, and until then the page says "no
keyframe within 2 s of the black at 12:37; measuring it again for a smart cut".

A smart piece is made in `.split/<file id>/smart/` beside its pieces, which holds a copy of the
piece's video until the join and is removed after it: staging needs about one more piece's size
while it is made.

## State files

Beside `config.yml`, named from `split_file` (`/config/.split.json` by default). See
[State files](state-files.md) for how every one of them is read.

| File | Written by | Read by | Holds |
|---|---|---|---|
| `.split.json` | the splitter alone | the page, and the splitter when it starts | heartbeat, what it is doing, each series' proposal and state, the file in flight and its steps, the files that stopped, the last 50 log lines |
| `.split-history.json` | the splitter, once per finished file | the page | every file finished (split, put back or stopped), newest first, up to 5,000 |
| `.split-asks.json` | the page | the splitter | propose a series again, approve one file of a proposal by that file's own digest (`approve_files`, key `<series id>:<file id>:<digest>`, up to 500 at a time, one ask a file), approve a whole series' proposal by its digest (`approve`, still read so one queued across an upgrade acts, though the page no longer sends it), withdraw an approval, put a stopped file back, carry on after one. Each is claimed once and cleared |
| `.split-measure.json` | the splitter | the splitter | the measurement cache (see Measuring) |
| `.split.d/` | the splitter | the page | each cut's pictures, `<file id>-<k>-before.jpg`, `-after.jpg` and `-opens.jpg` |

Nothing carries on a file half-done. When the container starts again, a file that was in flight ends
the way a failure at the step it was on does (see Carrying out an approval): before its import was
sent it is left out of the approval and its staging is cleared, and from then on it is stopped,
with its held copy and the episodes it was on, for the page to put back or carry on after. The import
step is written to `.split.json` before the import is sent, and one that can't be written isn't sent.

## Carrying out an approval

One approved file a turn, through Sonarr, in the steps the trial on Hey Arnold! 5x18-19 ran
(2026-11-06):

| Step | What happens |
|---|---|
| check | Sonarr still has the file under the id, path and size it was measured at, on the same episodes, the file on disk is that size, and its cuts are the ones approved |
| hold | with `hold_original` on, a copy of the original in `.split/<file id>/hold/`, and the original's quality, languages and release group beside it in `original.json`, which putting it back needs: Sonarr has no record of the original by then. The subtitle files beside the original are held with it |
| cut | every piece, each checked (see Cutting) |
| name | each piece named from the original's scene name with its episode range replaced by its one episode, so its custom formats score what the original's did, else `<series> - S01E01 - <title>`. Sonarr's `parse` has to give the piece's own series and episode back |
| preview | Sonarr's manual import preview of the pieces. Each gets one rejection that is expected, "Episode file on disk contains more episodes than this file contains" (Sonarr guarding a two-episode file against a one-episode one, which is what a split is), and the ManualImport command doesn't apply it. Any other rejection stops the file |
| import | one ManualImport command for every piece, each for exactly its own episode, at the original's quality, languages and release group, `importMode: move`. The page's step shows the command running |
| confirm | every episode on a file of its own, and each file's length, where Sonarr gives one, within 2 s of the piece cut for it |
| clean up | the file's folder in staging, held copy and all |

What Sonarr does in the import, as the trial showed: before either piece lands it removes the
original as an "Upgrade", recorded against both episodes, into its recycle bin (emptied after 7
days), with its `.nfo` and thumbnail; then each piece lands on an episode with no file, the
second about three seconds after the removal, and Sonarr writes each a fresh `.nfo` and thumbnail.
What it does with a subtitle file beside the original was not part of the trial. The pieces are given
none: such a file is timed for the whole original.

**A failure before the import** (check, hold, cut, name, preview) changes nothing in Sonarr. The
file is left out of the approval, its row in the history says where and why, and the series goes
on with its next file. That holds for a call to Sonarr or the disk failing part way as well, so one
file can't hold up the rest. Sonarr not answering at all at the check, before anything is made, is not
a failure of the file: the approval stays and the turn is tried again a minute later.

**A failure at the import or after it** can leave an episode with no file, so the file stops
there. The series waits, the page lists the file under Needs attention with the episodes that have
no file, the held copy and the original's place in the recycle bin. That is so of anything that goes
wrong once the import has been sent, a call to Sonarr that fails included: from then on the held copy
can be the only one, so nothing clears it but a finished split and the two answers below. A look at the
import that gets no answer is not a failure: it is asked again until the import ends or half an
hour is up. The page offers:

- **Put it back**: the held copy imported for every episode the original was on, at the
  original's quality. Sonarr maps the whole file to them again and recycles whatever pieces did
  import. It is done once Sonarr calls the import successful and has every one of those episodes on
  one new file of the held copy's size; until then the held copy and the row under Needs attention
  stay. The file then leaves the approval. Held subtitle files lie beside the held copy under its
  name. Whether Sonarr takes them with it has not been tried on a live one: any it leaves are kept
  in staging, and the log says where.
- **Carry on**: once every episode of the file has a file again (after a put back, or after it
  was fixed in Sonarr by hand), the series goes on. The file leaves the approval and its staging is
  cleared, held copy included.

Neither does anything while Sonarr has a manual import queued or running, or doesn't answer when
asked. A file stopped because its import was still going after half an hour can still have the original
on its episodes, and the held copy is the way back until that import has ended. The log says so, and
the button can be pressed again. Any manual import counts, one started by hand in Sonarr too.

An episode without a file is "missing" to Sonarr for as long as that lasts, and if it's
monitored an RSS grab could fill it. With one ManualImport per file, that is the seconds between
the original's removal and the piece's arrival, unless something fails.

## The page

**Episode splitter** in the web UI's rail is the whole of its interface: what it is doing, what
stopped, every series it found, the history of every file it finished, and a page per series with
its proposal, the pictures either side of every cut, its rule, and the approval. See
[the web UI](web-ui.md#episode-splitter).

## The container

`reefarr-episodemgr` runs `reefarr episodemgr`, the splitter and verification each in a process of its own (`reefarr split` still runs the splitter alone by hand): the same image as the other three, with the library mounted
read-only at the path Sonarr has it (`/media/tv:/tv:ro`), staging read-write for the
pieces and the held copies (under `.split/`, which the fetch loop's staging sweep never looks
into), and `config/`. Two CPUs at most, and the lowest share of them, shared with verification.

Each turn it reads `config.yml` again. Switched off, it writes its heartbeat as "off", clears
anything the page asked (an approval pressed while it's off isn't saved up for when it's switched
on) and waits a minute. Switched on, a turn:

1. claims the page's asks;
2. asks Sonarr for every series' episodes and files, every six hours or when the page asks a
   series to be proposed again. A series Sonarr doesn't answer for keeps its files and approvals, and
   so does every series when the library comes back empty; nothing of one is split until Sonarr has
   answered for it since the container started;
3. works out every series' proposal from what it has measured, and acts on the asks;
4. carries out one file of an approved series, if there is one;
5. else measures one file, so the page's asks are taken between files;
6. else makes the pictures for up to five proposed files;
7. else writes "idle" and waits a minute.

A file is read only when Sonarr's path for it is inside one of Sonarr's root folders as the
container sees them, with no `..` in it, and is a regular file there. A file too short for what
it's mapped to is never measured.

**An approval** is per file. Each proposed file in `.split.json` carries its own `digest` (null for
a file with no proposal), of its cuts, the episode each piece goes to and the files that would be
replaced, and an `approve_files` ask is recorded only while that file is still
proposed, not left out, and its digest is the one in the ask, which is the one the page showed. A
file that changed is said in the log and not approved; the others in the same batch still are.
Approvals add to what is already approved, and the series' `approved_at`, which orders the series,
is stamped by the first file approved while none was. The approval is kept file by file: each
approved file's own digest. A file whose cuts move after the approval (a rule changed, the file
measured again), or that is ignored after it, drops out of it, said in the log, and isn't cut
without a new one; so does one whose episodes swap numbers, or an episode of which gets another file
than the page showed. Files neither approved nor ignored stay proposed for later. Withdrawing an
approval stops anything not yet started.

It is healthy while it has written `.split.json` in the last 15 minutes. It never adds, edits or
deletes a series in Sonarr; its only writes to Sonarr are the ManualImport commands that carry
out an approval.

## Settings

All under `split:` in `config.yml`. The page writes `series:`; the rest are on the Settings page.

| Key | Default | What it does |
|---|---|---|
| `enabled` | `false` | Only a YAML `true` turns it on. Off, the container writes its heartbeat and does nothing else |
| `lead_seconds` | `2` | 0 to 10. How much of the episode before a piece may open with when no keyframe is inside the black between them. 0 leaves those files out |
| `hold_original` | `true` | A copy of each original kept in staging until its pieces are checked. Only a YAML `false` gives it up, and a typo is refused rather than read as off |
| `smart_cut` | `false` | A file with no keyframe near its black cut anyway, its piece after the black re-encoded to the next keyframe (see [Smart cuts](#smart-cuts)). Only a YAML `true` or `false`; anything else is refused by name |
| `series` | `{}` | A rule per TVDB id. A series with none is cut by `middle` |

Each entry under `series:` has a `rule` and the settings that rule reads:

| Key | Default | Read by | What it does |
|---|---|---|---|
| `rule` | `middle` | | `middle`, `two_cuts` or `fixed` |
| `at` | none | `two_cuts`, `fixed` | Seconds from the file's start. `two_cuts` looks for the end of the first story within 8 s of it, and needs one. `fixed` cuts there, or at the middle without one |
| `gap_min`, `gap_max` | `60`, `150` | `two_cuts` | The second moment starts this many seconds after the first one ends: at least `gap_min`, at most `gap_max`. 1 to 3600, and `gap_max` more than `gap_min` |
| `min_black` | `0.10` | `middle`, `two_cuts` | The shortest black that counts, in seconds. 0.02 to 5 |
| `needs_silence` | `true` | `middle`, `two_cuts` | Whether a black has to overlap a silence to count |
| `stretch` | `first` | `two_cuts` | Where the stretch between the two moments goes: the end of the `first` episode, the start of the `second`, or `dropped` |
| `leave_out` | `[]` | all | Sonarr file ids ignored: left out of the proposal and any approval, listed under Ignored on the series' page until restored |

A value it can't use is refused by name, the way every block in the file is, and the fetch loop
keeps the last config that loaded. Keys are TVDB ids, as numbers or quoted digits; the same series
twice (`295` and `"295"`) is refused.
