# Scanning (Manage shows)

The opposite question to `discover`: not "which of Sonarr's series have nowhere to fetch from",
but "what does iview carry that Sonarr has never heard of". `reefarr scan`, **Manage shows**
(`/manage`) in the web UI, and once a week from the fetch loop. A weekly scan that doesn't finish — Sonarr not
answering, a scan that falls over, a state file it can't save — is tried again a day later, not
every cycle.

The scan is stored in `/config/.manage.json`, and the pages read it as a file somebody may have
edited by hand: what isn't what a scan writes is left out rather than trusted, and the rest of the
page still draws. A name that isn't text (a TVDB title of `5` or `["x"]`) is no name — the row is
drawn as one with no TVDB title, and not flagged as a different name — and a name longer than 300
characters is cut, as is each line of the "wired up by the last scans" log. A row whose key or
platform is longer than 200 characters (or whose TVDB id is text that long) is no row, and is left
out, not cut: a key cut short is another row's key. A row's link to its catalogue page is kept only
if it is an `http://` or `https://` address (a `javascript:` or `data:` one is not drawn as a link,
which the page's lack of a login would otherwise make a way to run a script), and the Missing and
Cutoff Unmet counts only if they are whole numbers. A season padded out to a wall of spaces is
the number it spells, and one that is a wall of anything else, or a number past a million, is drawn
as `?`. A row left with no name and no address at all is still drawn, under its key and as text, so
the Add button beside it can be told from the next. A lone surrogate half (JSON's `\ud800` escape,
which Python decodes and can never send) reads as U+FFFD, however deeply the value that holds it is
nested. A value the JSON reader can't take at all doesn't make the file unreadable, which would
read as never scanned and lose `known`, `added` and `resolved` at the next scan: one nested past
what it decodes is cut where it goes too deep (past 32 levels, eight times what a scan writes, and
the same cut where the reader took a value that the writer can't write back), an integer of more
than 4,300 digits is no number, and a tab, newline or NUL typed into a string as it is (JSON says
to escape them, and the next scan does) is a character in it. A `last_scan` that isn't text but
says something (`5`, `[1]`, `true`, `NaN`) is a scan at a time nobody can read: the page draws
everything the file holds, the scan is due, and what it finds new is still reported. One that says
nothing (`null`, `0`, `false`, `[]`, `{}`) is no last scan, which is how a file without one
reads: the page draws its empty state, and the next scan is a first scan, which reports
nothing as new. Either is one line in the log. A cached answer with a field that isn't what a scan
writes (a TVDB id that is a list) is asked about again by the next scan, and the rest of the cache
is kept. So is one read off a title that carries a field a scan never puts there (a `platform`, a
`key`, a `for_tvdb_id`): what a row is filed under, and which series a source is written for, is
never the cache's to say. None of it is a 500; the next weekly scan writes the file afresh. A row
left out is said once in the log, as a count per group and reason (`absent: 2 not addressable`, `arrivals: 1 not a
mapping`) and never as what the row held, so a key with a stray trailing space is not a row that
vanishes without a word. Once per state of the file: a page that refreshes reads the same file and
stays quiet, and it says so again only when the file changes.

It works out **arrivals** — in the catalogue now, absent at the last scan, not in Sonarr —
because the full diff is 800-odd rows against a library of a few hundred series and nobody reads that. They
are the rows the page puts first, each marked *New*. The full diff is still kept and `scan --all`
still prints it; it just isn't on the page at all any more — see [the web UI](web-ui.md). The first
scan has nothing to compare against, so it reports no arrivals at all (a dash on the page), rather than
calling 1600 shows "new" at exactly the moment you're deciding whether to trust it.

That is per *platform*, not per scan. Adding one to `manage.platforms` is a first scan for that
platform however many have gone before, so its whole catalogue is listed but none of it is an
arrival — a catalogue is not one week's news, and the page would otherwise lead with a few
hundred rows claiming to be this week's.

`manage.platforms` says which catalogues a scan walks: `iview`, the default, `curiositystream`, and
`tenplay`, 10's own shows index (about 80 requests a scan, no login: it pages twelve at a time and
by the ids it has handed over, so it is read A to Z as far as an address can carry, and Z to A
until the two meet; 955 shows on 2026-11-04).
It has to be a list of names. `platforms: iview` (a string, which reads as its letters) and a list with a blank entry, a number or a mapping in it are refused when
`config.yml` loads, and padding round a name is stripped. An empty list reads as `[iview]`;
`manage.enabled: false` is how the scan is turned off. A name with no catalogue is skipped, with a
warning.

With `manage.read_seasons` on (see below) there's one more exception. A *(Season N)* collection
whose name, season off, is a series Sonarr has is taken for a new season of a show you already
have, which isn't news, so it isn't an arrival. That's decided on the name, before the lookup, so
it holds even when the lookup then lands on some other show Sonarr doesn't have: that row is on
the Add list like any other, but carries no *New* mark, and isn't counted in **New since last
scan**.

The iview catalogue comes from `sitemap.xml`, which is one request for all ~1600 shows. The
category endpoints were the obvious thing to use and are useless for this — they return curated
rails, 105 distinct shows across all eighteen of them, and there is no A-Z endpoint. What the
sitemap doesn't carry is titles, only slugs, so a catalogue entry's title is derived from its
slug and is good enough to compare but not to act on.

CuriosityStream is the other shape entirely: no sitemap, a dozen rows per page, and ~120 requests
over two minutes for 385 series and collections. It hands over real titles, though, so nothing
further has to be fetched before one can be looked up. Two things about it
were wrong for as long as the code existed. Its response envelope states
`total_pages`, and the walk used to ignore it and stop when a page contributed no new ids —
which is a normal event mid-walk, because pages come back partly empty (the API claims 1412 rows
and serves 359). That stopped at page 13 of 118 and reported 30 shows of 385. And the 30 was read
as an auth problem — the code claimed a login was the difference between a sample and the real
library. It isn't: a full walk signed in and signed out returns the same ids, measured. The login
is needed to *download*, which is a different half of the same service.

A walk of 120 requests has 120 chances to fail, and a half-finished one is indistinguishable from a
service that dropped half its shows. So it returns nothing rather than what it managed: a scan
writes down the keys a catalogue gave it as this week's baseline, and half a catalogue means the
other half reads as newly arrived next week. Losing a week of CuriosityStream rows is the cheaper
mistake. iview can't do this — one request either works or it doesn't. A page that isn't JSON, or is
JSON of the wrong shape, is one of those failures: the log names the page, and the walk ends
incomplete.

Its keys are also numbers rather than names, which matters once anything compares a catalogue key
to Sonarr's `titleSlug`: CuriosityStream's series `24` matched Sonarr's *24* and quietly dropped a
real show off the worklist. A catalogue now says whether its keys are slugs at all, and only
iview's are.

**Half of iview is not television.** `type` on the show endpoint says `series` or `feature`, and
across a 200-show sample 45% were features — iview files *The Firm* under `/show/` exactly as it
files *Poldark*. A film is not a near-miss to be matched harder at; it's the wrong library, so
a scan names it as one, never looks it up, and counts it separately instead of padding a list of
"missing" television with 700 rows nothing could ever do anything with.

So a scan resolves each row as well as listing it: what the platform says it is, what the platform
actually calls it, and which single TVDB series that maps to. The real title matters more than it
looks — iview's slugs drop apostrophes and a leading "The", so `secret-river` is *The* Secret River
and only matches once asked. Over a sample of 40 that lifted single exact matches from 15 to 19,
for one request each. Resolutions are cached permanently, because a film does not become a series;
a scan is bounded two ways — `manage.resolve_budget` shows (250) and `manage.resolve_seconds` (300)
— and the clock is the one that binds. A TVDB lookup through Sonarr's skyhook proxy measured 3.3s
on average, so 250 of them is fourteen minutes, and this scan rides the same loop that answers
"Run now"; a count is a poor stand-in for "how long will this block everything else".
`scan --resolve-all` lifts both, and iview's first full sweep is about 55 minutes — after that
only genuinely new shows cost anything.

Where two TVDB entries share a title exactly, the platform's own network breaks the tie — *The
Moodys* is both an ABC show and a FOX one, and this is iview. It stays weak: iview
carries a great deal of imported British television, so a tie between two BBC One entries
(Poldark 1975 and Poldark 2015) has no ABC candidate and must stay a tie. The tiebreak only ever
chooses among names that already matched exactly; it never widens the net.

**A season in the title.** 61 of CuriosityStream's collections (measured, of the 378 rows a scan
keeps) are called things
like *Deadly Science (Season 2)*: one season of a show, with the season written into the name
because the API has nowhere else to put it. TVDB has no series called "Deadly Science (Season 2)",
so every one of them sat in "pick one by hand" for good, while the publisher had written down in
plain English the one fact a collection otherwise never gives you. `manage.read_seasons: true` reads
it. The lookup asks for *Deadly Science*, and the `sources:` entry a button writes says
`season: 2`, so "Episode 3" lands as S02E03. It's off by default, and it only reads what a scan
walks, so it does nothing until `manage.platforms` has `curiositystream` in it. The example config
ships with `[iview]`.

To see what it would do before you switch it on, `tools/probe_cs_seasons.py` runs against your own
stored scan and writes nothing: which titles it reads, which trailing brackets it leaves alone,
and, one TVDB lookup each through Sonarr, what each read title would resolve to, printed beside
TVDB's season list so you can see whether CuriosityStream's *Season 2* is TVDB's. `--offline`
skips the lookups. Its docstring has the `docker exec` lines for piping it into the container.

Run against one real scan, it read all 61 and resolved 31 of them, where
the old behaviour resolved none — and collapsed those 31 to 15 offers, because one offer per series
is all a page needs when a show ships five seasons as five collections. The 30 it still refuses are
the point of the bar: *Butterfly Effect* is two different TVDB series, *Tech Toys* isn't TVDB's
*Tech Toys 360*, and *Naked Speed (Season 5)* resolves to a series TVDB says has one season. The
only spelling it left alone was one *(Seasons 2)*, plural.

It's only believed if TVDB's *Deadly Science* actually has a season 2, per Sonarr's own lookup,
and only offered as a source if the series in your Sonarr has one too. That's not much of a bar —
season 1 of nearly anything exists, so for a *(Season 1)* it proves nothing at all — and the
stakes are not small: a collection attached to the wrong series with a season on it doesn't
quietly match nothing, it claims every one of its episodes by number, and the next run imports
somebody else's show. So the season never breaks a tie. Two TVDB entries called *Deadly Science*
are settled exactly as before: the network tiebreak above picks one if exactly one is
CuriosityStream's own, otherwise it's a tie whichever of them has the season, and whatever comes
out of that still has to have it. The season is shown before anything gets pressed: beside an
**Add to Sonarr** button, and on the **Fetch season 2** buttons for a series Sonarr already has.
After an add, the banner says which season it wrote. Pressing is the only way one gets written:
`auto_source` never writes a season it read off a title. Everything else it writes resolved on its
own to one series Sonarr has, and a season adds a claim nothing here checks. Its only bar is
TVDB's series having that season, which a *(Season 1)* meets whatever show it is, and nothing
compares CuriosityStream's numbering with TVDB's. The one check that comes later is the matcher's
title check (see [matching](matching.md)), which only helps where the collection's
titles are TVDB's, and a collection of some other show has none. So these wait on the page for a
person, however long `auto_source` has been on.

One form only: `(Season 2)`, one space before it, at the very end, from 1 up to four digits (TVDB
numbers some shows by year). `(Series 2)`, `(Seasons 1-3)`, `(Season 2) (AU)` and a loose
`Season 2` are looked up exactly as written, same as ever. It's CuriosityStream only, because
that's the one source whose entry takes a `season:`.

Two collections of one show are one series, so it's offered once, from the lowest season. Once
anything fetches that series from CuriosityStream, no other collection of it is offered, and the
next season goes in by hand on the series form. Switching this on asks TVDB about those titles
once more, once each — they were cached as misses, and a miss normally waits 60 days — within
each scan's lookup budget, behind whatever else is waiting, so it can take a few scans, and until
a title's turn comes it counts as not looked up yet; `scan --resolve-all` does them now.
Switching it off again doesn't forget the answers. It just stops believing them, on the pages
straight away and in the stored scan at the next one, so nothing it read gets offered or written
while it's off. Rolling back to a build from before this is safe for the same reason: the answers
sit in the cache where an older build doesn't look, so to it they're titles it can't read, which
is all they ever were. The stored scan is another matter — an older build's pages would offer its
rows as plain CuriosityStream sources until the next scan rebuilt it — so switch reading off and
let one scan run before you roll back.

**Matching is strict.** Slug against Sonarr's own `titleSlug`, or an exact title once
case, punctuation and a trailing year are gone. There's no fuzzy pass, because a fuzzy pass over
a whole library is spectacularly wrong: it claimed 723 matches out of 755, and the ones checked
included "ABC News at Noon" → "The O.C." and "ABC Kids Live Stream" → "M.A.S.K.". (That was a
real bug in `names_series`, not just here — one- and two-letter words were being substring-
matched, and "o" and "c" are substrings of nearly everything. Fixed.) Strict over-reports: a
show Sonarr has under a different name shows up as missing. That's a line to skim past. Generous
under-reports, which means hiding the show you were looking for.

**Adding a series is always a button.** A show is only offered if it resolved to exactly one
TVDB series, on its *real* title — fetched from the platform, not derived — through Sonarr's own
`/series/lookup` so no TVDB key is needed. A lookup for "Hard Quiz" that returns only "Hard Quiz
Kids" is a refusal. Films, ties, and rows never looked up are never offered at all. The button
needs `root_folder` and `quality_profile`, because nothing else says where a new series should
land. It needs a `config.yml` it can edit, too: one with a key written twice, or in a layout
ruamel can't add this series to as YAML (see [config.yml](config-yml.md#what-a-save-keeps)), is refused before
Sonarr hears about it, because the add can't be taken back and the `sources:` entry couldn't be
written after it. If writing that entry fails anyway, the banner names the entry, season and all,
and links the series form to put it on.

`reefarr scan` and the scan's log line count the same rows the page does. The *addable* in
"of the 12 not in Sonarr: 5 addable, …" is the length of **Add from sources** as of that scan,
worked out by the one function both of them ask, not by two copies of the rules that took turns
being wrong. A row that resolved to a series Sonarr already has isn't one, whatever the platform
called it — iview's `dr-who` is *Doctor Who*, and nothing in the slug says so — and neither is any
collection of a show but the one that's offered. Each of those is counted on its own beside it
(*turns out to be a series Sonarr already has*, *is another collection of a show offered once*), so
the line still adds up to the rows it's the breakdown of. The library it's checked against is the
one the scan asked Sonarr for. A scan that can't ask stops there and says so, so this number is
never taken without it. The page moves between scans and the printed number doesn't: add a show and
the page is one shorter until the next scan.

There was a setting that did this on a timer — `auto_add` — and it is gone. What it did in
practice was put a Channel 4 documentary about Tony Blair in a library off a weekly scan, because
it passed every test it had: new on iview that week, iview calls it a series, exactly one TVDB
entry is called that, Sonarr doesn't have it. Every one of those is a fact about iview. None of
them is an answer to whether anybody wanted the thing. A library is somebody's own statement of
what they want, and nothing here gets a vote on it. `auto_add` in a config file is now ignored,
with a warning.

A series added with its `sources:` entry (below) arrives **monitored**, because the fetch loop
skips anything Sonarr doesn't monitor: unmonitored, it would be "fetching from iview" and never
fetched. Its episodes follow `manage.monitor`, with the default `none` read as `all`; set `future`
or `firstSeason` to want fewer. Sonarr's own search for them stays off. A Sonarr with
RSS indexers and a download client attached will also grab a monitored series' new episodes
itself, as it does for every other series it monitors.

An add that writes no entry (a platform nothing here can fetch from) follows `manage.monitor` as it
is, so with `none` it arrives **unmonitored**: nothing here would fetch it, and monitoring it would
only hand it to Sonarr's indexers.

Adding a series from Manage shows puts it in Sonarr **and** writes its `sources:` entry, pointing at
the platform page the row came from. That is not the project guessing: the scan found this show by
walking iview's sitemap or CuriosityStream's series list, so the slug or the collection id *is* the
address an entry needs, and choosing the row already chose it. A Sonarr series on its own still
carries no address to derive, which is why `/discover` has a form at all — it just doesn't need
using for the ones a scan has already placed (see below).

## Somewhere to fetch what Sonarr already has

This is the half that runs by itself once `manage.auto_source` is on (it ships off), and its scope
is one sentence: **it only ever acts on series Sonarr already has.** A scan walks a whole catalogue, so it also passes everything in the library.
Where Sonarr has a series and nothing in `config.yml` fetches it from that platform, that's
somewhere to get something you've already said you want — and `manage.auto_source` will write the
`sources:` entry for it.

Two shapes, and the pages say them as different sentences:

- **A second source** for a series that already has one. Appended, never inserted: the runner walks
  a series' sources in order and each only looks at the episodes the ones before it missed, so the
  source you chose first keeps first refusal and the new one covers the gaps. That's what makes it
  redundancy rather than duplication — nothing downloads twice. It stops at four, which is what
  the series form can edit: a fifth would hand you a series the UI then refuses to save at all. A
  series already at four is simply not offered a fifth — no button, no scan, nothing to press that
  could only come back refused. Remove one in the series form and the offer comes back.
- **A first source** for a series Sonarr monitors and nothing here fetches. That is `/discover`'s
  question with the answer attached, so those rows get a button instead of a form. Unmonitored and
  untracked is left alone: Sonarr isn't looking for it either, so there's no gap to close.

A scan writes at most ten of these, whichever shape, and says in the log how many are left for the
next one. A season read off a title is never one of them (above).

**The bar here is the highest in the project**, and higher than for adding a series. A wrong add
puts a spurious series in Sonarr — visible, reversible, annoying. A wrong *source* points a series
you already care about at another show's episodes and imports them. So it needs the row to have
resolved independently, through the platform's own title and TVDB, to exactly one series, and
Sonarr to have that series. Where a name match also exists it has to agree. In practice that earns its keep twice over: iview's `would-i-lie-to-you` title-matches both the UK
show and the Australian one, and which one comes back is whichever Sonarr happens to list first.

Nothing is remembered about an offer. It's computed against Sonarr and `config.yml` each time
it's read, so writing the source is what makes the row disappear — and removing a source by hand
brings the offer back.

A write that would leave `config.yml` unloadable is refused and the scan goes on (see the ruamel
shape in [config.yml](config-yml.md#what-a-save-keeps)). Whether a whole series can be appended is a fact about the file,
so the first such refusal ends the new series for that scan. It warns, says by show name what was
refused, and writes nothing. Then it says once how many rows it left, and that `config.yml` needs a
hand edit. That refusal doesn't use up the ten a scan may write, and the sources for series the file
already fetches go on. A source append is refused only by a series whose own `sources:` list has that
shape. Each such row is tried and logged on its own, and counts toward the ten. The next scan asks
once more, a week on by default; nothing retries in between and nothing raises. What ends it is an
edit to `config.yml`.
