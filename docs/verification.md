# Episode verification

A file in the library can be filed under the wrong episode. A download named for one episode may
hold the next one. A block of subtitle files may each belong to the episode after. Sonarr goes by
the names, and so does Plex. Episode verification checks a series, or one season of it, file by
file against what TVDB says each episode is, and says per episode:

| Verdict | Means |
|---|---|
| matches | its still or its dialogue picks its own episode, and nothing says otherwise |
| looks like 5x04 | its frames match 5x04's still strongly, or its audio picks 5x04 and the still doesn't say otherwise |
| its subtitles are 5x05's | the subtitle file beside it is 5x05's dialogue, and its frames or its audio say the video is its own episode |
| can't tell | no still and no dialogue, or the evidence is weak or disagrees |

Beside the verdict, with `same_video` on, it says when an episode's file is **the same video as
another episode's file** (below).

A check only reads. For a file that looks like another episode, the page can then **reimport**
it onto the episode it is, when the operator asks (below); that is the one thing here that
changes the library, and it goes through Sonarr like the splitter's. Fixing subtitles is Bazarr's.
The page says which to fix and shows why.

It ships off (`verify.enabled: false`). Switched on, it still does nothing until the Episode
verification page asks it to check a series.

## Settings

```yaml
verify:
  enabled: false
  stt_url: http://192.0.2.10:8610
  still: default
  title_cards: off
  subtitles: default
  audio: default
  same_video: off
```

- `enabled` turns verification in the reefarr-episodemgr container on. Only a YAML `true` does; off, it writes its
  heartbeat and clears anything the page asked.
- `stt_url` is the speech-to-text service (`stt/` in this repo), as `http://host:port`. Left out,
  there is no speech-to-text, and the dialogue comes from subtitle files alone. It is held to
  `sonarr.web_url`'s rules, because the Settings page shows it: http or https, a host, no login,
  no query. Audio goes there and nowhere else.
- The five ways of checking an episode each take `off`, `available` or `default`: never offered,
  offered on Check Series' dialog unticked, or offered ticked. Settings' Episode Verification tab
  sets them. A check is asked for with the ways ticked on the dialog, and goes on with those that
  are still offered when it starts; one asked for with none (a page with no script, or the season
  checked again after its subtitles were removed) takes the `default` ones. Absent, stills,
  subtitles and audio are `default` and the other two `off`. `true` and `false` read as `default`
  and `off`, as `same_video` and `title_cards` were switches; anything else is `off`.
  - `still`: each file's keyframes against TVDB's stills ([what a file shows](#what-a-file-shows-against-tvdbs-still)).
  - `title_cards`: the episode's title read off its title card ([title cards](#title-cards)). It
    reads a few files of a season right through, which is slow the first time. It needs
    `tesseract`, which the image carries, or a vision model set on Settings
    ([read by a vision model](#read-by-a-vision-model)).
  - `subtitles`: the subtitle file beside each video, against the descriptions.
  - `audio`: the files whose stills are not sure, sent to `stt_url`. Offered only with `stt_url` set.
  - `same_video`: each season's files compared with each other, for one video filed as two
    episodes ([the same video under two numbers](#the-same-video-under-two-numbers)). It decodes
    files the stills don't need.
- Check Series' dialog shows how long the check would take with what is ticked: each way's
  seconds a file, times the files of the series or season (Sonarr's count, from the listing).
  The seconds are what checks have taken (`rates` in `.verify.json`, each way's time over the
  files it looked at, halved past 2,000 files so it follows what checks take now), and a guess
  before any check has been timed. A way the cache makes free on a second check still counts its
  first check's time, so the estimate is an upper bound for a series checked before.
- Each season's results name the ways it was checked, and the series' summary every way any
  season was, for the Checked table's Methods column. A season checked before they were kept had
  stills and subtitle files, and the rest as its switches said.

## What a file shows, against TVDB's still

TVDB's still for an episode (Sonarr's "screenshot") is a frame of the broadcast, so a file that
holds that episode shows that picture somewhere. Every keyframe of the file is compared with every
still in its season (`reefarr/verify/stills.py`):

- **Keyframes only.** ffmpeg skips decoding every frame between them (`-skip_frame nokey`). On
  Seinfeld season 3's 22-minute 1080p files that is about 230 pictures and 7.3 s a file under the
  container's two CPUs. A feature-length file is compared on at most 1,500 of them.
- **Small and grey.** Each picture and each still is shrunk to 32×24 (4:3) or 32×18 (16:9) grey
  values, brightness and contrast taken out, and two are compared by correlation (1.0 is the same
  picture).
- **In whatever framing each has.** A 4:3 picture is also compared by its middle 16:9 band: a
  4:3 show's still may be 16:9, and a 16:9 remaster's still may be the whole of a 4:3 picture whose
  sides were cut. The shape is the display aspect, so an anamorphic DVD is 16:9.

- **A second look.** A still is rarely a keyframe. On live action the nearest keyframe is close
  enough; on animation the pose changes between keyframes and the correlation collapses (The Loud
  House 2x19: the file's best keyframe and the still are the same scene a beat apart and correlate
  0.49, where a true match elsewhere scores 0.92 to 0.999). So the cells that decide verdicts are
  looked at again: every still of an episode the file is on, and any other still that scored 0.45
  or more on the keyframes (an accusation needs 0.6 raw, which a near miss may reach). Around each of its best three keyframes
  is a window of three seconds before to three after, at four pictures a second. A file is
  looked at in one pass: the windows of all its cells are merged where they touch or overlap, each
  merged window is decoded once (one seek), and every cell is scored on every picture. At most 24
  windows a file, the file's own stills' first and then the rivals' by keyframe score; a cell left
  out keeps its keyframe score. The best picture replaces the cell, and its time the cell's time,
  only where it is higher.
  The page's frame is taken at that time.
- **A whole look.** A file's own still that both leave under 0.8 may be between keyframes nowhere
  near the ones looked around (SpongeBob 1x01's is at 3:31, its best keyframes elsewhere). The file
  is then decoded right through once, at four pictures a second, and its own stills scored on every
  picture. Rivals have no such look, and the best of every picture is higher than the best of the
  keyframes whether the still is there or not, so it counts at 0.8 or more: the stills it has found
  were at 0.93 to 1.0. From 0.7 it also counts when it beats the still's score on every other file of
  the season by 0.25 (The Loud House 4x49's is 0.785, and 0.43 at best elsewhere). Files that are
  another episode have reached 0.76, but on stills that score as high elsewhere. It is slow
  the first time (206 s for a 19-minute HD file) and kept in the cache.
- **A zoomed look.** TVDB's still may be a closer crop of the picture than the file has (SpongeBob
  1x41's is its middle three quarters). An own still that is still under 0.8 is looked for once
  more, around the whole look's best moment and the best two keyframes, in crops of 70% to 90% of the
  picture. It counts only at 0.9 or more.

Per file, each still's best correlation and the time of the picture that gave it are kept.

Stills are fetched from the address Sonarr gives (TVDB's artwork host), over http or https only,
5 MB at most. A still that can't be had is an episode with no still.

## What is said, against TVDB's description

The dialogue is the subtitle file beside the video, or speech-to-text of its audio
(`reefarr/verify/dialogue.py`). Each description in the season (its title twice and its overview)
is scored against it by TF-IDF cosine, with no model at all: words weighted by how rare they are
across the season's descriptions, the common ones and any of two letters left out.

The subtitle file is the English `.srt` named after the video: `<video>.srt`, `<video>.en.srt`,
`<video>.eng.srt` or `<video>.English.srt`, with a plain one taken before a `.hi` or `.sdh` one.
A `.forced` file holds only the lines in another language and is never the dialogue. It is read as
UTF-8, or else as Windows-1252, and 4 MB at most.

## From scores to a verdict

A raw score says little on its own: a still of the opening titles correlates well with every
file, and a description full of the show's usual words scores well against every file's dialogue.
So each still's (and each description's) score for a file is set against the median and spread
(median absolute deviation) of its scores across the season's files (`reefarr/verify/verdict.py`).
The spread is floored at 0.01 for stills and 0.02 for dialogue.

Each kind of evidence gives its own verdict per episode:

- **matches** when its own episode's z beats every other episode's by 1.0;
- **looks like X** when X's z is strong (8 for a still, 4 for dialogue) and beats its own by 1.0;
- **can't tell** otherwise, and whenever the episode has no still (or no description).

Dialogue with no word of any description in it (a file with no speech) is no evidence of either kind.

A still that says X also becomes can't tell when the audio is sure (a match with a z of 4 or more)
that the file is its own episode, X's own file shows the still at 0.9 or more, and this file shows
it at less. It is X's file's picture, and only like one of this file's: SpongeBob 6x17's still, a
title card, is at 0.995 on its own file and 0.766 on 6x16's.

A file on two episodes looks like two others, the first of them for its first episode. Where only one
other is found, it is said of the episode whose half of the file it is in: the still's moment, or the
half of the dialogue that is more like it. Where that isn't known (the audio of a file longer or shorter
than its episodes, or on three or more) and it falls to an episode that matches, it is not passed on to
another: that would be a guess, and Reimport would act on it.

A file can also be on more episodes than it holds: a half-hour of two stories on 19. When a check
starts, each file of the series on two episodes or more is held to the splitter's
[length test](splitting.md), against the same three references, with the middle of the episodes' run
times as TVDB's, and against the run times TVDB has for its own episodes. One under 0.6 of all of them is listed
under Mismatch Detected with how many episodes it is on and how many it has the length of, by the
shortest. One nearer than that isn't: a file on three with the length of two. It changes no verdict: the
episodes found in it match, and the rest mostly can't be told.

A file that runs a story or more past its episodes' run times may hold that many more ("Also
holds" on the page): the strongest rivals, while the file is found its own episode. A still finds one
by its picture being in the file. Dialogue finds one only where it takes over: the transcript is cut
into as many even parts as the file would have stories, and the other episode's description has to
score above the file's own on one of them. SpongeBob 1x17 is one story and 7 minutes of credits, and
its dialogue has the names 1x24's synopsis is made of, but its own description leads both halves.

### Files of two stories

That finds a second story only in a file that is on one of its two. A file of two on a wrong episode
has nothing of its own, and read as "looks like" one of them, or as can't tell. So a file long
enough for two stories, on one episode or on two, is also judged by its halves, whatever it is linked
to (`reefarr/verify/stories.py`). Each half of the transcript is scored against the season's
descriptions, and a still at 0.9 or more says its story is in the file, unless it is another episode's
and another file shows it too. Two stories are named when:

- both stills are in the file, one in each half; or
- one is, and the other story is its neighbour by number and the best of the rest on its half, with a z
  of 4 or more; or
- they follow each other by number, at 3 or more each, 9 together, and each within 2 of whatever its
  half scores best.

Each also has to outscore the other on its own half, unless its still is there. Length alone names
nothing: a 22-minute file can be one special filed under a wrong number (SpongeBob's 3x19, 3x29, 3x33
and 4x12 were).

A file on one of its two matches and "also holds" the other. A file on both matches. Any other looks
like the two it is, and Reimport offers both. Two stories that leave out an episode whose own still
matches the file are not named. A file on one episode and a story past it is transcribed
even where its still is sure, for its halves only: SpongeBob 3x06's file is 3x05 and 3x06, and once
its still was found nothing asked what the other half was.

Measured on 2026-12-14 on SpongeBob's and The Loud House's transcripts, by dialogue alone, which is
also what the numbers were set on. Of 136 pairs of neighbouring one-story files joined end to end, 110
were named and none wrongly. Of 270 single files cut in half, 5 were named as two, and of 1,249 pairs
that are not neighbours, 15. Of the files linked to two episodes whose verdict was already a match, all
but one were given the same two; that one (11x54 and 11x55) is in a run of files linked one episode
along.

A file's other episodes (a two-story file) are neither its own nor a rival. The subtitles and the
audio are normalised against one baseline: each file's subtitle file, or its transcript where it
has none.

Then one verdict overall:

| The still or the audio | The subtitle file | Overall |
|---|---|---|
| one says its own, neither says another | anything but another episode's | matches |
| one says its own (the audio, or a still that is sure) | another episode's, X | its subtitles are X's |
| one says X, neither says its own | anything | looks like X |
| one says its own, the other says X | anything | can't tell |
| neither says anything | its own | matches, by its subtitles alone |
| anything else | | can't tell |

A subtitle file never says on its own that a video is another episode: it can be wrong by itself.
It isn't enough to say a video is its own either, and the page says when a match rests on it
alone. Bazarr fetches subtitles by the file's name as often as by its contents, so a misnamed
video's subtitles agree with the wrong name.

**A still is sure** when it matches with its own z of 8 or more, the strength a still needs to
say a file is another episode. A still that matches by the margin alone can be a set two episodes
share: in Seinfeld season 3, the parking garage of 3x06 matched the still of 3x22, "The Parking
Space", at z 3.8. So a still that isn't sure doesn't settle the video alone.

**Speech-to-text runs** for every episode whose still isn't sure, when `stt_url` is set and Audio is
one of the ways the check looks. Without Audio, kept transcripts are not read either.

On Seinfeld season 3, from the trial's scores (`tests/test_verify_seinfeld.py`):

| | Matches | Its subtitles are X's | Can't tell | Wrong |
|---|---|---|---|---|
| As named, with speech-to-text (18 of 22 files transcribed) | 19 | 4 | 0 | 0 |
| As named, subtitles alone | 19 (12 by subtitles alone) | 2 | 2 | 0 |

Each single-episode file claimed as each other episode in turn (462 cases): with speech-to-text,
435 said the episode it really is and 27 can't tell; none passed as a match and none named the
wrong episode. With subtitles alone, 88 said the episode it really is, 372 can't tell, and two
passed as matches by their subtitles alone: 3x19 and 3x21 claimed as the episode after, whose
subtitles they carry.

## The same video under two numbers

With `same_video` on, the season's files are also compared with each other
(`reefarr/verify/same.py`), for one video filed as two episodes: a download named for 5x12 that
is 5x04 again, or a two-story file whose second half is also a file of its own. It needs no still
and no description.

- **A picture as a hash.** Each keyframe the stills decode is also shrunk to 9×8 grey values,
  and each of 63 bits says whether a value is darker than the one to its right (a difference
  hash). Two hashes 8 bits apart or fewer are one picture: the same picture in two encodes is a
  few bits apart, two unrelated ones about 32. A 4:3 picture is hashed by its middle 16:9 band,
  so a 4:3 release and a 16:9 remaster cut from it are compared by what both show. A picture all one grey
  (black, a fade) has no hash.
- **What the season shares is left out.** A picture with a near one in at least half of the
  season's other files, and in at least two, is the show's (the opening, the credits, a stock
  shot), and is left out of comparing that file with any other. A season of two or three files
  has nothing left out.
- **In order, the same distance apart.** What is left is the longest run of one file's pictures
  whose near pictures in the other come in the same order. Two pictures of the run hold together
  when they are at most 20 s apart and as far apart in the other file, within 2 s. A picture of
  the run that holds together with a neighbour counts, and so do the pictures between two that
  do: an encoder keyed every few seconds has pictures in the middle of a shot that one keyed at
  each cut has nothing near. Two episodes' sets and stock shots give near pictures that land
  anywhere, or in order at odd distances.
- **The same video** when that covers 60% of either file's pictures, with 12 in the run at the
  least. Either file: one may be a two-story file holding the other as one of its halves.

The thresholds were set on synthetic clips, not on the library (`tests/test_verify_same.py`, and
`tests/test_verify_same_ffmpeg.py` with clips ffmpeg makes and encodes three ways). On the ffmpeg
clips the same video was covered 0.97 to 1.0, two episodes sharing an opening and credits 0.19
to 0.36 in a season of two, and 0.0 in a season of five.

It is a finding beside the verdict, not a verdict. Each of the two episodes' rows says it is the
same video as the other's file, how much matched in order and where in the file, and is among
what to fix. Which of the two is right is the still's, the dialogue's or a person's to say.

Hashing the keyframes the stills decode anyway is a fraction of a second a file, and comparing a
season of 22 files about a second. What costs time is the decoding it adds: every file of a
season with no stills (which is otherwise not decoded at all), and once each file checked before
it was switched on (its scores are cached; its print isn't). Each file's print is kept in
`.verify.d/prints/`, by Sonarr file id and size, so a check after that decodes nothing new. A
season too big to compare every picture with every other in 400 million comparisons (about 20 s)
is compared on an even spread of each file's pictures.

## Title cards

Some shows put the episode's name on screen: a title card at the head of each story, and on some
a "CAST - <title>" line in the credits. Read off the picture, it says what the video is without
any inference from the plot (`reefarr/verify/cards.py`, `ocr.py`). It was set on Tish Tash season
1 and The Loud House season 3.

- **Where the cards are.** A season's cards sit at the same places in every file, so four of its
  files are read right through (a frame every two seconds, cut by ffmpeg and read by Tesseract
  both ways up), and a place where two of them read their own title is a *slot*, as a share of
  the file. Every other file is read inside the slots only, a frame a second. Text read anywhere
  else counts for nothing: a sign in a scene, a teaser, a recap.
- **What a title is.** Each line a frame reads, and each pair of lines, is compared with each
  episode's TVDB title in lower case with no punctuation. A long line that holds the title is
  looked into. A title of under five letters needs the whole line, and two episodes with the same
  title say nothing for each other. Text most of the season shows (the series' name) is dropped.
- **A title is all its words.** A read scores no more than the share of the title's words it
  holds (a word of three letters or more, held when 60% of its letters are there in order). A
  sign reading "City of Bikini Bottom" is two thirds of "Hello Bikini Bottom!", not the 0.86 a
  plain string ratio gives it. A card that runs words together ("Mermaidman") still holds them.
- **The verdict.** *Matches* when the file's own title reads to 0.80 and beats every other
  episode's by 0.15. *Looks like X* when X reads to 0.85, the own title is under 0.60 and X is
  0.25 clear of it. Otherwise *can't tell*, and no card at all when nothing was read. A file's
  other episodes are neither the own title nor a rival; a file mapped to more than four episodes
  has no card verdict.
- **Where it stands in the overall verdict.** It says what the video is, as audio does: a match
  and a "looks like" together are *can't tell*, and `basis` gains "card". It does not make a still
  sure and does not stand in for audio when subtitles disagree, so a card never removes the need
  for speech-to-text.
- **What it cannot do.** Tesseract reads a plain title card well and a stylised one badly: on
  The Loud House's comic-lettered cards it reads few titles, and a GPU engine (EasyOCR, tried on
  the same frames) did no better. Its credits' plain "CAST" line carried most of the reads: cards
  and credits together matched 21 of 29 claims there, and 30 of 31 on Tish Tash. The check says
  when a season shows no cards, and a file with none has no card verdict.

The text read is kept per file (`.verify.d/cards/<file id>-<size>.json`, with the engine), so a
second check reads only the seconds it has not. The pages show what a card read and where, with
its frame.

### Read by a vision model

A card lettered by hand on a busy background is beyond Tesseract: on SpongeBob SquarePants season
2 it read 5 of 34 files' own titles. A vision model read 31, named the one swapped pair, and called
nothing wrongly.
`reefarr/verify/vision.py` sends a frame to a model server that speaks Ollama's
`POST /api/generate` with images, and asks for the title on the card or NONE.

- **Settings,** Vision Models on Settings' Episode Verification tab, kept in `.vision.json`
  beside the credentials file at mode 0600, never in config.yml or `.env`: the Gate Address (the
  server, or a gate in front of it), Gate Model, and Gate Token, sent as a bearer. With no address
  or model, Tesseract reads the cards as before. A gate is a queue in front of a GPU that
  has other work. The token and key
  are never drawn on the page; a blank one keeps what is stored, except that a gate address with
  another scheme, host or port, or none, forgets the stored gate token. The daemon reads the file when a
  season's cards start, so a change applies from the next season.
- **More models, on OpenRouter.** An OpenRouter API Key and OpenRouter Models, one a line such
  as `nvidia/nemotron-3.5-super-vl:free`, add models asked through
  OpenRouter's chat API, beside the gate or instead of it. Each model reads one frame at a time
  from the same pile, so two models read a file in about half the time, and a busy one leaves its
  frames to the others. Settings' OpenRouter Gap (`verify.openrouter_gap`, 0 by default) is the
  fewest seconds between two calls to one model; a free model (`:free`) is never asked sooner
  than every 3.1 seconds (its 20 a minute), and one whose day's limit is spent rests until
  OpenRouter's reset. The cache is one for all of them,
  named after the first model, so adding or removing an OpenRouter model reads nothing again. A
  frame sent to OpenRouter leaves your network, and a free model's provider may keep it.
- **The opening is always read.** Each file's first two minutes, a frame every two seconds, as
  well as the places the survey learned: a file that opens with the theme song has its card later
  than one that does not, and a survey can learn only the one.
- **A title is read twice.** The seconds either side of a frame that reads anything are read too,
  and a line counts only where a frame within a second and a half reads it alike. A model asked
  about a frame with no card sometimes makes a title up from the show's logo; a card stays on
  screen for seconds. A second read asks for no third, and a file is given at most 120 of them, so a
  model that answers something on every frame doesn't have the whole file read.
- **A frame that couldn't be read** (Tesseract failing, or ffmpeg or Tesseract taking too long) isn't
  kept as a frame with no text: the next check reads it again.
- **A frame is the second it is filed under.** Each is cut by its own seek to that second, as
  the page's pictures are, so the Title Card picture is the frame the model read. The fps filter
  that cuts Tesseract's runs files a frame under a second it shows about half a second later.
- **A full queue.** A 503 or 429 is waited out (its Retry-After, at most two minutes) three times
  a model. With every model still busy, the frames read so far are kept and the check comes back
  to the same file: a busy gate is not a failed file, and nothing is said. A gate that does not
  answer at all (refused, dropped, timed out) is treated the same, asked again every 30 seconds,
  but not for good: after 40 turns in a row with no answer, an hour or more, the season goes on
  without title cards and the log says so, since an address with a mistake in it never answers.
  Reefarr is the gate's `batch` client, so every other client goes first.
- **Cost.** About 67 frames a SpongeBob file, at about two seconds each on an ordinary desktop GPU,
  one call at a time: around two minutes a file, and a survey of four files read right through
  once a season.

## Speech-to-text

`stt/` in this repo is a small service that runs Whisper `small` (faster-whisper, int8) on an
NVIDIA GPU. It answers OpenAI's transcription call, `POST /v1/audio/transcriptions`, with the audio
as a multipart `file`, and `GET /health`. It runs on any machine with an NVIDIA GPU, on port
8610:

```bash
cd stt && docker compose up -d --build
```

The trial measured it at 26 times real time, about 51 s for a 22-minute episode, in about 1 GB of
a mid-range card. A media server's CPUs are usually Plex's, which is why it is a service of its own.

- The model is in the image, so once built the service never reaches the internet.
- The GPU comes by CDI (`devices: nvidia.com/gpu=all`), not a `deploy`
  device request, which can lose its device nodes after a systemd reload.
- One transcription at a time. A second request waits its turn, before its audio is read, so uploads
  never pile up in memory. A client that sends nothing for a minute is dropped.
- When the GPU fails (it has after unattended driver updates), that request is a 503 and the
  model is loaded again on the next one.
- After 10 minutes with nothing asked, the model is dropped. That took the
  service's share of the card from 416 MB to 86 MB (the CUDA context stays). Loading it again
  costs about a second on the next request.
- An upload is capped at 200 MB, written to a temporary file of its own and deleted after.
  Nothing it hears is kept or logged.
- It has no login. It is on the LAN only, and all it does is turn audio into text.

The image pins faster-whisper 1.2.1 and ctranslate2 4.8.5, and needs two fixes the trial found:
PyAV below 15 (15 removed an option faster-whisper uses), and the CUDA libraries from pip's
`nvidia-*` wheels on `LD_LIBRARY_PATH` before Python starts, which the Dockerfile sets and checks.

What verification sends is the file's first audio stream tagged English that isn't a commentary, cut
in the reefarr-episodemgr container to 16 kHz mono Opus at 24 kbit/s (about 4 MB for 22 minutes, 12 s to cut). It sends the whole episode, not a sample:
three two-minute windows wrongly accused four of Seinfeld season 3's 23 episodes. Each transcript
is kept in `.verify.d/text/`, by Sonarr file id and size and by the language and the model, so a file
is transcribed once until one of them changes. One with nothing in it is not kept.

The service is told an English stream is English. With none tagged so, the first is sent and Whisper
works its language out; a transcript in another is dropped and said on the row, since the descriptions
it would be scored against are English.

A failure (no audio stream, the service down, a timeout after 30 minutes) is that episode without
its audio, said on its row. Two failures running in a season and the rest of the season goes
without speech-to-text, rather than every file waiting out a timeout. The service's address is
never said on the page or in a log.

## The check

Verification (`reefarr/verify/daemon.py`) runs in the reefarr-episodemgr container, beside the
splitter, each in a process of its own (`reefarr verify` runs it alone by hand). It sees the library
read-only at the path Sonarr has it, and `config/`. It is held to two CPUs and the lowest share of
them, shared with the splitter. A check never changes the library or Sonarr: it reads Sonarr's
series, episodes and files. A reimport the operator asks for writes copies under `staging_dir` (the
staging mount, as the splitter's) and nothing in the library: every change to the library is
Sonarr's own import or delete.

A turn is one piece of work. Switched off, it writes its heartbeat as "off", clears what the page
asked and drops the check in hand. Switched on, a turn takes the page's asks (check a series or
one season, stop a check, reimport files). Every six hours it lists Sonarr's series and their seasons with files,
for the page's picker. Then it does one piece of the check in hand, or starts the next one asked
for.

A check goes season by season, because each still and description is judged against the
season's other files. A whole series is its seasons from 1 on. Season 0, the specials, is checked
only when it is asked for by itself. A season's pieces:

| Piece | What | A turn |
|---|---|---|
| stills | every episode's TVDB still fetched and read, and the page's copy made | the whole season |
| keyframes | one file's keyframes against the stills, and with the duplicate video check its print; a file the cache has (and whose print is kept) costs nothing; nothing at all with neither asked for | one file |
| subtitles | every file's subtitle file read and scored | the whole season |
| cards | with title cards asked for: a file of the survey read right through, then each other file at the slots | one file |
| speech | one file's audio cut and transcribed | one file |
| verdict | the verdicts, the pictures of the best frames, the files compared with each other when the duplicate video check is asked for, the season's results written | the whole season |

**What goes to speech-to-text:** every file holding an episode whose still isn't sure. Each
description is judged against how it scores on the season's other files, so dialogue is judged
only with a baseline of eight files with dialogue (or every file of a smaller season, and never
fewer than three). When dialogue is wanted, or there are subtitle files, and the season has too
few files with subtitles, files whose stills are sure are transcribed too, until it has one. A
season of 22 files with no subtitle files is then about 20 minutes on the GPU. One whose stills
are all sure and has no subtitle files sends nothing.

The page leaves its asks for the next turn: at most five reimports and fifty of anything else. One
more is refused there and then, and those waiting stay.

A reimport job runs at the start of a turn, before the next piece of a check, one job a turn, and
never for the series a check is in hand for (it waits until that check ends).

A restart part way through starts the check again. The cache (`.verify-cache.json`: each file's
scores, by Sonarr file id and size and the season's stills, with the best three keyframe times of
each still and the second look's result, which carries a version) and the kept transcripts make
what was done quick to redo. A cache written before the second look existed keeps its keyframe
scores and is looked at once more, around the one time it kept, by opening the file for its
windows and not decoding it through; a file that needs only that is one turn. A window that can't
be decoded leaves the keyframe score as it was and is tried again next check.

A library path is used only as the splitter uses one: absolute, no `..`, inside one of Sonarr's
root folders as this container sees them, and a regular file there. Docker calls the container
healthy while `.verify.json` has been written in the last 45 minutes. A turn can take longer than
that, but the file is written before each program or model call in it, and each is held to 30.

The state files are `.verify.json` (the heartbeat, the check in hand and the queue, the reimport in
hand, those that stopped until each is dismissed, the series for the picker, each checked series' counts and a short
log), `.verify-asks.json` (the page's),
`.verify-cache.json` and `.verify.d/`. That holds each series' results (`<series id>.json`), the
pictures (`p/`), the transcripts (`text/`), with `same_video` on each file's print
(`prints/`) and with `title_cards` on the text read off each file's frames (`cards/`). Each is read the way every state file is
([state files](state-files.md)).

## Reimport

A file that looks like another episode is a file on the wrong episode. On a series' page each such
file has a box and a **target**: the suggested episode, preselected, or any other episode of the
season (with a file or without) from the list beside it. A file on more than one episode (a
two-story file, one row of the table for the file, its episodes together) has a target for each
episode it is on, each preselected with that episode's own suggestion (the episode itself where it
looks like no other), and is reimported as a whole: one copy onto all its targets. A file on one
episode that holds two others has a second target, which can be left empty. **Reimport
Selected** puts every ticked file onto its targets as **one job**, so a swap (the file on 1x03 is
1x04's, and the file on 1x04 is 1x03's) is carried out together: both copies are held before either
is imported. A file with a row that looks like another episode can be ticked, and a file is never sent
to the episodes it is on.

The job follows the splitter's steps (`reefarr/verify/reimport.py`), each said in the log and on
the page's **Now** row while it runs:

1. **check.** Sonarr still has each file under the id, path and size the check saw (the check keeps
   each file's size in its results), on exactly the episodes the check saw it on. Each file has one
   target for each of those episodes, or two where it is on one and holds two, each an episode of the series, all in one season and in
   episode order, not the episodes the file is on, no two files (or two episodes of one) go to one
   episode, each file is one this container can read, and staging is there to write to. Each target
   has the file it had when it was checked, or none where it had none: the operator chose by what the
   page showed, and a file that arrived since is not to be replaced unseen. Sonarr
   recycles the file a target has whole, so a target's file that isn't one of the job's has to be on
   no episode the job doesn't give a file to, and Sonarr has to have a recycle bin for it to go to.
2. **hold.** A copy of every file of the job in `.reimport/<series id>-<time>/` under staging,
   before anything is imported, and a `job.json` saying which is which.
3. **name.** Each copy is named for the episodes it is going to: the original's scene name with its
   episode tag replaced (so its custom formats score what the original's did), or
   `<series> - SxxEyy - <title>`. A copy for several episodes is tagged `SxxEyy-Ezz` when they are
   consecutive (`SxxEyyEww` when not) and titled with each episode's title. Sonarr's parse has to
   read exactly those episodes back.
4. **preview.** Sonarr's manual import preview of the job's folder. An existing file on the target
   makes Sonarr's upgrade rules reject the copy ("Not an upgrade for existing episode file(s)", "Not
   a quality revision upgrade for existing episode file(s)", "Not a Custom Format upgrade for
   existing episode file(s)"), and one on more episodes than the copy is rejected with "Episode file
   on disk contains more episodes than this file contains"; the ManualImport command does not apply
   them, so those four are expected. Any other rejection, or an episode other than the target, stops
   the job.
5. **import.** One ManualImport command, each copy onto exactly its targets (`episodeIds` holds
   all of them, and a copy for several is a `multiEpisode` import) at its original's quality,
   languages, release group and indexer flags, `importMode: move`. Sonarr is asked for its episodes
   once more just before, since the copies can take a while: the job is dropped, nothing changed,
   unless the files it moves and replaces are where they were at the check. The import has half an
   hour, and a look at it that Sonarr doesn't answer is made again until then. Sonarr renames each to its
   naming scheme and recycles the file each target had.
6. **confirm.** Each target now has a file of the copy's size that is not the file it had, and the
   targets of one copy are on one file.
7. **release.** For each source episode that is not itself a target of the job, if Sonarr still has
   the original under the same file id there, it is deleted through Sonarr (its recycle bin), once
   for a file that is on several. That
   episode shows as missing and the fetch loop, or Sonarr's own search, fills it in as for any
   missing episode; nothing is searched for here. This comes after the confirm so an original is
   deleted only once its copy has been seen on the other episode.
8. **clean up.** The job's folder is removed.

Once the import is confirmed, every row about a file that moved or was replaced is taken out of the
results and a check of its season is queued. The page keeps nothing of where a file came from: under its
new name it passes or fails as any file does.

A failure before the import (the check, hold, name or preview) changes nothing in Sonarr: the job
is dropped, the folder cleared, and the log says which step and why. A failure at the import or after
it **stops** the job: the copies stay in staging, and the page's **Reimport** row and the log say
which episode has which file now and where the copies are. That row stays, whatever other jobs run
after it, until its **Dismiss** is pressed, which takes the row away and nothing else: the copies in
staging are the operator's to delete. Nothing is undone by itself; the
operator puts it right in Sonarr, with the copies if need be. A restart part way through a job is
also a stop, with the copies kept.

Reimport only runs when the page's button is pressed, so it has no setting of its own; it needs
`verify.enabled` as every ask does, and it needs `staging_dir` mounted writable in the container.
The library mount stays read-only. Nothing reimports by itself.

## Remove Subtitles

A file whose video is its own episode and whose subtitle file is another episode's dialogue
(*its subtitles are X's*) can have them removed, once Bazarr is set up: its address (e.g.
`http://bazarr:6767`) and API key under Settings → Episode Verification → **Bazarr**, kept in
`.bazarr.json` beside the credentials file at mode 0600, or `BAZARR_URL` and `BAZARR_API_KEY` in
the `.env` beside docker-compose.yml, which win value by value and show on Settings as set there.
reefarr-episodemgr reads them every turn. Neither goes in config.yml, and no page ever shows the
key. Without both, the page offers no removal. A stored key belongs to the server it was saved for:
an address with another scheme, host or port forgets it unless it is typed again, because anybody
who can open the page can change the address. For the same reason the page refuses a new address
while the key is `BAZARR_API_KEY`'s; set `BAZARR_URL` beside it.

The page asks for the file alone; the process works out the rest (`reefarr/verify/subtitles.py`,
`reefarr/bazarr.py`) and refuses, in its log, unless:

- the file is still on a subtitle mismatch in the series' results;
- Sonarr's file has the name and size the check saw;
- the subtitle file beside the video (the English `.srt`) is the one the check read, by its name,
  size and time, which the check keeps in its results, and Bazarr lists it, by name, for one of
  the file's episodes. A season last checked before these were kept is checked again first.

Bazarr does the removing, so it does not fetch the same subtitles again. Where Bazarr's history
for the episode has the fetch that wrote that file, its provider and id go on Bazarr's
blacklist, and Bazarr deletes the file and searches again. A file Bazarr never fetched is deleted
through Bazarr with nothing blacklisted. Subtitle tracks inside the video are never touched,
since no check reads them.

Once the file is gone, its season is checked again, from the cache. A removal Bazarr was asked for
and didn't answer may have been made: it is said so, and the season checked again. Until then its row has no
box: whatever Bazarr puts beside the video next has not been checked.

## The page

**Episode verification** (`/verify`) has the series picker, the check in hand and the ones asked
for, and every series checked with its counts. A series' page has a section per season checked,
what to fix first, each episode's evidence beside its verdict, and the pictures: the file's
nearest frame beside TVDB's still. An episode's cell gives its name in the library, its file's name, and, when a title card was read, the name the card gives where it isn't the library's: a near miss ("Barbecue" for "Barbeque"), or another episode's. Why a file's keyframes, audio or title card couldn't be read is in `docker logs reefarr-episodemgr`, not on the page. [The web UI](web-ui.md#episode-verification) has the rest.

Nothing on either page changes the library until **Reimport Selected** or **Remove Subtitles**
is pressed, and those go through Sonarr ([Reimport](#reimport)) and Bazarr
([Remove Subtitles](#remove-subtitles)).

## A real season

Run against Sonarr, a library mounted read-only and the speech-to-text service: Seinfeld season 3 (23 episodes in 22 files, 1080p, a subtitle file beside each).

| Verdict | Episodes |
|---|---|
| matches | 19: 2 by the still alone, 5 by the still and the audio, 11 by the audio, 1 (3x10) by its subtitle file alone |
| its subtitles are the next episode's | 4: 3x19 to 3x22 |
| can't tell | 0 |
| wrong | 0 |

Every verdict is the one `tests/test_verify_seinfeld.py` gets from the trial's scores. It took
24 minutes: the stills 7 s, the keyframes about 8.5 s a file (3 minutes), the subtitle files 4 s,
speech-to-text for 18 files about 65 s each including cutting the audio (20 minutes), and the
verdicts and their pictures 8 s.
