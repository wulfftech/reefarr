# CuriosityStream (`curiositystream`)

A paid subscription you already have, turned into a source.

```yaml
- type: curiositystream
  series: "https://curiositystream.com/series/2"   # the collection id, or any address with it
  season: 1                                        # optional: which season this collection is
```

`series:` is the collection's id or any address with one in it. Anything else is refused on the
series form.

## The listing

Public. Title, duration and `Episode 3` come off the API without logging in, so a wrong series id
is caught on the add form. Downloads use the login from **Settings**, or `.env` as
`CURIOSITYSTREAM_USERNAME` / `CURIOSITYSTREAM_PASSWORD` (see
[logins](README.md#sources-that-need-a-login)).

`catalogue_limit` counts the collection's first episodes by the number each states, or its place
in the collection.

## No dates

There's no air date anywhere in the API, only `year_produced`. Every date guard sits out, and
matching runs on titles and numbering alone. A series whose TVDB entry has no dates either
(*Destination Moon*) is never wanted until `ignore_air_date: true` is set on it
([matching](../matching.md#when-an-episode-is-wanted)).

CuriosityStream decorates some titles with a label (`Chapter 1: A Matter Of Gravity`), which comes
off by itself when TVDB's title has none ([matching](../matching.md)).

## Seasons

A collection is one season's episodes and states the episode number but rarely the season. With
`season:` set, `Episode 3` becomes S0NE03. Leave it out and episodes match on their titles alone,
which is usually enough, since the titles are real ones.

Nothing checks a `season:` beyond the title check: a wrong one claims every episode in the
collection by number, and the title check only catches that where the collection's titles are
TVDB's ([matching](../matching.md#curiositystream-seasons)).

Some collections write the season into the name (*Deadly Science (Season 2)*). With
`manage.read_seasons: true` the scan reads it and offers the source with the season filled in.
See [Scanning](../scanning.md).

## Downloads

The download queue paces CuriosityStream at one download every 30 minutes, one at a time, because
it's one account with a rate limit. A provider `max_per_run` keeps a run from spending its whole
budget here ([provider settings](README.md#provider-settings)).

## Catalogue

`manage.platforms: [iview, curiositystream]` adds its 385 series and collections to the weekly
scan, about 120 requests over two minutes. See [Scanning](../scanning.md).
