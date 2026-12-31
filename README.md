# Reefarr

Sonarr reckons 489 episodes of *Planet America* are missing. It's right, and it will never find
them. No release group picks up an ABC panel show that airs on a Monday, however good it is (the
best political commentary since Backberner), so no tracker has it and every indexer search comes
back empty.

The episodes are on iview, in 720p with no DRM, and on YouTube with the right title, from the
night they air. Reefarr fetches them from there and hands them to Sonarr.

## What it does

Asks Sonarr what's missing. Goes and gets it. Hands it back with a filename Sonarr's own parser
accepts, so Sonarr's normal import does the rest: matching, renaming, quality, Plex notify, the
lot.

There's no fake indexer, blackhole folder or `.strm` file involved, and no second library beside
Sonarr's. Sonarr stays the source of truth and Reefarr just runs errands for it.

```
sonarr:   "S2026E23 is missing"
reefarr:  (finds it on iview, names it properly, drops it in the download cache)
reefarr:  "oi, scan this"
sonarr:   "ah, S2026E23" - imports it
```

That's most of the program. It also has a second job, the opposite problem: shows every
tracker has, in a codec the library won't take. When an episode has waited a few days for an x265 that hasn't come, the
[quality fallback](docs/quality-fallback.md) grabs the x264 and lets Sonarr swap it out later.

## Matching videos to episodes

Most of the work is in working out which video is which episode.

What a video calls itself depends on the show. iview titles Planet America `Monday 31/8/2026`,
The Inbestigators `The Case of the Burgled Bags`, and Gardening Australia `Episode 36 Tomato
Time, Native Christmas Trees`. So each episode is tried against a ladder of keys, cheapest and
most trustworthy first:

| Key | Where it comes from |
|---|---|
| Air date | A date-titled show, against Sonarr's `airDate` |
| Episode hint | A number the source prints or bakes into its ids |
| Exact title | Scripted shows, and YouTube where a human typed the real name |
| Numbering | `S1 EP46` in a title that also names the show |
| Fuzzy title | YouTube, after somebody "optimised" it. Last resort |

If nothing matches, the episode says `no-match` and is left alone. Every match records which key
it used. [Matching](docs/matching.md) has the whole ladder and the cases it has got wrong.

Then the filename:

```
Planet America - S2026E23 - Socialist States of America [WEBDL-720p][AAC 2.0][h264]-iview
```

Before a byte is downloaded, the name goes to Sonarr's own `/parse` endpoint, and if Sonarr would
read it as some other episode nothing downloads. After the scan, a grab only counts once the file
has left staging. See [filenames and importing](docs/importing.md).

## Sources

| Type | Good for |
|---|---|
| [`iview`](docs/sources/iview.md) | ABC. The default: no DRM on news and factual, no login, dates up front |
| [`youtube`](docs/sources/youtube.md) | Backfill and rescue: playlists, channels, channel searches |
| [`curiositystream`](docs/sources/curiositystream.md) | A paid subscription you already have |
| [`tenplay`](docs/sources/tenplay.md) | 10, free with an account |

A series lists its sources in order and the first to match an episode wins, so the good one goes
at the top. [Sources](docs/sources/README.md) covers how deep each is read, keeping a listing,
per-provider budgets and logins.

## Quick start

```bash
mkdir -p reefarr/config && cd reefarr
base=https://github.com/wulfftech/reefarr/releases/latest/download
curl -fL --remote-name-all "$base"/{docker-compose.yml,docker-compose.image.yml,config.example.yml}
cp config.example.yml config/config.yml
```

Put the Sonarr API key in `.env` beside the compose files, and nowhere else. The second line makes
compose use the published image:

```ini
SONARR_API_KEY=...
COMPOSE_FILE=docker-compose.yml:docker-compose.image.yml
```

`docker-compose.yml` expects the arr stack's network to be `arr_default` and the library to be at
`/media/tv`: change them there if yours differ. Then edit `config.yml`. The two paths need care:

```yaml
staging_dir: /staging                     # where this container writes
sonarr_staging_dir: /downloads/reefarr   # where Sonarr sees those exact same files
```

It's the same directory named twice, because the arr stack mounts `/media/downloads` under a different
name in each container. If they don't match, Sonarr reports a successful scan of an empty path.
Then give both directories to uid 10001, which the containers run as, and start them:

```bash
sudo mkdir -p /media/downloads/reefarr
sudo chown -R 10001:10001 config /media/downloads/reefarr
docker compose up -d
docker compose exec reefarr python -m reefarr check
```

`check` confirms the config, Sonarr and the mounts agree. The web UI is at `http://<host>:8600`.
[Setup](docs/setup.md) has the rest: building from source, updating, what a refused `config.yml`
looks like, who owns what, the containers, and how yt-dlp stays current.

Start with `max_per_run` at its default of 5 and a `run --dry-run`, which says what it would grab
and which key matched. Raise it once you trust it.

## Commands

| Command | What it does |
|---|---|
| `check` | Confirms the config, Sonarr and the mounts agree. Run this first. |
| `discover` | Sonarr series that are monitored but have no `series:` entry yet. |
| `scan` | What the platforms carry that Sonarr has never heard of. See [Scanning](docs/scanning.md). |
| `web` | The web UI. |
| `run --dry-run` | What it'd grab and which key matched. Downloads nothing. |
| `run` | Grabs them. `--tvdb 256949` for one series. |
| `run --interval 3600` | Grabs them every hour. This is what the container runs. |
| `profile` | Creates the Streaming Rip quality profile in Sonarr. |
| `fallback` | The quality fallback. `--once` for one pass now, `--dry-run` to grab nothing. |

Put `-v` before the command for a detailed log.

## The web UI

| Page | What it's for |
|---|---|
| Tracked series (`/`) | Every series in `config.yml`, what the last run found, **Run now**, and **Fetch now** on each episode |
| Manage shows (`/manage`) | What the platforms carry: shows to add to Sonarr, and sources for shows Sonarr already has |
| Add from Sonarr (`/discover`) | Series Sonarr monitors that nothing fetches, with a form for the address |
| Manual grab (`/grab`) | Paste one video's address and point it at one episode |
| Quality fallback (`/fallback`) | What the fallback grabbed, and what it's waiting on |
| Activity (`/activity`) | What Reefarr is doing now, and everything it has done lately, newest first |
| Settings (`/settings`) | Logins, budgets, and the ticks and numbers below |

No login: same trust level as Sonarr's own UI, so keep it on the LAN. See
[the web UI](docs/web-ui.md).

## Off until you turn them on

| Feature | Turn it on | What it does |
|---|---|---|
| [Download queue](docs/download-queue.md) | `queue: {enabled: true}` | Downloads in processes of their own, paced per provider and capped in time, so one upload that never finishes can't hold up the rest |
| [Stuck-file notifications](docs/notifications.md) | `notify: {enabled: true}` and `NOTIFY_WEBHOOK_URL` | One POST when Sonarr won't take a file, one when it finally does |
| [Weekly scan wiring](docs/scanning.md) | `manage.auto_source: true` | Writes the `sources:` entry for a series Sonarr already has, when a platform carries it |
| [Playback check](docs/save-checks.md) | `validate_playability: true` | A series save also checks that yt-dlp can play a video |
| [Quality fallback](docs/quality-fallback.md) | `fallback: {enabled: true}` | An x264 once an episode has waited long enough for an x265 |
| [Left-behind torrents](docs/quality-fallback.md#torrents-left-behind-in-a-qbittorrent-category) | `leftover_torrents: {enabled: true, category: …}` | The web UI lists torrents a qBittorrent category has held too long, finished or not. Reads only |
| [Episode splitter](docs/splitting.md) | `split: {enabled: true}` | Library files Sonarr has on more than one episode, cut into one file per episode by stream copy once you approve each series (with `smart_cut`, a file with no keyframe near its join too, a few seconds of it re-encoded) |
| [Episode verification](docs/verification.md) | `verify: {enabled: true}` | A series' files checked, when you ask, against TVDB's stills and descriptions: which look misnamed, and which subtitle files are another episode's; switched on, which two files are one video. A check changes nothing; a reimport you ask for puts a misfiled file on the episode it is, through Sonarr |
| [Title cards by a vision model](docs/verification.md#read-by-a-vision-model) | `verify: {title_cards: default}` and Vision Models on Settings: a gate's address, model and token, or an OpenRouter key and models | One or more vision models read each file's title card, where Tesseract can't read a drawn one |
| [Plex links](docs/web-ui.md#episode-verification) | **Sign In with Plex** in Settings, or `PLEX_URL` and `PLEX_TOKEN` | Each episode's title on a series' verification page opens it in Plex, to play it |
| [10 on Manual grab](docs/sources/tenplay.md#pasting-an-episode-on-manual-grab) | `manual_grab: {tenplay_login: true}` | A pasted address that is exactly a 10 episode's gets the 10 login, for its look-up and its download. Anyone who can reach the web UI can then fetch 10 episodes on that account. `config.yml` only |

## Things it will not do

- **Break DRM.** yt-dlp won't and neither will this. A DRM'd video fails its probe, is reported as
  `DRM protected` and never downloaded. Nothing arriving is the correct outcome.
- **Backfill 489 episodes from a source holding 11.** Set `seasons:` to what the sources hold. For a show
  numbered by calendar year, `seasons_from: 2019` (or `2019+` in the web UI) says the sources
  don't reach further back.
- **Guess.** If it can't match, it says `no-match` and leaves the episode alone rather than
  importing a promo clip as your season finale.
- **Pick the channel for you.** Which playlist or channel a series comes from is the one judgement
  call that stays a human's. The forms ask.
- **Add a series to Sonarr by itself.** Adding is always a button.
- **Grab your entire config in one go.** `max_per_run` defaults to 5.
- **Lock `config.yml` between the two containers.** A web save that lands in the same tenth of a
  second as a scan's append can lose one of them. See [config.yml](docs/config-yml.md#two-saves-at-once).
- **Work around a broken extractor.** iview's broke in February 2026 and took a while to fix.
  The loop updates yt-dlp daily, so a fix arrives the day yt-dlp releases it.

## Prior art

**[ytdl-sub](https://github.com/jmbannon/ytdl-sub)** is very good at a different job. It writes
to the library directly, so Sonarr never finds out: the episodes stay "missing" and you maintain a
second library beside Sonarr's. It suits archiving a channel, not filling gaps in a tracked series.

**[sonarr_yt-dlp](https://github.com/WillJBrown/sonarr_yt-dlp)** is the closest existing thing,
and it matches on episode title. iview's episode titles are *dates*. You can see the problem.

**A Torznab shim**, a fake indexer so Sonarr's own search drives everything, would be the cleanest
design on paper. It was left out. It needs a fake download client beside it and hands Sonarr the
decision of when a grab starts, so a dry run stops meaning anything. What it buys is a working
Search button, and the tracked-series page has **Fetch now** instead.

## Docs

| Doc | What's in it |
|---|---|
| [Matching](docs/matching.md) | The key ladder, fuzzy titles, numbering, air dates, clips |
| [Filenames and importing](docs/importing.md) | The name, the `/parse` check, the staging sweep |
| [Sources](docs/sources/README.md) | Listing depth, cached listings, providers, logins |
| [iview](docs/sources/iview.md), [YouTube](docs/sources/youtube.md), [CuriosityStream](docs/sources/curiositystream.md), [10](docs/sources/tenplay.md) | One page each |
| [Editing config.yml](docs/config-yml.md) | What the forms can save, what a save keeps, two saves at once |
| [What a series save checks](docs/save-checks.md) | The listing check, the playback check, and their 45 seconds |
| [The download queue](docs/download-queue.md) | Places, pacing, the cap, restarts |
| [Scanning](docs/scanning.md) | Manage shows and the weekly scan |
| [The web UI](docs/web-ui.md) | Every page |
| [Notifications](docs/notifications.md) | The stuck-file webhook, for Home Assistant or ntfy |
| [The quality fallback](docs/quality-fallback.md) | x264 after a wait, stalled and metadata-less torrents, the Streaming Rip profile |
| [The episode splitter](docs/splitting.md) | Files on more than one episode: finding, measuring, the rules, the cut, the approval |
| [Episode verification](docs/verification.md) | Stills, dialogue, speech-to-text and the verdicts; the check; the speech-to-text service |
| [State files](docs/state-files.md) | What's under `config/`, and how it's read |
| [Setup](docs/setup.md) | Install, ownership, containers, running it |
| [Layout](docs/layout.md) | The module map |
| [Changelog](CHANGELOG.md) | What each release changed |

## Licence

MIT.
