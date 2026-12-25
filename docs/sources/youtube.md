# YouTube (`youtube`)

Backfill and rescue: years of archive, and usually the real episode titles. Point it at a
playlist, a channel or a channel search.

```yaml
- type: youtube
  url: "https://www.youtube.com/playlist?list=PL..."     # a playlist, channel, or channel search
  label: official playlist                               # optional: what rows and the log call it
  catalogue_limit: 500                                   # how deep to read (40 by default)
  catalogue_ttl_hours: 24                                # reuse a deep listing for a day
  title_strip: " | Planet America"                       # taken out of every title before matching
  yt_dlp:
    player_client: default,android                       # see below
```

| Kind of address | What gets read |
|---|---|
| A channel (`/@name`) | Its videos, newest first |
| A playlist | In the order its owner keeps it |
| A channel search | The first results as YouTube ranks them |

YouTube is where fuzzy matching earns its keep, and where it goes wrong. A channel that decorates
every title (`Mr Men, Mr Happy`) sinks the short ones under `fuzzy_threshold`; `title_strip` takes
the decoration out, and a `no source has it` row suggests the one that would help (see
[matching](../matching.md#decorated-titles-and-the-row-that-says-so)). A channel whose naming
buries the title wants `title_regex`, which only `config.yml` can hold (see
[config.yml](../config-yml.md)). A re-upload channel that only labels its videos (`Junior Vets |
S1E1`) is matched by the number, and only in a title that names the series
([matching](../matching.md#numbers-in-titles)).

YouTube also starts demanding cookies and PO tokens the moment you look away. `yt_dlp.extra_opts`
at the top of `config.yml` is where cookies go.

## Premieres

A YouTube premiere that hasn't aired yet is matched by its title or its number, like any other
video, and then waited for, never probed. It is never matched by air date, because the date
comes from a probe, and a probe of one can only fail ("Premieres in 2 days"). A failed probe is
remembered for `probe_retry_days` from the day it failed, which would keep the video out for days
after it went live. So nothing is asked and nothing is written: the episode reads `no-match`,
with a detail that says a premiere hasn't aired, and the first scan after it airs probes it like
anything else. A premiere is only a placeholder: it is matched after every video that can be
grabbed has had its free passes, and only for an episode nothing else matched. A re-premiere or
teaser beside the full upload in the same listing, or a later source that has the episode aired
under its title or number, wins over it. But a premiere the title or the number names holds its
episode against the date and fuzzy passes, in every source: "Part 5" waiting to air is a better
key than "Part 4" uploaded the day before, and that pair is how the wrong episode gets grabbed.
A premiere only a fuzzy title names holds nothing, and it doesn't stand in the way of one a later
source names by title or number: that one replaces it and holds, and it makes no difference which
episode the guess was for (a fuzzy title picks the best video for each episode, so the wrong
neighbour can have guessed at it first). So does a later listing of the same video, when a
`title_strip` on that source turns its title into the exact one. Of two that hold, the first
stays, and it's the one the row names; one video is never the wait for two episodes. Because such
an episode stays open while its premiere waits, the later sources in its list are still listed on
every scan (a listing is cached only for `catalogue_ttl_hours`), which is the price of letting one
of them have it aired. A failure an older version cached for a premiere is deleted the first time
a scan sees the video still upcoming, so it can't come back to haunt the video the day it airs.

The wait is exactly as long as the channel's listing says the video is upcoming, and no
longer or shorter. A cancelled premiere, or a stream that never starts, stays `is_upcoming` on the
channel for as long as YouTube says so, and until it stops the video is not probed or grabbed.
A listing served from the catalogue cache (`catalogue_ttl_hours`) is as old as its TTL, so a
premiere that aired since then keeps waiting until the listing is refreshed.

If that dead premiere is titled like the episode, it holds the episode the whole time, and the
real upload under another title (`Title (full episode)`) isn't matched by date or fuzzy title in
any source until the flag goes. Nothing on the scan bounds it: the scheduled time isn't in every
listing yt-dlp reads, and a date can't tell that upload from the neighbouring episode the hold is
there to stop. The row keeps saying `no-match` with the premiere's id in the detail, so a stuck one
is visible, and it says the way out: if it never airs, set `title_strip` on the source so the aired
copy matches by title. Set it to the suffix: the upload becomes an exact title, and a video that
can be grabbed and matched by title or number beats a premiere.

## Per-source yt-dlp options

A source can override yt-dlp for itself alone, with a `yt_dlp:` block of its own:

```yaml
- type: youtube
  url: "https://www.youtube.com/@ZeeKayEducation"
  yt_dlp:
    player_client: android
```

That block takes exactly two keys — `player_client` and `format` — and the shortness is
deliberate. The web UI writes it, the web UI has no authentication, and yt-dlp's option dict is
not inert data: `exec_cmd`, `postprocessor_args` and `external_downloader` all end up as a
subprocess. The top-level `yt_dlp.extra_opts` keeps its full power, because that one is only
editable by somebody with a shell on the box.

The reason it exists: every video on the ZeeKay channel is "Made for Kids", which YouTube now
delivers over SABR. The formats are advertised in `adaptiveFormats` with no URL and no signature,
`serverAbrStreamingUrl` is the only thing in `streamingData`, and yt-dlp cannot fetch any of it —
on stable or on nightly, with or without a PO token. The `android` client is the last one still
handed a real progressive URL, and what it gets is 360p. Setting that globally would take Tom
Scott from 2160p down to 360p as well, so it had to be per-source or not at all.

`android` on its own suits a channel like ZeeKay, where every video is Made for Kids. A channel
with a few of those among videos the default client serves in full wants both, on its source:

```yaml
  yt_dlp:
    player_client: default,android
```

yt-dlp asks its default client first and android after, and pools what they hand back. A video
the default client serves keeps every format it offered, a video it refuses gets android's 360p,
and "This video is not available" only comes out when no client on the list returned a format.
It is the default client that refuses those videos: in yt-dlp 2026.08.19, with no JavaScript
runtime to use (the image installs none), `default` is visionos alone, and YouTube answers
visionos with "This video is not available" for a Made for Kids video. yt-dlp has a fallback of
its own for exactly that, which it only tries when it has a JavaScript runtime. Asking android as
well costs one more request each time that source probes or downloads a video.

The catch is what android brings: one 360p file with the video and the audio in it, now on the
list of every video android answers for. The shipped `format`, `bv*+ba/b`, asks for the best
video and best audio first, so a video the default client serves in 2160p still comes down in
2160p. A selector that asks for a single file first takes android's 360p file instead, on that
video too: `b`, `best`, `b/bv*+ba`, `best[height<=720]`. A height cap written pair-first,
`bv*[height<=720]+ba/b`, still gets a 720p pair. The probe asks for no format of its own: it
uses the source's or the provider's, and with neither, yt-dlp's default, which is pair-first only
where ffmpeg can merge. The image has ffmpeg. Without it yt-dlp asks for a single file first, so
a probe on a machine with no ffmpeg reports 360p for a video the default client serves in 2160p.

Whatever a source sets here applies to its listing, its probes *and* its downloads. The probe
half matters more than it looks: a client that is served no formats doesn't return a thin result,
it raises — so probing under the wrong client records a permanent failure for a video that would
have downloaded fine. A source's options are mixed into its probe-cache key for the same reason,
so changing them re-probes that source and only that source.

The same thing is why a failed YouTube probe says which client it asked. Under the default client
Made for Kids videos come back "This video is not available", which sends you looking at the
video, when the request is what to look at: on one channel of them, web, web_safari, web_embedded,
ios and mweb were served no format the selector takes, tv wanted the page reloaded, and
`player_client: android` returned the real formats. So the episode's row reads

```
probe failed: the default client said "This video is not available"; another player client may work: set player_client: android on the source
```

or `player client android said "..."` when the source names one. That last clause is only there
when what the client said is one of the "nothing usable came back" answers ("This video is not
available", "Requested format is not available", "The page needs to be reloaded", "No video formats
found"): a private video or a geo-block says what it said and nothing more. It is only wording. The
client is never chosen for you, and nothing about what is probed, cached or grabbed changes. The
row can't tell whether the rest of the channel plays, so it says `android` either way. When the
rest does, set `default,android` (above) instead, since `android` alone takes those to 360p. What
yt-dlp said is one line cut at 120 characters, with any address, the source's cookie file and its
proxy masked. On the runs after, the `(cached)` row names the client too, but the cache file keeps
only the fixed phrase of that "nothing usable" family and nothing else yt-dlp said, so a cached
row for any other failure names the client and stops. iview, CuriosityStream and 10 have no player
client, and their failed probes still read `probe failed`.
