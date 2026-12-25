# iview (`iview`)

ABC's catch-up service, and the default. No DRM on news and factual, no login, no cookies and no
bot check.

```yaml
- type: iview
  show: planet-america        # the part of the show's address after /show/
```

`show:` is the slug, the part of the address after `/show/`. Anything else is refused on the
series form and never asked for. iview's own season links are checked the same way before
they're followed.

## The listing

The listing goes through ABC's own API, which hands over a date and a duration up front, so
matching an iview episode costs no probes at all. A show is listed a season at a time, and if any
season fails or comes back in a shape that can't be read, the whole source lists nothing that
cycle (see [Keeping a listing](README.md#keeping-a-listing)).

iview keeps about a fortnight of a weekly show, though *Four Corners* keeps seven years. Past that,
a [YouTube](youtube.md) source second in the list is the usual backfill.

## Three kinds of title

What an iview episode calls itself depends on the show, and the shape decides what it can be
matched on:

| Show | iview's title | Matched on |
|---|---|---|
| Planet America | `Monday 31/8/2026` | Air date: the title is the broadcast date restated |
| The Inbestigators | `The Case of the Burgled Bags` | Exact title |
| Gardening Australia | `Episode 36 Tomato Time, Native Christmas Trees` | The episode number, then the title |

iview also bakes a number into its video ids (`NC2607H`**023**`S00`), which is a free hint. See
[matching](../matching.md).

## Dates

Outside a date-titled show, iview's dates are publication dates. A season published in one drop
gives every episode the same date, and a 2019 series can carry this year's `pubDate` because
that's when its catch-up window opened. That's why `check_air_date` is off unless a series asks
for it ([matching](../matching.md#checking-the-air-date)).

## When it breaks

The video extractor is yt-dlp's, and it breaks roughly whenever ABC redesigns something. It died
in February 2026 and the fix took a while. In September 2026 yt-dlp's *showseries* extractor
stopped finding the show page's initial state and listed nothing, which read as "no source has
it" for every Planet America episode for weeks. The listing has been ABC's API ever since
(`sources/iview.py`), which is more stable and better data. The fetch loop updates yt-dlp daily
(see [setup](../setup.md#keeping-yt-dlp-current)).

## Options

`timeout` (seconds, for the API requests) is the one option the series form can't show. A series
that has one is edited in `config.yml` (see [config.yml](../config-yml.md)).

## Catalogue

iview is the default platform for the weekly scan: one request to `sitemap.xml` for all ~1600
shows. See [Scanning](../scanning.md).
