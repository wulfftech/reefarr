# The quality fallback

The other gap. This one isn't about shows nobody uploads; it's about shows everybody uploads in
the wrong codec.

It's for a Sonarr with a release profile that requires `x265` or `HEVC` in every release name.
That's a hard gate, and there's no clock on it. If nobody re-encodes an episode, Sonarr never
grabs it at all, however many perfectly good x264 releases are sitting there, for however long.
 Sonarr has no "after a few days, take something else" (not v4, not the
v5 beta), and a delay profile can't say it either, because the release profile throws the x264
out before any delay is weighed.

So once a day the fallback asks Sonarr which monitored episodes are missing, keeps the ones that
aired between `grace_days` and `window_days` ago, and runs Sonarr's own interactive search for
each one, the one behind the person icon in Sonarr's UI. Then:

- A release Sonarr would take is grabbed. Sonarr's own search just never got round to it.
- Failing that, a release is grabbed only when the **only** thing Sonarr held against it is the
  x265 term. Size limits, language, minimum seeders, the blocklist and the quality profile all
  still apply, because Sonarr already applied them and said so in the same answer.
- Best is quality, then custom-format score, then seeders, in that order.
- Never a season pack, never a two-parter, never another episode's release. Importing a pack
  writes over every episode in it, some of which are probably x265 already, and Sonarr's import
  doesn't look at the release profile.

Then Sonarr does the rest. The quality profiles score x265 above x264 and put the cutoff there,
so when an x265 turns up later Sonarr swaps it in on its own, and the fallback follows each grab
far enough to say so: downloading, imported, replaced by an x265.

Two things had to change in Sonarr for that swap to happen, and neither is this repo's: each
x265 profile's `cutoffFormatScore` went to 100, and HDTV-1080p went into the same group as the
WEB 1080p qualities. The second one is the sneaky one. Some groups' x265
re-encodes get parsed as HDTV-1080p, and Sonarr weighs quality before custom-format score, so a
WEB-DL x264 outranked the x265 and the upgrade never happened. In one group they're equal, and the
score decides.

It leaves alone:

- **Anything older than `window_days`** (60). A Sonarr can be missing thousands of
  episodes that aired years ago. A fallback that swept those would be a library-wide re-grab
  nobody asked for.
- **Series on `skip_profiles`**, Streaming Rip by default: those are this repo's other job, and no
  release is better than the broadcaster's.
- **Anything already downloading.**
- **Anything past `max_grabs`** (25) in one run. The rest wait for tomorrow.

One search asks every indexer and takes about a minute, so a run is about a minute an episode.
That's why it's a container of its own, `reefarr-fallback`, and not part of the fetch loop:
the loop exits once a day to pick up a new yt-dlp, which would cut a run off half way. Same image,
command `fallback`, no staging mount (everything it grabs goes through Sonarr's download client)
and no port.

```yaml
fallback:
  enabled: true
  grace_days: 3        # 0 to 365: how long an x265 gets
  window_days: 60      # 1 to 3650, and more than grace_days
  run_at: "03:30"      # local time, the container's TZ
  max_grabs: 25        # 1 to 200 a run
  skip_profiles: [Streaming Rip]
```

It ships off, and only a YAML `true` turns it on. Everything but `skip_profiles` is also on the
Settings page. `run_at` is a time of day however YAML hands it over: PyYAML reads an unquoted
`23:59` as the number 1439 (YAML 1.1's base-60 integers, which nobody has ever wanted), and that
reads back as 23:59. The container reads `config.yml` again once a minute, so a change lands
without a restart; a run already going finishes on what it started with.

**Quality fallback** (`/fallback`) is its page: what it's doing now and when it runs next, a Run
now button, the last run's numbers, every grab and where it's got to, what it searched for and
couldn't grab and why, what's still inside its grace period and when it may fall back, and the
last few things it said. While a run is going the page reloads itself every 30 seconds. It reads
two files and asks Sonarr nothing, so it draws with Sonarr down.

What it remembers is `.fallback.json` beside `config.yml`, written by the fallback container
alone and read like every other state file here (see [state files](state-files.md)). Run now
leaves `.fallback-asks.json` for the container, which looks every few seconds. A Run now
pressed while it's switched off isn't left at all, and one the container finds while it's off is
cleared rather than saved up for later. The container writes its file at least once a minute
whatever it's doing, so a page showing a file more than a quarter of an hour old says the
container isn't answering.

`reefarr fallback --once` runs one pass now, whatever `enabled` says, and `--dry-run` (or
config.yml's own `dry_run: true`) grabs nothing and says what it would have. A one-shot writes
the same file the container does, and the container's next write puts back what it remembers, so
with the container running, Run now is the better button.

## Magnets that never get their metadata

A magnet link is just a hash until some peer hands over the torrent's metadata. If no peer ever
does, qBittorrent sits on it at "downloading metadata" (`metaDL`) for good, and Sonarr shows it
as queued and waits with it. They can sit there for
weeks, grabbed by Sonarr's own searches. Those episodes are never going to arrive,
and nothing will ever look for them again, because Sonarr thinks they are downloading.

With `clear_metadata_stalls` on, the fallback container looks at Sonarr's queue every five
minutes, between runs and whether or not the fallback itself is enabled. A download that has
sat at "downloading metadata" for `metadata_minutes` (30) since it was first seen there is:

1. removed from qBittorrent and put on Sonarr's blocklist, in one call (the queue's Remove with
   both boxes ticked), so the dead magnet is never grabbed again;
2. searched for again: one EpisodeSearch for all of its episodes, so Sonarr grabs some other
   release by its own rules.

It's found by what Sonarr's queue says, not by asking qBittorrent: status `queued` (or `warning`)
with Sonarr's own words, "qBittorrent is downloading metadata" (or, with DHT off, "cannot resolve
magnet link"). That wording is matched exactly. If a later Sonarr rewords it, this finds nothing,
which is the right way for something that removes downloads to fail. It clears whatever Sonarr
grabbed, not only the fallback's own grabs: a magnet with no peers is just as stuck whoever sent
it. A season pack is one download, removed once, and all its episodes are searched for. It
leaves alone torrents that have their metadata and simply no seeds, torrents qBittorrent says
have lost their files, and any row with no grab time or no episode.

The time runs from the first look that found it there, not from the grab: a torrent that waited its
turn in qBittorrent has had no time to find a peer. It is kept in `.fallback.json`
(`metadata_watch`), so a restart doesn't reset it.

**An episode has two releases removed, and then none until a week after the first.** With the VPN or
DHT down no magnet gets its metadata, and every search would only find the next good release to
blocklist. A pack counts for each of its episodes. The one left there is said once in the log. The
counts are `metadata_episodes` in the same file.

The search is ours, not Sonarr's own search after a failed download: the removal passes
`skipRedownload`, because Sonarr's search waits on a setting (Redownload Failed) this can't see.
For an episode only the fallback would take an x264 of, Sonarr's search finds nothing. The next
nightly run picks that episode up again, without the dead release.

```yaml
fallback:
  clear_metadata_stalls: true
  metadata_minutes: 30     # 10 to 10080 (a week)
```

Neither is on the Settings page, and saving the page leaves both where config.yml put them. With
`dry_run` on it removes nothing, and says once per download what it would have removed. It
doesn't look while a run is going, and a run takes most of an hour, so a magnet grabbed during
one is cleared when the run ends. Each removal goes in the log on the Quality fallback page and
in `docker logs reefarr-fallback`, for example *Salt & Pepper: Quiz Night S09E06: removed
Salt.and.Pepper.Quiz.Night.S09E06.1080p.x265-GRPTWO, stuck downloading metadata for 39 days;
blocklisted, searching again*. The page also lists each one under **Cleared downloads**,
with how long it sat, and its Settings table says when the queue was last looked at. A removal
Sonarr refuses is said once and tried again next time; Sonarr not answering is said once until it
answers again.

## Downloads stalled with no progress

The other way a torrent dies: it has its metadata and nobody to fetch the rest from, and
qBittorrent calls it stalled. Some never start, some get 98% of the way and wait for one piece
that never comes. That would only be a slow download, except that while it sits in Sonarr's queue
it locks the episode out. Every other release of it comes back from Sonarr's search turned down
with "Release in queue already meets cutoff", so Sonarr's RSS, its searches and the fallback all
leave the episode alone, for good. In practice most stalled downloads have a
release Sonarr would take right then, if it weren't for the queue.

With `clear_stalled_downloads` on, the same five-minute look at the queue also times each
stalled download (Sonarr's "The download is stalled with no connections", matched exactly as the
metadata message is). It notes how much is left to download, and when that number last went
down. Seen for the first time, a download is timed from then, because nothing says how long it
really sat. Once one has gone `stalled_hours` (48) without progress:

1. Sonarr's interactive search for its episode. What counts as a replacement is a release of that
   episode alone, not the stalled release itself (by name, or by hash from another indexer), that
   Sonarr turned down for nothing but its queue: every rejection starts "Release in queue".
   Seeders, size, the x265 term and the blocklist all still rule a release out, so a stalled x265
   is never swapped for something Sonarr wouldn't have grabbed.
2. A replacement found: the best of them is grabbed, in Sonarr's own order (quality, then
   custom-format score, then seeders), by its guid, as the fallback grabs an x264. Only then is the
   stalled one removed and blocklisted. No EpisodeSearch: left to pick,
   Sonarr often takes the release just removed, listed by another indexer.
3. None found, or a grab Sonarr won't take: it stays, because a stalled download is still the only
   chance at that episode, and it is looked at again a day later.

A stalled download with a healthy download of its episode beside it in the queue (one with no
error and nothing Sonarr is warning about) has already been replaced, by hand or by a grab whose
removal of the stalled one failed. It is removed and blocklisted, and nothing grabbed.

Running it showed what "another release" has to mean. Some replacements came back as the very same
torrent, and downloads nearly done were thrown away for releases that never downloaded.
Sonarr's search results seldom carry a torrent hash and its blocklist never does, so the same torrent listed by another indexer as "Salt and Pepper Quiz Night
S09E05 1080p x265 GRPTWO" counted as an alternative to "Salt.and.Pepper.Quiz.Night.S09E05.1080p.x265-GRPTWO",
and Sonarr grabbed it the moment the first was blocklisted. And the public indexers' seeder counts
are fiction. So:

- **The same name is the same release**, case, punctuation and `[tracker]` tags aside. A
  replacement has to differ from the stalled download and from every name on Sonarr's blocklist
  for that episode, from any indexer. The blocklist is read once a check, and a check that can't
  read it replaces nothing. A stalled download named only by its hash (a magnet that got stuck
  before its name arrived) is left alone, since there's nothing to tell it apart by.
- **90% done or more is left to finish.**
- **Two replacements of an episode with nothing imported since the first, and it's left alone.**
  The count is kept per episode in `.fallback.json` (`stall_episodes`); at two, Sonarr's history
  is asked for an import of the episode since the first replacement, and one found starts the count
  again.

Each of those is said once a day in the log, like a download with no replacement. At most five
searches a check, each taking a few seconds to a minute; the rest wait for the next check. Single-episode downloads only: a stalled pack is left alone, since finding something to
replace a pack is a different search. Any progress restarts the clock, and so does a download
leaving the stalled state, so a torrent that's crawling is never touched. The clocks are kept in
`.fallback.json` (`stall_watch`), so a restart doesn't reset them.

```yaml
fallback:
  clear_stalled_downloads: true
  stalled_hours: 48        # 6 to 720 (a month)
```

Its own switch again, off by default, config.yml only, and independent of the other two. With
`dry_run` on it searches and says what it would grab and remove. Each replacement goes into the
log and under **Cleared downloads**, for example *Salt & Pepper: Quiz Night S09E05: removed
Salt.and.Pepper.Quiz.Night.S09E05.1080p.x265-GRPTWO, stalled 3 days with no progress at 0%;
1 other release, best 17 seeders; blocklisted, grabbed Salt and Pepper Quiz Night S09E05 720p x265
GRPTHREE (17 seeders)*. One left alone says so once a day: *left alone, stalled 2 days with no
progress at 40%: Sonarr has no other release of it that it would take*.

## Torrents left behind in a qBittorrent category

The two checks above work through Sonarr's queue, so they see only what Sonarr grabbed. A
program that hands qBittorrent torrents of its own leaves nothing there. ReadMeABook, for one, adds torrents in the category `readmeabook` with no share limit and removes one only
once Audiobookshelf has matched the book, so a book that never matches seeds for good and the
disk slowly fills.

```yaml
leftover_torrents:
  enabled: true
  qbittorrent_url: http://qbittorrent:8080
  category: readmeabook
  hours: 24              # 1 to 8760 (a year)
```

Off by default and `config.yml` only, a block of its own: it works whatever `fallback:` says. The
`reefarr-fallback` container asks qBittorrent for that category every five minutes (except during
a run) and keeps what has been there too long, as two separate lists:

- **Finished, still there**: finished `hours` or longer ago. Aged from when it finished, so a
  slow download that has just arrived isn't listed. A finished torrent qBittorrent gives no
  finish time for is aged from when it was added. Finished is what qBittorrent's state says or
  its progress: one being rechecked is still finished.
- **Added, not finished**: added `hours` or longer ago and not done, a magnet that never got its
  metadata among them.

It only reads. The one request is `GET /api/v2/torrents/info?category=…`; nothing is removed,
paused, recategorised or changed, with `dry_run` or without. What to do about a torrent is yours,
in qBittorrent or in the program that added it. The category is matched exactly, subcategories
not included.

No login is sent: qBittorrent has to let the container in without one, as its subnet whitelist
can for the arr stack's network. An address with a login in it is refused, and
the address is shown on no page and written to no log.

Where it shows:

- **Tracked series**, the landing page, has a note while anything is listed, with a count of each
  kind and a link. It also says when somebody has to act on the check itself: the last look
  failed, or the container has stopped. A category not looked at for hours gets no note, because
  nothing is looked at while a run is going; the Quality fallback page says when the last look was.
- **Quality fallback** has **Left-behind torrents**: both lists, longest left first, with size and
  qBittorrent's own state word. The file keeps the 200 longest left and the page says how many
  more there are.
- The log on that page and `docker logs reefarr-fallback` name each torrent once as it joins a
  list (past the 200 the file keeps, only the counts change; and of many at once, ten are named
  and the rest counted), for example *left behind in readmeabook: Dune, finished over 24 hours ago and still
  there*.

Nothing is sent to the [notification webhook](notifications.md).

A look that fails (qBittorrent down, a 403 because the container isn't whitelisted, something else
answering at the address) never reads as an empty category: the last list stays, dated, with the
failure beside it. An entry in the answer that can't be read is counted and said.

## The Streaming Rip profile

Streaming-sourced shows need their own quality profile, and not for the reason you'd guess.

A 720p iview rip lands below the cutoff on a normal profile. Sonarr sees "below cutoff,
upgrades allowed" and dutifully searches every indexer you own for a 1080p WEB-DL of an ABC
panel show, every cycle, until the heat death of the universe. It will not find one. It was
never going to find one. It'll keep looking.

`reefarr profile` creates a profile that accepts anything from SDTV to 2160p, pins the
cutoff at the floor, and turns upgrades **off**. Whatever the broadcaster handed you is, by
definition, the best copy that exists. There is no better release. Stop looking.

Then set your streaming-only series to it. That part is manual, because silently
reassigning quality profiles across somebody's library is how you get pushed down the stairs.
