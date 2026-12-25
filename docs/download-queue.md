# The download queue

Off by default. It exists for the one video that won't come down.

Mr Men S02E05, "Mr Uppity", is the worked example. Every other video on the official channel
downloads in seconds. That one upload starts fast, stalls on every attempt and never finishes, and
yt-dlp puts no deadline on a download. So a run that reached it sat there, and every show behind it
in the cycle sat there with it, for as long as it trickled. What fixed it in the end wasn't clever:
somebody found another upload of the same episode by hand. The queue does that for you. A download
gets a cap on how long it may take, and a video that blows through the cap twice is remembered, so
the next scan picks a different upload.

Turn it on with `queue: {enabled: true}` in config.yml, or the tick on the **Settings** page. The
fetch loop notices at the start of its next cycle.

## What changes when it's on

A scan still lists, probes, matches and parse-checks exactly as before. It just doesn't download
any more. A match goes into the queue, and the scan moves on. The fetch loop starts what's in the
queue, each download in a process of its own, and that process downloads the video, hands it to
Sonarr, waits to see it imported (the same import check as ever), and says how it went.

Sonarr is asked again when a download starts, rather than trusted from when it was queued. An
entry can wait hours behind its provider's gap, and if the episode got a file in the meantime, or
the series was unmonitored or taken out of config.yml, it's dropped as `refused` without a byte
fetched. A manual grab only needs its episode to still exist, same as it always did.

The loop looks at the queue between the steps of a cycle (before the scan, after it, after the
Manage shows scan and after the cutoff refresh) and every five seconds while it waits for the next
cycle. Never in the middle of a scan. A scan loads the staging ledger and
its caches once and writes them back whole at the end, and the queue writes the same ledger when
a download finishes. Kept apart in time, neither can write over the other, and nothing needs a
merge. The cost is that a start, or a kill, can wait for a scan to finish.

An episode already in the queue isn't matched again by a scan. It's reported from the queue
instead, `queued` ("in the download queue since 2h ago") or `downloading` ("downloading since 3h
ago (of 24h)"), and no probe is spent on it. A video downloading for one episode isn't matched to
another one meanwhile either: that would be two downloads writing one partial file.

## How many, and how often

`queue.limit` (5) is how many places there are, counting what's waiting and what's downloading.
One that has finished downloading and is being imported doesn't count. It isn't talking to the
provider any more, and Sonarr imports one file at a time, so five slow imports holding five places
would stall every download behind a queue that isn't even ours. A full queue takes nothing new: the
episode is `queue-full`, the scan spends no `max_per_run` on it, and the next scan tries again.

Downloads from one provider start a gap apart, measured **start to start**. Once the gap has
passed, the next one starts beside whatever is still going. Finish to start sounds politer and is
worse: one download trickling for a day would hold its whole provider for a day, which is the exact
thing this exists to stop. Unless `gap_minutes` says otherwise it's 10 minutes for YouTube, 5 for
iview, 30 for CuriosityStream, 15 for 10, and 10 for an address pasted from anywhere else. Those
are guesses. YouTube's rate limit is the only one anybody has measured. `max_concurrent` caps how
many of one provider's downloads run at once. CuriosityStream's and 10's are 1 unless you say
otherwise, because each is one account (and on 10 the two segments of a half-hour are one
video); for no cap there, `max_concurrent: 50`. A provider waiting out its gap never
holds up a different provider's download behind it.

Every start counts toward the gap, worked or not, because every one asked the provider for
something. The exceptions are the starts that asked it nothing: Sonarr said no, or Sonarr or
config.yml couldn't be read, which is tried again in five minutes.

Manual grabs start first, then **Run now**, then whatever a scan found, oldest first within each.
Two episodes queued from the same video never download at once; the second waits for the first.

Nothing new starts in a dry run, while staging has under 5 GiB free, or while `/config` can't be
written. That last one matters more than it looks. Nothing starts until the queue has written
down that it started, so an unwritable `/config` means no downloads at all, rather than the same
download every five seconds. What's already running carries on, and is still capped. For a dry
run and low disk, the Downloads list says why nothing's starting. An unwritable `/config` it
can't: the list is read from the file that can't be written, so it goes on showing entries
waiting with no reason given, and the loop's log is where it's said, once when it starts and
again when it clears.

## The cap

`queue.max_hours` (24) is how long a download may take, counted from when it first started. Time
spent waiting for its turn doesn't count. A download still going at the cap gets SIGTERM, and ten
seconds later SIGKILL, sent to its whole process group: yt-dlp, its fragment threads and its
ffmpeg. That's why each download is a process at all. A thread can't be stopped, and an abandoned
yt-dlp thread goes on writing the very partial files a retry would reuse.

Raise the cap and a running download is spared; lower it and one already past the new cap is
killed the next time the loop looks, which between cycles is within a few seconds of the save:
the loop reads config.yml again whenever it changes. If the loop itself is stuck — a probe that never returns will
do it — the download kills itself fifteen minutes past the cap, and that counts as a kill too. It
re-reads the cap from config.yml as it goes, so raising it spares that one as well.

Killed once, a download's partial files are deleted and it starts again from nothing, with a cap
of its own, keeping its place in the line. Killed twice, it's dropped, and that **video** is
skipped for `probe_retry_days` (7). The next scan picks a different upload of the episode if one
matches. If none does, the episode is `killed`: a problem row that names the video, says until
when, and says a paste on **Manual grab** will do. Only the killed download's own partial files are
deleted, found by exact name. Nothing finished is ever touched.

A download that fails the ordinary way isn't a kill. yt-dlp refusing it, no file at the end, a
crash, an out-of-memory kill before the cap: it's dropped as `failed`, its partial files are left
to age out, and nothing is skipped. The next scan queues it again and reports `failed` ("last try
failed 14:02: …; queued again"), so a download that fails every hour stays in the problem pile
instead of sitting in the waiting one looking like progress. That's the old once-a-cycle retry.
Ordinary failures end in seconds and are mostly a network blip, or an extractor the daily yt-dlp
refresh is about to fix. Skipping the video for a week would hide the fix, and a video that's
genuinely gone is already remembered by the probe cache.

The word is **killed**, never *stuck*. Stuck belongs to the notification, for a file Sonarr won't
take, and its advice is "remove it by hand". A Home Assistant automation listening for that has no
business going off over a slow upload.

Importing has a cap of its own, an hour, and hitting it isn't a kill. The download finished, so
the file is left in staging for the next sweep to hand over.

## Watching it, cancelling, and taking it back

The status strip says how many are downloading, with a meter only ever over a single download (a bar
over two unrelated downloads measures nothing), and, when nothing is downloading, when the next one
can start or why none can. **Manual grab** has a Downloads section: what's downloading, with "no
data for 4m" when bytes have stopped arriving but the process is still alive; what's next, and why
it hasn't started; what finished; and which videos are being skipped.

Anything still waiting can be cancelled there. A scan's match says **Skip this video**, because
that's what it does: the video isn't matched to that episode again for `probe_retry_days`, and a
different upload can be. Without the skip, the next scan would match the same video, queue it again,
and the button would have done nothing. A manual grab says **Drop it**: one paste, nothing to skip.
Its banner follows the file: "Dropped" only when the grab was still waiting and is gone, and
"Nothing to drop" when the fetch loop had already picked it up (a page left open across that moment)
or it was never queued. If the file it is queued in won't write, it says "Not dropped" as an error:
the grab is still waiting, and is fetched once the file can be written. A download that has already
started can't be stopped from the page. The cap is what stops one.

Every skipped video, killed twice or skipped by hand, has **Try it again**, which forgets the skip.

The page doesn't write the queue. It leaves the request in `.downloads-asks.json`, and the fetch
loop picks it up the next time it looks, within a few seconds when it's between cycles. That's the
third channel from the web UI to the loop, after **Run now** and a manual grab. The banner after a
press says what the files show, not what the button hoped.

## Switching it off

Unticked, new downloads go back to the old way from the next thing that downloads: the next cycle,
a **Run now** or a manual grab, whichever comes first. (Ticking it on waits for the start of the
next cycle, which is where the queue is set up.) Anything already
in the queue still runs, paced and capped, until the queue is empty — cancel what's waiting if you'd
rather it didn't. After that the loop is exactly what it was before any of this existed. Holding
the entries without starting them would strand them, and stopping the running ones would throw
away work nobody asked to lose. While it drains, a manual grab of an episode or a video the queue
still has is refused rather than downloaded twice side by side.

## Restarts, and the file

Every download dies with the container. When the loop comes back, anything that was downloading
goes back to waiting and picks up from its partial file, with its cap still counting from when it
first started. So a box that was off for longer than the cap kills those downloads when it's back.
One that was on its first attempt gets its one fresh retry; one that was already that retry is
dropped and its video skipped, the same as any second kill. Anything that got as far as a finished file is handed to the
staging sweep. No process id is written down anywhere, so a restart never signals a process it
didn't start itself.

`config/.downloads.json` is the queue: what's waiting and downloading, when each provider last
started one, the skipped videos and the last thirty results. The loop holds it in memory and writes
the whole thing through on every change, so **edit it only with the fetch loop stopped** — a change
made under a running one is written over at its next step. It's read as hostile every time, by the
loop and the page alike. A line that fails a check is dropped with a warning that names it (its
key, or for one of the results its place in the list). A file that was read but can't be used (not
JSON, not this file's shape or version, or over 2 MB) is copied to `.downloads.json.unreadable`
and the queue starts empty. One that can't even be opened (a directory, a link, no permission)
starts it empty too, but with nothing read there's nothing to copy, so keep your own copy before
editing it by hand. Beside it, `.downloads.d/` holds one small report per running download, and
`.downloads-asks.json` is the web UI's inbox.

No login is ever in any of them. A download's own process looks the login up for itself, from the
environment or the credential file, so a password is never in the queue file, a report, or a
process's command line. That holds for a manual grab of a 10 episode with
`manual_grab.tenplay_login` on as well: its entry has no source type and nothing else that says
"log in", and the download's process gives it the 10 login from its address and `config.yml` as it
starts (see [10](sources/tenplay.md#pasting-an-episode-on-manual-grab)).

A one-shot `reefarr run` beside the loop doesn't use the queue. It downloads inline, the way it
always did, but it leaves out episodes the queue already has, keeps its hands off the queue's
partial files, and never writes the queue file.

Memory is the other thing it costs. Each download is its own yt-dlp and ffmpeg, and the compose
file sets no memory limit. Up to `limit` of them from scans and **Run now** at once, plus every
manual grab, which goes past the limit because a person is waiting on it. A download that has
finished and is importing gives up its place but not its process. And while a switched-off queue
drains, a run downloads inline on top of whatever the queue still has going. So the bound is
`limit`, `max_concurrent` where a provider has one, and how many grabs you paste.
