# What a series save checks

## Does it actually play?

A listing proves the address is right. It proves nothing about whether yt-dlp can get a single
video out of it. ZeeKay validated as "ok, usable, 18 mentions" while every probe of every video
on it failed (SABR, see [YouTube](sources/youtube.md#per-source-yt-dlp-options)), and the add form had no way of knowing, because it never asked.

Set `validate_playability: true` and saving a series also probes its sources' videos. It asks
for metadata, not the video: nothing is kept, though yt-dlp may pull a few seconds of a stream to
test a format first, exactly as it does for the runner's own probe. It picks one the runner would
actually go for: on a channel, a video whose title names the series; otherwise the top of the
listing, in whatever order that source lists. That's newest first for iview and a channel.
CuriosityStream's API carries no dates at all, so there it's episode order with a `season:` set
and media id without one, which is nobody's idea of newest. Never a clip while anything longer is
listed, because a free trailer playing fine says nothing about the episodes behind it. The floor
is the series' `min_duration`, or whatever that source's whole listing implies, or the runner's
600s default when it implies nothing. And never a premiere that hasn't aired, which a channel's
/videos lists first and nobody can play yet. If the first video won't play it tries a second, and
stops. **Two probes a save, tops**, across every source on the form, handed out in the order the
runner checks them, and counted as they're made, so a check that falls over halfway doesn't hand
the next source a fresh pair. A source that finds them already spent says "not checked" rather
than pretending. One that gets the last probe and spends it on a private video says
"inconclusive" and doesn't warn: with both probes the next video might have played, and where a
source sits on the form shouldn't decide whether it warns.

A source whose row already warns that its listing never names the series, or that its address is
some other show entirely, isn't probed at all. Another show's video playing says nothing about
this one, and it would burn the probes the next source needed. Nor is a source that needs a login
(CuriosityStream, 10) with none set: its row already says so, and that stops the form by itself, `validate_playability` or
not. A probe would only fail for a reason that has nothing to do with the videos.

The probe goes out exactly as the runner's would: the source's own `yt_dlp:` block, the
provider's, the login. Checking under anything else would be checking a different source, and the
whole ZeeKay problem was one player client. (The provider's block reaches the listing too.) What it doesn't carry is the global
`yt_dlp:` format and `extra_opts`, which only the download uses, so "plays" means yt-dlp found
formats for it. Same question the runner's probe asks, not a dress rehearsal of the download.

| Says | Means |
|---|---|
| **Plays** | yt-dlp found formats. If the first video failed and the second played, both are named: that's a dead video, not a dead source, and it doesn't stop the save. If the dead one was DRM'd, it says so, and episodes like it will be refused. |
| **Won't play** | Nothing it tried played, and yt-dlp's own reason is shown for each, minus its advice for a command line you aren't using. Usually a player client, a login, an old yt-dlp in the web image (see below), or an extractor that's broken this week. If the reasons are "Private video" and friends, it's the videos, so the form gives the reasons and no advice: if the address is right, save anyway. If it's YouTube rate-limiting the server, which the fetch loop shares, the form says to wait an hour. |
| **DRM-protected** | Episodes like that get refused. That's the design working. iview and CuriosityStream say DRM outright. YouTube mostly doesn't: yt-dlp drops the DRM'd formats, keeps the storyboard images, and then says "Requested format is not available", so a DRM'd YouTube video usually lands in Won't play instead. The runner's probe can't tell those apart either. There's no setting to try instead, on YouTube or anywhere else. |
| **Inconclusive** | The sources above it left one probe, and that video failed for reasons of its own. Says nothing about the source, and doesn't stop the save. |
| **Not checked** | The source was listed, but no video of it was probed to the end: the two probes went to the sources above it, or a probe fell over, which is a fault in Reefarr. Neither says anything about the source, and neither stops the save. This is the line under a source's row, not the row's own "not checked" or "could not be checked", which are about the whole check (see "A save's checks run in a child"). |

Won't play and DRM-protected stop the form the way any other warning does, and **Save anyway**
saves. Neither of them refuses a save.

The other three don't stop it, and the form is the only place any of these is shown. A save that
nothing stops goes straight through to the tracked-series page, so you only see Plays,
Inconclusive or Not checked when some other row stopped the form. That goes for a DRM'd video
beside one that played, too: nothing says so at save time unless something else warns. The run
doesn't download it either. A video yt-dlp calls DRM protected outright, the way iview and
CuriosityStream do, fails its probe, and the run says why: its episode reads `failed`,
`DRM protected` (and `DRM protected (cached)` on the runs after), and the log says
`DRM protected, refused` when the date pass is what probed it, then counts it in the scan's
`known-dead` line. It is kept out until `probe_retry_days` lets the probe be tried again, like
any other failed probe. Only the words differ: every other failed probe still reads `probe failed`
(a YouTube one goes on to say which player client was asked, see [YouTube](sources/youtube.md#per-source-yt-dlp-options)).
The date pass probes a video before it knows which episode it is, and one it refuses never gets
matched to any. On the runs after, while the failure is cached, a known-dead video whose title
is an episode's exact title (or whose hint is its number) is named on that episode's row instead of
`no source has it`: `its video <id> is known-dead until <the day it is retried>`, with the kept
reason after it where there is one. A video known-dead for a date alone isn't, since its date is
the one thing the probe would have told. Only
a DRM reason, and the fixed phrase of a "nothing usable came back" one (see [YouTube](sources/youtube.md#per-source-yt-dlp-options)), is kept in
`config/.probe-cache.json`; no other failure's text is written there.
A cache file from before the reason was kept keeps reading `probe failed` for those until the
entry expires. Only a video yt-dlp flags as maybe DRM'd gets as far as `rejected`, with `DRM`
as the reason. On YouTube yt-dlp mostly doesn't say DRM at all, so those still read as failures
of some other kind.

Off by default, because it costs a save a few seconds per source and puts more requests on
somebody else's servers. Each probe gets a 10-second socket timeout and none of yt-dlp's retries.
With them, yt-dlp tries a YouTube watch page and each player client's API call four times over,
so one stalled connection was a dozen timeouts a probe and a save could sit there for four
minutes, which is about when a browser gives up on the request. Without them, a probe whose every
read stalls is two timeouts on YouTube, about 20 seconds, whatever the player client: the watch
page, and then the API request yt-dlp makes for the page's data when the page didn't come, whose
failure ends the probe before any player client is asked. That was measured with yt-dlp 2026.08.19
through a local proxy that never answers. The runner keeps yt-dlp's timeout and its retries,
because nobody is waiting on it.

That bounds silence, not the probe. DNS resolution isn't covered, a server that trickles bytes
never goes silent, and a format yt-dlp wants to test first (flagged "maybe DRM", or HLS on a
YouTube video uploaded in the last two days) is one more read, into a temp file in the web
container's own temp directory, never `/config`. On a healthy network it's seconds. The hard cap
is the clock the whole check runs under (see "A save's checks run in a child", below). Two
probes that stall on every read take about 41 seconds, which only just fits. After a quick listing
the source still reads Won't play, a warning Save anyway passes, inside the 45; after a listing of
more than a few seconds it doesn't, and the source reads "could not be checked" and stops the save.
Measured on the same proxy: a check whose listing took 3.6 seconds answered Won't play at 44
seconds, and one whose listing took 5.4 was stopped at 45.

It never touches `probe_cache`. The fetch loop owns that file and writes it whole at the end of
every run, so a second writer in the web container would lose somebody's updates, and a failure
the runner cached a week ago isn't news about today.

One catch: this runs in the web container, whose yt-dlp is whatever the image was built with, and
nothing updates it. The fetch loop updates its own copy daily. When YouTube breaks something and
yt-dlp fixes it, this goes on saying "won't play" while the runner downloads happily, and on
YouTube that reads exactly like the SABR case. So the form says which yt-dlp it ran, and asks for a
newer one before it suggests `android`, which would pin a channel that downloads fine to 360p.

So update the container's own copy, which works on the published image and on one you build. It
lasts until the container is made again:

```bash
docker compose exec reefarr-web python -m pip install -U yt-dlp
docker compose restart reefarr-web
```

To keep it, on an image you build: `docker compose up -d --build` won't do. `requirements.txt` hasn't
changed, so the pip layer comes straight out of the build cache with the old yt-dlp still in it.
Build that image without the cache:

```bash
docker compose build --no-cache reefarr-web
docker compose up -d reefarr-web
```

## A save's checks run in a child

Everything Save checks, each source's listing and the probes above, runs in a child process:
`reefarr check-one`, which nobody types and which reads no config. The web process hands it the
source, the provider's `yt_dlp:` block and where the login file is (never the login), and reads
back the verdict as one line of JSON, which is all the child ever writes to its stdout. There is
one child a source, in the form's order, so a verdict is about the source whose child gave it.

The sources of one save get 45 seconds between them, not 45 each, so the page answers inside the
minute a reverse proxy gives it however many of them hang. A source's check is only started while
more than half of that is left, so one still going when the time runs out has had longer than all
the sources above it together. It is killed, its process group with it, and its source reads
"could not be checked". That stops the save, as a check that fell over does, with no
Save anyway, and so does a child that dies, that answers with something that isn't a verdict, or
that grows past 512 MiB ("that address sent more than a check will hold"): an address that never
finishes answering would do to the fetch loop, which has no such clock on its listing, what it did
here. The page says to save again, and if the same source stops it again, to look at its address.
A child that gave no answer counts as having made every probe it was given, so the next source
isn't handed a fresh pair.

A check that never started is a warning instead, and **Save anyway** saves its source unchecked:
one whose turn came with half the time or less left ("the sources above it used most of this
save's 45 seconds"), one that found every place taken ("other checks are already running", see
below), and one whose child couldn't be started. Nothing was asked of those addresses, so nothing
says they're wrong. Stopping the save there would guard against nothing, since anything that posts
the form can skip the checks the way Save anyway does, and it would make some saves impossible from
the form: sources that are slow but healthy (deep listings, probes) run out the same way on every
retry, and anything on the LAN can keep the places full. None of these rows names the address.
The lines the web process logs about them name the source's type and the address's host, with
anything in the host that doesn't print shown as `?`, and nothing more of it. The child's stderr
goes to the same log. A check that raises is logged there by the source's type and host and what it
raised, and a listing that fails (`could not list ...`, the fetch loop's line too) by the address's
scheme, host and path and yt-dlp's reason, with a `user:pass@`, a query and a fragment shown as
`<hidden>` in both, the way a failed probe's line is.

So "not checked" said three ways means three different things, and only one of them stops a save:

| Where, and what it says | What happened | The save |
|---|---|---|
| A source's row: "could not be checked" | Its check started and gave no verdict: killed when the save's 45 seconds ran out, past 512 MiB, or ended without one. Or the check raised, and the row says what was raised, with any login, query or fragment of the address in it shown as `<hidden>` | Refused. No Save anyway, nothing written. Save again, and if the same source stops it again, look at its address |
| A source's row: "not checked — ... wasn't started" | Its check never started: too little of the 45 was left, every place was taken, or the child couldn't be started | A warning. Save anyway saves the source unchecked |
| **Not checked** on the playback line under a source's row | The source was listed; its probes were spent by the sources above it, or one fell over (see "Does it actually play?") | Not stopped by it |

Why a child: listed in the web process, a YouTube source pointed at a host that answers 200 and then
streams without end grew it by hundreds of megabytes a second (9.7 GB in 16 seconds), and the save
never answered. Nothing caps the web container's memory, so the box's would go, and Sonarr with
it. A thread can't be stopped from outside and a child can, and a killed child gives back its
memory and its connection. It also ends itself past 512 MiB, where the container's `/proc` says
how big it is, and about ten seconds past its time if the web process that started it has gone.
While it runs it holds one of the grab page's four places (see [Manual grab](web-ui.md#manual-grab)),
because those bound what the web container's children can hold, whatever they're for. A source that
finds them all taken says other checks are running and to try again in a minute, and Save anyway
saves it without a check.

Why 45: a child costs about two seconds a source before the network matters, measured listing a
local page (half a second to import, the rest yt-dlp setting itself up). A listing is a page and
then a request for every thirty videos: a healthy YouTube channel lists about 46 videos a second
after about a second for its first page, measured on the workstation against a real channel (the box
hasn't been measured). Read 2000 or 2500 deep, one source was still listing when the 45 ran out, so
its save was refused, and every later save of that series checks it again. So the form lists a
source to its `catalogue_limit` or to 500 (`CHECK_DEPTH`, in `validate.py`), whichever is less.
The rate isn't steady: 1000 took 21, 22 and 32 seconds on three runs, and 32 leaves too little of
the 45 for the child's start and two probes, so 500, about 11 to 16 seconds at those runs' rates (500 itself wasn't timed), which also leaves room
for a second source. A row whose listing reached 500 says it read the first 500 of the
`catalogue_limit` the fetch loop reads, and the fetch loop still reads all of them. A probe is
seconds more. That's well inside 45 for a healthy save. A probe that stalls on every read is about
20 seconds, and two of those, about 41, fit only behind a listing of a few seconds.
