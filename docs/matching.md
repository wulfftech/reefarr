# Matching

Working out which video is which episode. Everything else is plumbing.

What an iview episode calls itself depends entirely on what kind of show
it is, and all three of these are live on ABC's API right now:

| Show | What iview calls the episode |
|---|---|
| Planet America | `Monday 31/8/2026` |
| The Inbestigators | `The Case of the Burgled Bags` |
| Gardening Australia | `Episode 36 Tomato Time, Native Christmas Trees` |

The shape of that string is the evidence, and it decides which key the show can be joined on.
Only the first has no title worth having - and that one is the broadcast date restated, which
is exactly why joining Planet America on the date works to the day.

| Key | Where it comes from | How much we trust it |
|---|---|---|
| **Air date** | A date-titled iview or 10 show, vs Sonarr's `airDate` (10's only on a day the show has to itself) | Completely. A broadcaster knows when it broadcast something. |
| **Episode hint** | The number iview prints (`Episode 36 …`) or bakes into its video IDs (`NC2607H`**023**`S00`) | A lot, and it's free - costs no extra request |
| **Exact title** | iview on anything scripted, or YouTube where a human typed the real name in | High, if it's unique in the listing |
| **Numbering** | A season *and* episode printed in a title that also names the show (`Adiboo Mission Earth S1 EP46 FULL EPISODE`), or CuriosityStream's `Episode 3` once the source's `season:` says which season, or 10's `S18 Ep. 60` (or the number in its address) for any show not in segments | Free, and only if one video in the listing claims that number, the title names the series, nothing else in the listing looks much more like the episode than the claimant does, and the claimant's own title doesn't name a different episode of the series. A stated one has no series name to pass, so CuriosityStream's is as good as whoever wrote the `season:`, and 10's is as good as 10's numbering is Sonarr's: a show in segments states none, and a date-titled one matches only where the number and the date both agree (in a weekly show, [to a day](#a-date-one-day-out)), on a day Sonarr has one episode. A stated number also keeps the date pass from handing its video to any other episode |
| **Fuzzy title** | YouTube, after somebody "optimised" it | Last resort, and it knows it |

## Order

The free keys run first, then one probe per candidate to learn the date, then
fuzzy matching as a final indignity. If the ID hint and the air date disagree, the date wins
and the hint is told to sit down.

## Placeholder titles

Some episode titles name nothing: TVDB's "Episode 3", TBA, TBD and Untitled are known as that,
so they never veto a date match and are never matched on. TVDB also leaves some episodes
"Unknown", which otherwise reads as a real title, so a date match sees it disagree with the
video's and refuses a video dated the right day: Planet America S2021E03 was missed that way.
`placeholder_titles: [Unknown]` adds it, or any other such title, to the known ones. It is empty
by default, because it changes what matches. On 2026-11-03 "Unknown" was the title of 3
missing episodes in tracked series.

## Formula titles

A show whose titles follow a formula crosses `fuzzy_threshold` on the formula alone, and the word
that names the episode is the one that differs: "Pups Save the Bears" scores 0.95 against "Pups
Save The Beavers". Two settings are for that, both off unless set. A series can have its own
`fuzzy_threshold`, a higher bar for it alone. And `fuzzy_words_veto: true` (at the top level, or on
one series) refuses a fuzzy pick when the episode's title has a word the video's lacks, unless
the video spells that word another way ("Colour"/"Color", "Zip Line"/"Zipline") or the episode's
title was cut short with an ellipsis; words only the video has, the uploader's decoration, never
count. Measured on 2026-11-03: against Paw Patrol's 577 TVDB titles, 10's listing gave 65 fuzzy
picks, nearly all of them another episode, and with the veto 1, the right one. Across the 41
configured series it changes nothing this cycle, and over every episode it would refuse 104 fuzzy
picks, about two thirds of them wrong (Hey Duggee's badges, Peter Rabbit's tales) and a third
right (a retitled upload, "Lazer"/"Laser"). So it is for one series at a time, not the top level.
The series form can't show either key, so it refuses to save a series that has one rather than
drop it.

## Date ties

When two or more videos in one listing are dated an episode's day, the date pass takes the
first of them. That is a coin toss, and `refuse_date_ties: true` turns it down: none is taken,
the log says so, and the episode waits for a title, a number or another source. A tie that looks
like one video listed twice (lengths within a minute of each other, titles nearly the same and with
the same numbers in them, so not "Part 1" and "Part 2") takes
the first either way, since any of them is right. It's off, because it changes what matches. Measured on
2026-10-21 with `tools/measure_matching.py`, it would have mattered for 21 episodes: Superwog's
third season and its specials, which TVDB dates all on one day with up to nine videos on it, and
three Planet America days with two episodes each. Twenty more ties were one video listed twice.

## A date one day out

10 dates Have You Been Paying Attention?'s S14E12 on a Tuesday and TVDB on the Monday, so the
number agreed, the date didn't, and nothing matched. A card that states a number and its broadcast
day (10's date-titled ones) may now be one day from Sonarr's date where:

- its number is the episode's
- every episode of the season has a date, and they are at least seven days apart
- nothing else in the series, a special included, is within six days of the episode
- the source has no other card on the episode's own day

Anything airing more often than weekly keeps the exact day. There, a source that counts one more or
one fewer than Sonarr is a day out on every card, and each would land on its neighbour. With a week
between episodes the neighbour's card is at least six days off. A series with `check_air_date` on
still wants the exact day.

Measured on 2026-12-26: of 45 cards recorded for that show, 44 were dated Sonarr's day and one was
a day out.

## Decorated titles, and the row that says so

Fuzzy is a ratio over the whole length of both titles, so a channel that decorates every title
sinks the short ones. The official Mr Men channel calls its classic episodes `Mr Men, Mr Happy`,
which scores 0.696 against TVDB's `Mr Happy`, under the 0.82 `fuzzy_threshold`. Read to its end,
the channel holds 27 of the classic series' 28 episodes, every one of them short of the bar, so
each reads `no source has it` with its video sitting in the listing. `title_strip` on a YouTube
source is the fix for that: it's taken out of every title the source lists, verbatim, before
anything is matched, and `"Mr Men, "` there makes 26 of those 28 exact titles. That isn't the
whole story of the series, though. As it was first set up, the channel was read 40 deep and none
of those videos was in the listing at all, which no `title_strip` fixes: that half is under
**Sources**. So a `no source has it` row says what came nearest, and when a `title_strip` would
fix it:

```
no source has it; nearest listed title 'Mr Men, Mr Happy' scored 0.69 against fuzzy_threshold 0.82; a title_strip of 'Mr Men, ' on youtube would make 26 of these exact titles
```

One decoration needs no `title_strip`: a label in front of the name. CuriosityStream lists
*Destination Moon* as `Chapter 1: A Matter Of Gravity`, which scored 0.79 against TVDB's `A Matter
Of Gravity` and matched nothing. A leading `Chapter 3:`, `Episode 2 -`, `Part IV:`, `Ep. 12 |` or
`#7:` (a label word or `#`, a number as digits, roman numerals or a word up to twenty, then
punctuation) comes off a title whenever the title it's compared with doesn't carry one, on either
side, in the exact pass, the fuzzy pass and the scores a row reports. When both titles carry a
label it stays, because then it can be the only difference between two episodes (`Part 1: The
Siege`, `Part 2: The Siege`). A title that is nothing but a label (`Episode 3`, `Episode 3: TBA`)
keeps it.

The nearest title is, of the titles that hold the episode's whole title, the one that scores
highest, and its score is cut to two places rather than rounded. "Holds" means the episode's
title, normalised the way the matcher does it, is a whole phrase of the video's. A title that only
scores alike is never named: `Mr Dizzy`, which the channel doesn't have, gets nothing, though
`Mr Men, Mr Lazy` scores 0.455 against it, and `Mr Topsy Turvy` gets nothing either, because the
channel spells it `Turvey`. Nor is a title of only short or common words (`Up`, `On the Show`),
which too many videos hold to mean anything. And it's a video the matcher could still have given
the episode, not one another episode took, a known-dead one, one the download queue holds or a
premiere, so the score is always under the bar. On the row it's one line, cut at 80 characters,
with control characters dropped and any address shown as `<url>`.

The `title_strip` is suggested when one literal, standing on one side of episodes' titles in one
YouTube source's listing, makes three or more of the series' unmatched episodes exact titles:
taken out of every title in that listing, it leaves exactly one video with each of their titles.
Titles are read the way the matcher reads them. Accents and styled letters come off, a `!` or an
emoji on the other side of the episode's title from the literal is nothing, and a premiere, a
known-dead video or one the download queue holds is no second video with the title, because the
exact-title pass never sees those. The log names the literal once for that source, at INFO, and
the rows it would fix end with it. Of two literals, the one that makes more wins. It's worked out
from the titles as listed, so it is what to take out on top of any `title_strip` the source already
has: it goes after that one, as the last item of a list, written by hand in `config.yml`. The row
and the log line say so, and quote the one the source has where a row can show it exactly. The
channel search in `config.example.yml` has ` | Planet America`, and where some of its uploads end
` | Planet America | ABC News` instead, their rows read:

```
no source has it; nearest listed title 'Dog Days | ABC News' scored 0.64 against fuzzy_threshold 0.82; a title_strip of ' | ABC News' on channel-search, after the ' | Planet America' it has (a list in config.yml, this one last), would make 3 of these exact titles
```

and `as the last item of its title_strip list` where the source has a list already. Typed into the
series form's Title strip field, it would replace the one the source has rather than follow it,
and there it makes none of those three exact and loses the episodes ` | Planet America` did. The
form can't show a list, so once the list is written it refuses to edit that series: see the list
in [config.yml](config-yml.md#options-only-configyml-can-hold).

There's no suggestion for an iview, CuriosityStream or 10 source, which take no `title_strip`, or for a
YouTube one with a `title_regex`: a title the pattern matches is never stripped and one it doesn't
match is, but a listing doesn't keep which was which, so there's no telling which titles a
`title_strip` would reach. A literal that couldn't be copied off the row as it has to be typed (a
tab, a non-breaking space, a backslash, both kinds of quote, an address, more than 80 characters)
isn't suggested. Nor is anything for a listing that stopped at its `catalogue_limit`, whose row
already says to read further: read 40 deep, the Mr Men channel's best literal is
` - Mr. Men Little Miss Mini Adventures`, which makes five shorts of another show, two and a half
minutes each, exact titles for classic episodes, and read to its end, `"Mr Men, "` makes 26.

Nor is a literal whose videos are far shorter than the series runs: at the median, under six
tenths of Sonarr's runtime for it. A channel read to its end that carries only a spin-off would
otherwise suggest the spin-off's literal, and its two-and-a-half-minute shorts would be made
exact titles for five-minute classic episodes, which the duration floor wouldn't stop, since that
channel's floor comes from the shorts themselves.

The nearest title isn't always the one the `title_strip` would make exact. That one carries the
literal, which pulls its score down, so another video can score higher: where a channel lists
`Mr Happy (Full Episode)` and `Mr. Happy - Mr. Men Little Miss Mini Adventures`, the full episode is
the nearest, and ` - Mr. Men Little Miss Mini Adventures`, which the channel's other shorts carry
too, would make the short Mr Happy's exact title. So the row names that title as well:

```
no source has it; nearest listed title 'Mr Happy (Full Episode)' scored 0.55 against fuzzy_threshold 0.82; a title_strip of ' - Mr. Men Little Miss Mini Adventures' on youtube would make 3 of these exact titles, this one 'Mr. Happy - Mr. Men Little Miss Mini Adventures'
```

Both are words and nothing else: what is listed, matched, cached, probed and downloaded is the
same with or without them, and nothing changes until you set the `title_strip` yourself. Before you
do, look at the title the row says it would make exact (the one after `this one`, or the nearest
title if there's no `this one`), because a channel's other shows can share its episode names.

## Numbers in titles

Sonarr owns the numbering, and YouTube has never heard of it, so a season/episode number is the
exception here, not the rule. A show's own channel calls a video what the episode is called, and
it's matched by name and date. A re-upload channel labels instead of naming - `Junior Vets | S1E1`
has no title in it to match on, and Junior Vets sat at 0 of 20 for a week until the number was
read. So it's read, but only in a title that names the series, because a channel carrying nine
other shows has an `S1E1` for most of them.

Naming the series turned out not to be enough on its own, because one show's name can be a
subset of another's. The official Mr Men channel carries both the series Sonarr tracks and
the 2008 reboot, and only the reboot prints numbering - `The Mr Men Show "Flying" (S1 E1)`
contains every word of "Mr Men", so all 103 of its numbered videos passed that guard and
claimed a classic episode's slot. Nothing downstream would have caught it either: the date
check is off unless a series asks for it, and a duration floor lets through a video that's too
*long*. So a number is also disbelieved when something else in the same listing looks much more
like the episode than the video claiming its number does - which is the difference between a
channel that names its episodes and one that only labels them. On a label channel every row
scores alike, nothing outranks anything, and the number stands.

That rule can only answer with what's in the listing, and the video an episode is named after
often isn't. The Mr. Men Show's two playlists held only videos that had already been imported,
each printing an `(S1 En)` that isn't TVDB's number for the episode it's named after, and eight of
them took a wanted episode: `The Mr Men Show "Sleep" (S1 E47)` went onto S01E47, "Sightseeing".
Nothing in the listing was a better "Sightseeing". Sonarr had the answer the whole time - "Sleep"
is S01E04, and S01E04 has a file - so the matcher is handed the series' whole episode list, not
only the missing ones. A number is disbelieved when the claimant's own title, with its show name
and number taken out, matches a different episode (exactly, or past `fuzzy_threshold`) and does not
match the episode its number names. Episodes with files, unmonitored ones and specials all count as
something a video can be named after. A title that matches both is left alone, which is what stops
`Part 1` and `Part 2`, `Rescue` and `Rescue 2`, or a title TVDB uses twice, from refusing each
other. So is a claimant with nothing left once its show and number are gone (`Junior Vets | S1E1`),
and any episode Sonarr calls `Episode 3`. TVDB's `Boo Boos (US); Doctors and Nurses (UK)` is one
episode with two names, and either one counts. The show's name only comes out of the claimant's
title when other episodes are being looked for: an episode that is itself called `Junior Vets
Rescue` is still matched by a title that says so, and isn't refused for the other one called
`Rescue`. The list costs one more Sonarr request per series, and only when a listing states a
number that a missing episode is waiting on.

Refusing one of two claimants can leave the other alone, and a lone claimant wins. That's right
when it's the true video (`"Farm" (S1 E9)` beside `"Sleep" (S1 E9)` is S01E09), and wrong when
it's only a label, because the refused one has just shown the channel's numbers aren't TVDB's. So
once a claimant has been refused for naming another episode, the one left stands only if its own
title matches the episode it claims. Where nothing was refused for that, nothing changes.

## Numbers on placeholder titles

Both of those checks stand aside for an episode TVDB calls `Episode 8`. Nothing in a listing looks
more like it than anything else does, and no video's title can be its own, so a lone claimant takes
it on the number. On a channel that numbers as TVDB does, that is right. On one that doesn't, it's
wrong and nothing says so. Bondi Vet's re-upload channel labels its videos `Season N Ep M`, and
from season 7 its numbers aren't TVDB's: its `Season 7 Ep 8`, Cook Islands, is TVDB's S07E10, and
TVDB's S07E08 is `Episode 8`. In a title that names the series, Cook Islands would go onto S07E08.

`placeholder_numbering_veto: true` on a series (a checkbox on the add/edit form) refuses a number
for an episode with a placeholder title when any video in the same listing, numbered for the same
season, is named for a different episode than its number names. It's the question the check above
asks of one claimant, asked of the season, and it counts what that check counts as naming an
episode, at the same `fuzzy_threshold`. The claimant is one of those videos: Cook Islands under
S07E08's number shows it. So is a titled neighbour named for some other episode, and that is why
it's the season and not only the claimant: a claimant whose own name isn't TVDB's (`Dog Jumps Out Of
Moving Car | Season 3 Ep 9` is one of this channel's) says nothing about itself, and its neighbours
can. A season where no video shows it keeps its claims. A channel that only labels shows nothing,
and neither does a video whose name TVDB doesn't have, or whose number Sonarr doesn't have. Other
seasons aren't looked at, since a channel's numbers can be TVDB's up to season 6 and not after. An
episode with a real title is left to the checks above. The log says, at debug, which video showed
the season misnumbered.

What it costs is a right claim in a misnumbered season: an episode TVDB hasn't named, whose video
the channel happens to number correctly, waits for a title or another source like the rest. What it
can't see is drift no title shows. A channel none of whose names are TVDB's shows nothing, and neither
does one with a decoration after every name (` | Full Episodes`) until a `title_strip` takes it out;
either way a titled episode's drift is hidden from the checks above too, so such a channel isn't
safe on its numbers at all. Nor does it see another show's numbers on the channel, which the next
section is about. And none of this happens unless the
titles name the series, which the two of Bondi Vet's titles on record don't: `Dog Jumps Out Of
Moving Car | Season 3 Ep 9` has its number ignored.

It's off, because it changes what matches. Measured on 2026-11-22:

| Measured against | Result with the veto |
|---|---|
| Every listing recorded in `tests/fixtures` | Changes nothing: none of the recorded Sonarr lists has a placeholder title that a numbered video claims, and every 10 card that states a number has no title to show anything with |
| The Mr. Men Show's playlists, whose numbers aren't TVDB's, with each claimed episode made a placeholder in turn | 8 claims without it, each the wrong video, and none with it |
| The classic Mr Men channel, the same way | 28 claims, all the reboot's, and none refused by this setting (all 28 are by the check below) |
| A synthetic Bondi Vet listing (`tests/fixtures/bondivet_synthetic_2026_11_22.json`, built from what is recorded about the channel, since it can't be listed from here, with titles that name the series and carry TVDB's names) | Refuses the two placeholder claims, both wrong, and nothing else changes |
| The same listing, with each claimed episode made a placeholder in turn | Refuses all ten season 7 claims, eight wrong and two right, and none of season 1's five |

Asking only the claimant would have refused the eight and kept the two, and it misses a claimant
whose own name isn't TVDB's beside neighbours whose names are. None of that is a real library's
listings, which would have to be measured before it went further than one series.

## Another show's numbers on a placeholder title

One show's name can hold another's, and then the other show's printed numbers pass for this one's.
The Mr Men channel has the classic series unnumbered (`Mr Men, Mr Happy`) and the 2008 reboot
numbered (`The Mr Men Show "Flying" (S1 E1)`). A classic episode with a real title is saved from the
reboot by its own video, which looks more like it. One TVDB calls `Episode 1` wasn't.

So a printed number is refused on a placeholder title when the season's titled episodes show the numbers
are another show's: for two of them, the number is on a video named for nothing the series has, while
another video, with no number, is named for that episode. This is always on. It never refuses:

- a number the source states (10's, CuriosityStream's), or one on a bare label (`Junior Vets | S1E1`)
- a video named for some other episode of this series: that is `placeholder_numbering_veto`'s, above
- anything, in a season where a numbered video is named for the episode its number names

It sees nothing in a season with no titled episodes, or where the channel has only the other show.

Measured on 2026-12-26 over every recorded listing, with each episode made a placeholder in turn: 254
numbers would have been taken. It refuses 28, all the reboot's on the classic series, and none that was
right.

## CuriosityStream seasons

A CuriosityStream collection states its episode numbers and not its season, so the `season:` on its
source supplies that, and nothing checks the season itself: a collection is attached to one series
and there's nothing else it could be talking about. With `manage.read_seasons` on, that `season:`
can come from the scan rather than from you (see [Scanning](scanning.md)), and a wrong one doesn't match nothing.
It claims every episode in the collection by number. The only thing that can catch it is the
title check above, and only where the collection's titles are TVDB's: a right series under the
wrong season is refused, but a collection of some other show has no title Sonarr knows to refuse.
Either way the `S2026E23` in the filename is written afterwards from Sonarr's own numbers.


## Seasons numbered by year

Some sources name a season by its year. 10 lists Have You Been Paying Attention?'s 2026 episodes as
season `2026`, and each card's address states that season and its episode number. TVDB counts the
show's seasons, so 10's 2026 episode 23 is Sonarr's `S14E23`. A number a source states that isn't Sonarr's is never matched, and on
the box (2026-12-02) none of the 46 wanted episodes was.

`year_seasons: true` on the source restates each such number in Sonarr's before anything is
matched: `(2026, 23)` becomes `(14, 23)` where S14E23 is the one episode numbered 23 that aired in
2026, counting episodes with files. A number Sonarr's list can't place (no such episode, or two
seasons that each aired an episode 23 that year) keeps its year and matches nothing. It changes the
number a card states and nothing else: a date-titled card still needs its day to be the episode's.
A season Sonarr numbers by year too (Planet America's) already agrees and is left alone.

It works for any source type that states numbers. Off by default. A provider whose sources mostly
number by year can say so as its default in `reefarr/providers.toml`, and a source's own
`year_seasons: false` still beats that.

## Numbered by the day (`match_by_day`)

10 titles some shows' cards with their broadcast day, and numbers them its own way: Neighbours'
"Tue 09 Dec" is `episode-9361` to 10 and S41E229 to Sonarr. Such a card needs its number and its day to
agree, so none of that show matches. `match_by_day: true` on the source gives the card the number of the
episode Sonarr has that day, before anything is matched, where:

- Sonarr has one episode that day, counting specials and episodes with files, and it isn't a special
- the source lists one card that day, and the day isn't the oldest of a listing that stopped at its
  `catalogue_limit`
- Sonarr has no episode of the number any date-titled card of the listing states. Where it has one, the
  two may count alike and be a day apart, and each card would go to its neighbour. The option then does
  nothing for the show, and the log says so
- the episode's title isn't another number. TVDB calls S41E229 "Episode 9361", which has to be the
  card's number. A title that is only its place in the season ("Episode 229") says nothing

Everything else about the match stays: the day still has to be the episode's. Off unless true, and for a
date-titled show alone: a card whose title isn't its broadcast day is left as it is. On a daily show
that 10 numbers its own way, whose days in Sonarr are one out from 10's and whose titles are no help,
each card would go to its neighbour, so look at the first few. A date-titled card with no number in its
address isn't listed, so a day with one of those looks like a day of one card. On the listing
recorded on 2026-10-08, 258 of Neighbours' 260 cards are alone on their day; the other two are one day's
two episodes.

## Checking the air date

A matched candidate can also be asked to agree with Sonarr about the date, and that check is the
thing most likely to be wrong. TVDB dates a web series by whatever convention a volunteer picked -
every Tom Scott episode is logged exactly seven days before it was uploaded. And a source's
date is often not a broadcast date at all: iview carries a 2019 series with this year's
`pubDate` on it, because that's when the catch-up window opened.

**So it's off unless a series asks for it** - `check_air_date: true`, and there's a checkbox on
the add/edit form. What settled it was a season drop. iview publishes a whole season at once, so
all seven episodes of *Dr Karl's How Things Work* S01 carry `2025-01-07` while TVDB has the
weekly broadcast dates: −21 days at E04, −28 at E05, −35 at E06, and −42 by the end of S02. Nine
correct matches were being refused every hour, and there is no window wide enough to pass them
that is narrow enough to catch anything. A date that means "when we uploaded the box set" can't
confirm or deny a match, and the answer to that is to stop consulting it, not to widen the
tolerance until it always passes.

Turn it on for a series whose source dates its videos truthfully - a channel posting one episode a
week. It's per series, not per source, because it describes the show's publishing habits. With it
on, an **exact, unique** title match gets a wider window, and an asymmetric one. A video posted
*after* the episode aired is ordinary catch-up, by any amount - there's no sensible cap for seven
years, so there isn't one. A video posted long *before* it aired can't be that episode, so that
side keeps `title_match_drift_days` (14 by default), which is the side Tom Scott's early TVDB
dates sit on. Fuzzy matches never get that slack - fuzzy is already the last resort, and the
date check is the only thing left guarding it. Nor does a title that turns up on two candidates
in the same listing: that's a coin toss, not a match, and it falls through to the narrower keys.

## When an episode is wanted

Separately, an episode is only **wanted** once Sonarr has an air date for it that has passed: an
undated one may not have aired, and a future one hasn't. Some series have no dates in TVDB at all -
*Destination Moon*, from CuriosityStream, which gives none either - and those are never wanted, so
never fetched, and the row says "nothing missing". `ignore_air_date: true` on a series (a checkbox
on the add/edit form, off by default) lets an undated episode be wanted too, for a running series as
much as an ended one. A future-dated episode is wanted only once Sonarr has the series as **ended**:
a running series has episodes TVDB dates ahead, and those still wait for their day rather than
showing as a no-match every run until then. It changes what is wanted, not how a match is made:
`check_air_date` and the date passes still use whatever dates there are.

DRM is not part of any of this. An encrypted stream is refused whatever the dates say.

## Clips vs episodes

A promo sharing its episode's title is the one thing that could get imported as the episode, so
anything too short is rejected. "Too short" can't be one number across a library - a panel show
runs half an hour, xkcd's What If? runs three minutes - so unless `min_duration` says otherwise,
the floor is half the *lower quartile* of that source's listing, clamped to 60–600s. The
quartile, not the median, because a catalogue can be wide - Tom Scott's runs from 3 to 32
minutes, and a median-derived floor throws out his short ones. It lands nowhere near episode
length: a promo is 5-10x shorter than the thing it's advertising, and the threshold
only has to land in that gap.

A series with more than one source is held to the highest floor any of its sources justifies,
so a full-episode playlist raises the floor on a channel of shorts listed beside it.
`floor_per_source: true` holds each video to the floor its own source's listing justified
instead, where it justified one. It's off, because it changes what matches: on 2026-11-03 it
would have stopped refusing 2 videos, both on The Mr. Men Show, whose three YouTube sources
justify 324, 332 and 204 seconds. A `min_duration` on the series still wins either way.

As it ships there is no ceiling: nothing is refused for being too long. `max_runtime_ratio: 3` in
`config.yml` sets one: a matched video over three times the running time Sonarr lists is rejected, and
the row says so. The running time is the longer of the episode's own and its series', and a video or a
show with none is left alone. A manual grab isn't held to it. It's off, because it changes what is
grabbed. Three, from the recorded listings against TVDB's runtimes on 2026-12-26:

| | Times the runtime |
|---|---|
| The 466 matches on four of 10's shows and the Mr Men channel's two series | 2.1 at most: a half-hour that holds an 11-minute story and another |
| The Mr Men channel's seven compilations | 4.4 to 7.6 against the classic series, 3.1 to 5.3 against the reboot |

A half-hour of three seven-minute stories is 3.2 times one of them, so a show like that wants 4. And it
can only be as good as the runtime: TVDB has Bondi Vet at 60 minutes, so a two-hour marathon is twice
that and stays.

Without it, a two-hour compilation, or one upload
of two episodes, is kept out by its title or not at all. Bondi Vet's 2368-second `Vet Rescues
Malnourished Penguin Washed Ashore | Full Episodes` (S01E01, then S01E05) states no number, so only
a title near enough to an episode's could take it. One labelled with one episode's number is taken
as that episode.

A label for more than one (`S1 E1-E5`, `Season 6 Episode 13-15`, `Season 1 Ep 1 & 5`, `S1E1 + S1E5`)
states no number: the video is all of them, so it is none of them by its label. A second number counts
where it has a label of its own, is the next one up straight after a dash (`S1E3-4`), or ends what it is
in. So `S2E3 - 101 Dalmatians`, `S1E5-12 Angry Men` and `S1E3 & 5 Little Ducks` are still one episode, and
so are a count, a year and a date (`Episode 3/10`, `S1E3, 2024`). A range written with spaces (`Episode 13
- 15`) needs a plural, or the title to say compilation, marathon, double or triple, since "15" may be the
episode's name. Two that look like a range and aren't are refused: `S2E5 - Episode 31`, where 31 counts over
the whole show, reads as 5 to 31.
