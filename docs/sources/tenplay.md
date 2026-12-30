# 10 (`tenplay`)

10's catch-up service at 10.com.au. Free, but it wants an account: playback answers nobody who
isn't logged in.

```yaml
- type: tenplay
  show: the-loud-house        # the slug after 10.com.au/show/, or paste the address
  catalogue_limit: 200
  # segments: true            # pin whether the show is in segments (see below)
  # split_at_break: true      # one file per story, cut at the middle ad break (see below)
  # year_seasons: true        # a show 10 numbers by year ("2026") that Sonarr counts
  # match_by_day: true        # a date-titled show 10 numbers its own way (Neighbours)
```

The listing is public. A show's seasons come off its web page and its episodes off 10's own JSON,
so checking and matching a show cost no login. The series form offers the type once a 10 login is
set on **Settings**, and downloads use it. The season list comes off the web page, which is the
part a 10 redesign breaks, and one did in December 2026. When the page has no season list this can
read, or a season doesn't list, or none of the episodes the page counts can be read, the log says
which and the show's missing episodes read `failed`, with the reason on the row, until it lists again.

## What a 10 episode calls itself

Depends on the show. Three shapes, all live:

| Show | 10's title | How it's matched |
|---|---|---|
| `the-loud-house` | `S1 Ep. 2 - Heavy Meddle / Making The Case` | By segment title (below) |
| `neighbours` | `Thu 11 Dec` | By broadcast date, and only where 10's number agrees |
| `masterchef` | `S18 Ep. 60` | By 10's number |

**Date-titled shows.** The title is the broadcast day, so the date is a broadcast date, as on
iview. Each card also states 10's number, and a card gets an episode only where the number and the
date agree and Sonarr has no other episode that day. In a show whose episodes are at least a week
apart the date may be [one day out](../matching.md#a-date-one-day-out). Where 10's numbers aren't Sonarr's, nothing
matches rather than the wrong episode (a show 10 numbers by year, 2026 episode 23 for Sonarr's
S14E23, wants `year_seasons: true`: see [Seasons numbered by year](../matching.md#seasons-numbered-by-year); one it numbers
its own way, Neighbours, can go [by the day](../matching.md#numbered-by-the-day-match_by_day)), and a day with two episodes (Neighbours has them) isn't
matched at all. A date-titled card with no number in its address isn't listed. One episode 10
lists twice (same number, day and length) is listed once. 10's date is the day 10 broadcast it,
which for an overseas show can be a day off Sonarr's.

## Shows in segments

10 numbers a cartoon by the half-hour and names both stories. TVDB, and so Sonarr, numbers the
stories: 10's S1 Ep. 2 is Sonarr's S01E03 "Heavy Meddle" and S01E04 "Making the Case".

So in a show where at least a quarter of the titled half-hours (and two or more) are in segments,
each half-hour is listed once per segment, under the segment's own name, and the show matches on
titles alone, because 10's numbers for it aren't Sonarr's. A single title with a slash in it
("Friend/Foe") is one title. A date-titled card of a show in segments isn't listed: a day can be
two of Sonarr's episodes and the card only has the day.

Whether a show is in segments is worked out from what 10 lists today, so a show flips if 10
expires its slashed seasons. `segments: true` or `false` on the source pins it.

Each segment's episode downloads the whole half-hour, so a two-segment half-hour comes down twice
and each episode's file holds both stories. Unless the source says `split_at_break: true`.

## One file per story (`split_at_break`)

10 doesn't mark where one story ends and the next starts. No captions, no chapters, and nothing
in the picture or the sound that ffmpeg can find. What its stream does mark is where the ads went:
yt-dlp takes the ad segments out and leaves a discontinuity at each break, on a segment boundary,
which is a keyframe. Between two stories there's an ad break, and it's the one nearest the middle.

With `split_at_break: true`, a half-hour whose title names exactly two stories is cut there, with a
stream copy, and each episode gets its own story. It's off by default. The cut is made only where
the break can be told apart:

| Kept whole when | Why |
|---|---|
| The title names one story, or three | A one-story special has its breaks in the same places, and the middle of three stories is inside the second |
| No break is within 5% of the runtime from the middle | No break to cut at |
| Another break is within 15% of it | Two candidates, and no telling which is between the stories |
| The downloaded file isn't the length its playlist adds up to | The playlist's times aren't the file's |
| A story comes out more than a second and a half off the length it should be | The split missed the keyframe at the break |

Kept whole is what every episode got before: the whole half-hour, both stories. Either way the row
that reports the download says what happened: `the second story, cut at its middle ad break, 11:16
of 22:30`, or `kept the whole half-hour:` and why. That's the download queue page's Finished row,
or the run's row when it downloads inline.

Measured on 2026-11-04 over all 60 of The Loud House's half-hours on 10: the 56 with two stories
each have exactly two breaks inside the programme, the nearer 0.1 to 3.2 seconds from the middle,
the other at least 241 seconds away. They come in two lengths, 21:30 to 21:36 with the middle break
at 10:48, and 22:25 to 22:30 with it at 11:16. On "Girl Guru / Come Sale Away" the frames agree:
Girl Guru's iris-out at 11:14, Come Sale Away's title card at 11:16. The other four are specials of
one story, with two breaks in the same places. Before turning it on for another show, count what it
would do there: `tools/measure_tenplay_halves.py`, run in the loop's container as its docstring
says, probes each two-story half-hour once and prints what would be cut and what kept whole.

Each story's episode still downloads the whole half-hour and keeps its own half, so a half-hour
comes down twice, as it always did. The breaks are read from each download's own playlist, not from
the probe, so the two downloads decide separately; if 10 changed the stream in between, one story
can be cut and the other kept whole, and each row says which. Turning the switch on or off changes
the listing, so the next run lists the show again instead of using a cached one.

## Logging in

Set the login on **Settings**, or in `.env` as `TENPLAY_USERNAME` / `TENPLAY_PASSWORD` (see
[logins](README.md#sources-that-need-a-login)). yt-dlp's `10play` extractor logs in and
downloads. It logs in once and keeps the tokens in its own cache in each container
(`/home/reefarr/.cache/yt-dlp/10play/`), not in `credentials_file` and not on the `config/`
volume, and keeps using them until 10 refuses one. So a new login on Settings takes effect from
then, or after `docker compose up -d --build`.

The **Manual grab** page gives a pasted address no login, because a login goes by source type and
a pasted address has none, so a 10 episode pasted there fails its look-up for want of one. It comes
down through a series that lists `tenplay` instead, unless the switch below is on. The page's error
names what is missing: the login, the switch, or an address that is exactly an episode's.

## Pasting an episode on Manual grab

Off by default. In `config.yml`:

```yaml
manual_grab:
  tenplay_login: true
```

With it on, an address that is exactly a 10 episode's gets the 10 login at each of the three points
that touch it: the page's look-up, the fetch loop's download of it with the download queue off, and
the queue's download of it with the queue on. An episode's address is the one 10's own episode pages
have, `https://10.com.au/show/<show>/<season>/episodes/video/tpv` and six digits and five letters, or
the one they had before December 2026, `https://10.com.au/<show>/episodes/<season>/<episode>/tpv…`,
with the host `10.com.au`, `www.10.com.au`, `10play.com.au` or `www.10play.com.au`. The whole
address is checked, and anything else gets no login, as it always did: `http://`, a port, a login
in front of the host, a trailing dot, capitals, percent-encoding, a query or a fragment (so a
shared link's `?autoplay=1` has to come off), a clip under `/web-extras/`, and a show's or a
season's page. Each point checks the address it is about to hand to yt-dlp, against the
`config.yml` it has just read, so a hand edit of `.manual.json` or `.downloads.json` gets the login
only the way a paste does, and turning the switch off reaches a grab that is already queued.

The login is looked up where it's used, from the environment or `credentials_file`, the way a 10
source's is. The web UI tells the look-up's child where the credential file is and never what is in
it. Nothing writes the login into `.manual.json`, `.downloads.json`, a download's payload or report,
or a page, and a message from yt-dlp that repeats the password is withheld whole, in the log and on
the page. With the login, yt-dlp is told that 10's extractor is the only one it may use
(`allowed_extractors`). yt-dlp offers a login in its options to every extractor that can log in, so
without that, a 10 address that yt-dlp handed on to an address on another site would take the 10
login to that site's extractor; with it, the hand-off is refused as an address no extractor takes.
In yt-dlp 2026.08.19 the 10 extractor posts the login only to 10's own sign-in address, which is
fixed in the extractor, and never fetches the pasted address itself.

A 10 episode's look-up with the login is one probe, with yt-dlp's default client, where any other
paste tries each YouTube player client in turn. Each try is a yt-dlp of its own that logs in again
wherever its token cache is empty, so with a wrong password stored, five tries would be five refused
logins a paste. The web container keeps 10's tokens in its own yt-dlp cache, as the fetch loop does.

What it opens. The web UI has no login, so with the switch on anyone who can reach it can have the
box look up and download any 10 episode on the operator's account, into any episode of any series
Sonarr has, as a manual grab already can from any other site. A page in a browser on the LAN can do
it too, since nothing on the page checks where a form came from. Each look-up is a request to 10's
playback API on that account, up to four at once (the look-up's places, shared with the series
form's checks; see [Manual grab](../web-ui.md#manual-grab)). Each download is paced as a 10 one: in
the queue, one at a time and 15 minutes apart; with the queue off, one at a time in the fetch loop's
wait. With a wrong password stored, every 10 paste is a refused login on 10's side. That is why the
switch is in `config.yml` alone and not on the Settings page, which anyone on the LAN can save.

## DRM

None, and nothing is dodged. Measured on 2026-10-08 with a free account: the stream yt-dlp
gets is the one the website's own player gets, `drm.enabled: false`, with HLS's own AES-128 and the
key handed to the player.

yt-dlp judges DRM from a stream's master playlist, and 10 keeps its keys in the media playlists,
so the probe reads those key lines itself. Any method but AES-128, or any key format (Widevine,
FairPlay, PlayReady), marks the video DRM-protected and it's refused like any other. The download
checks again the same way, so a stream that turned DRM'd after the probe is refused there too.
Nothing in `config.yml` switches that off.

The segments are decrypted by `pycryptodomex`, which `requirements.txt` installs. Without it yt-dlp
falls back to pure Python at about 0.07 MiB/s: about four hours for a 1 GB half-hour, and
longer than the queue's 24-hour cap for a 90-minute episode.

## The ad server

Every 10 stream is asked for at Google's ad server, `pubads.g.doubleclick.net` (10's streams are
ad-inserted by Google DAI; yt-dlp drops the ad segments). A network whose DNS blocks ads answers
`0.0.0.0` for it, and every 10 probe and download fails on a name that won't resolve. Either let
the box's DNS answer that one name, or list it:

```yaml
dns_fallback: [pubads.g.doubleclick.net]
```

A name listed there is looked up over DNS-over-HTTPS (Cloudflare's, then Google's), and only when
the box's own answer is no use: the lookup failed, or every address in it is `0.0.0.0`, `::` or
loopback, which is what a blocker answers. An ordinary answer is used as is, names not listed are
never touched, and a public resolver's answer is only used if it's a public IPv4 address. Only the
lookup changes: the connection still goes to the name, so the certificate is still checked
against it.

It covers the fetch loop, the web UI and the `reefarr` processes they start (a download, a series
check, a grab look-up). A change lands the next time each reads `config.yml`; a running download
keeps the list it started with. Programs yt-dlp starts do their own lookups and aren't covered,
which only matters for ffmpeg, and 10's streams don't use it (only `m3u8_native` formats). If the
box's DNS blocks the public resolvers too (`cloudflare-dns.com`, `dns.google`), there's nothing to
fall back on, and the log says so. The log says once per process when a name was looked up this
way. Empty or absent is off.

## Downloads

The download queue paces 10 at one download every 15 minutes, one at a time (`gap_minutes` and
`max_concurrent` under `providers:`; see [the download queue](../download-queue.md)). One at a
time because it's one account, and the two segments of a half-hour are one video.

## Going back to an older build

A build from before 10 doesn't know the type, and a series that lists it stops the fetch loop,
which restarts into the same stop. Take every `type: tenplay` source out of `config.yml` first.
`dns_fallback:` and `manual_grab:` can stay; an older build ignores both, and gives a pasted 10
episode no login.

## Catalogue

`manage.platforms: [iview, tenplay]` adds 10's shows index to the weekly scan. See
[Scanning](../scanning.md).
