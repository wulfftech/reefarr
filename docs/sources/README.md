# Sources

A source is one address a series is fetched from. A series lists one or more, in order, and the
first to match an episode gets it.

| Type | Good for | Watch out for | More |
|---|---|---|---|
| `iview` | The default. ABC, no DRM on news and factual, no login. Dates and durations come off ABC's API, so matching costs no probes. | Keeps about a fortnight of a weekly show. Dates are publication dates. | [iview](iview.md) |
| `youtube` | Backfill and rescue. Years of archive, real episode titles. A playlist, a channel or a channel search. | Cookies, PO tokens, Made for Kids. Fuzzy matching exists because of YouTube. | [YouTube](youtube.md) |
| `curiositystream` | A paid subscription you already have. The listing is public; downloads use the login. | No air dates at all, and a collection rarely says its season. | [CuriosityStream](curiositystream.md) |
| `tenplay` | 10 (10.com.au), free with an account. The listing is public; downloads use the login. | Cartoons numbered by the half-hour, and every stream comes through an ad server. | [10](tenplay.md) |

Put `iview` first and `youtube` second. First source to match an episode wins, so the good one
goes at the top.

iview's `show:` is the slug, the part of the show's address after `/show/` (`planet-america`), and
CuriosityStream's `series:` is the id or any address with one in it. Anything else is refused on
the series form and never asked for, and the log says so without repeating it: a pasted address
can carry a query string, and a failed request's warning would have quoted it whole. iview's own
season links are checked the same way before they're followed. 10 already worked like this.

Each source is read `catalogue_limit` deep: 40, unless the source or the top of config.yml says
otherwise. That's the newest 40 on iview and on a channel's videos tab, the newest 40 on 10 (where a half-hour of segments
counts once for each segment), a playlist's first 40 in
the order its owner keeps it, and a channel search's first 40 as YouTube ranks them. On
CuriosityStream it's the first 40 episodes of the collection, by the number each states (or its
place in the collection), with or without a `season:`. An
episode past that reads `no source has it`, exactly like one nobody uploaded. The classic Mr Men
series read that on all 28 of its episodes for weeks: its source was the official channel at the
default 40, the channel lists its 215 videos newest first, and the classic episodes are the 126th
to the 215th, so not one of them was in the listing. Reading it to its end is half the fix. The
other half is in [matching](../matching.md): there every title carries `Mr Men, `, which
sinks each score under the bar, and the row suggests the `title_strip` that takes it out. So when
a listing comes back exactly as long as its `catalogue_limit`, that's said. The log warns, naming
the source by its `label` (its type when it has none), the limit, and the way out, and every
`no source has it` row of that series names the listing that stopped there and says to raise its
limit:

```
no source has it; playlist stopped at its catalogue_limit of 40 and may have more further in: raise it to look further
```

The row and the log name a source that way here and in a `title_strip` suggestion (see [matching](../matching.md)). Two
sources of a series that would read the same are numbered by their place in its `sources:`, as a
refusal of the file numbers them: a playlist and a channel added with no label are
`source 1 (youtube)` and `source 2 (youtube)`, and two CuriosityStream collections the scan added,
which it writes with no label, are numbered the same way. A label goes on one line, with control
characters dropped and anything past 80 characters cut, as a title does, and a label with nothing
left is no label.

"May", because a playlist of exactly 40 videos looks the same as a longer one cut at 40. The way
out is a bigger `catalogue_limit` on that source, with `catalogue_ttl_hours` so a deep listing
isn't read again every cycle; the channel search in `config.example.yml` is set up that way. The
series form's Save checks such a source only to its first 500 (see [save checks](../save-checks.md#a-saves-checks-run-in-a-child)), so a show further in than that is the fetch loop's to find, and the form can't show it
there. It's words only: what is listed, matched, cached and probed is the same either way. A
listing served from the catalogue cache counts too. It was read at the limit in force now, because a kept listing
is only reused by the settings it was made with (see [Keeping a listing](#keeping-a-listing)), so raising the
limit lists the source again on the next cycle. A YouTube listing drops what isn't a video (the
playlists a channel search mixes in) after yt-dlp has cut it, so it is counted before that: one
that stopped at its limit is said even when fewer videos came back, and a kept listing keeps
that count with it.

## Keeping a listing

A deep listing (a channel search with `catalogue_limit: 500`, say) is a long walk through the
channel, so a source can keep its listing and reuse it: `catalogue_ttl_hours`, on the source or at
the top level for every source, is how many hours a listing is reused before the source is listed
again. It ships at 0, which lists every cycle. Listings are kept in the catalogue cache
(`.catalogue-cache.json`), each entry under a series' `sources:` in a place of its own, so two
entries of one type keep one each, label or no label.

A kept listing is only reused by the settings it was made with: the address, `catalogue_limit`
(the source's own or the top level's), `title_strip` and `title_regex`, `season`, and the
`yt_dlp:` block, the source's own and its provider's. Change any of them, or the entry's label,
and the next cycle lists the source again, once. Changing `catalogue_ttl_hours` keeps the listing,
and so does changing `timeout`, which decides whether a listing comes back and not what is in it.
A listing kept by a version that didn't record its settings is listed again once, because nothing
says what it was made with.

Only a whole listing is kept, or used. iview and 10 list a show a season at a time (10 a long
carousel a page at a time too), and if one of those requests fails or comes back in a shape the
source can't read, the source lists nothing that cycle: no matching against the seasons that did
answer, and nothing kept. A listing short of a season would show that season's episodes as "no
source has it" for as long as it was kept, and the fuzzy pass could give one of them a video from
a season that did answer. The log says which season didn't list, and the next cycle tries again.
The series form's check says the same rather than that the show has no episodes.


## Provider settings

Three layers, and each exists because something real lives at exactly that scope:

| | where | what belongs there |
|---|---|---|
| global | top of config.yml | this box's manners — `max_per_run`, `yt_dlp.extra_opts` |
| provider | `providers:` | this service's limits and login — and, with the download queue on, its pace: `gap_minutes`, `max_concurrent` |
| source | one `sources:` entry | this one address |

`max_per_run` is what forced the middle one to exist. A single global budget is spent by
whichever series is processed first, so a run that finds thirty YouTube episodes never reaches
CuriosityStream at all — and the provider you most want to go easy on is the paid one with a
rate limit, which is precisely the one a global counter starves. Per provider, a run can be told
"twenty in total, and no more than three of them from CuriosityStream". A grab spends both
counters, and when one refuses, the `budget` line says which: `max_per_run=20 reached` and
`curiositystream: max_per_run=3 reached` are different problems with different fixes.

Setting a provider's `max_per_run` to 0 turns it off without editing every series that uses it.

With the download queue on, a scan doesn't download anything, so `max_per_run` stops counting
downloads and counts what one scan may *add* to the queue — same keys, same messages, and it's
still the brake on a scan that has just matched thirty wrong videos in a row. 0 still turns the
provider off, and now also holds whatever a scan or **Run now** had already queued from it, so
flipping it doesn't just stop new ones. A manual grab is a person and is never held by it. The two
keys that pace the queue live here too; see [the download queue](../download-queue.md).

## Sources that need a login

`curiositystream` and `tenplay` need one. Set it on the **Settings** page in the web UI, or in the
`.env` beside docker-compose.yml as `CURIOSITYSTREAM_USERNAME` / `CURIOSITYSTREAM_PASSWORD` and
`TENPLAY_USERNAME` / `TENPLAY_PASSWORD`, then `docker compose up -d` so both containers get it —
the environment wins, on the grounds that whoever owns the host beats whoever can reach an
unauthenticated LAN page.

Credentials never go in config.yml. They live in `credentials_file`
(`config/.credentials.json`), mode 0600, and nothing renders one back to a page: the settings
form can ask whether a login is set and for whom, and that is all it can ask. A source type that
needs a login isn't offered on the add form until one exists, because a series configured against
it would validate, save, and then fail every single download.


Adding another is a class with two methods and a line in the registry, and for one that logs in,
its sites' hosts in `downloads.provider_for`: the download child gives a login only to an address on
its type's site, so without them every download of it is refused. yt-dlp already ships
extractors for `SBS`, `7plus` and `9now.com.au` — though the commercial networks are
far more likely to be Widevine'd to the eyeballs, and yt-dlp refuses a stream like that outright
rather than handing over something to check. Nothing gets downloaded, which is the right answer,
and the run says it was DRM: the episode reads `failed`, `DRM protected`, and is left alone until
`probe_retry_days` comes round — see [save checks](../save-checks.md).
