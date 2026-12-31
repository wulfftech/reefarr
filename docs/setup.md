# Setup

## From the published image

`ghcr.io/wulfftech/reefarr`, for amd64 and arm64. It needs three files from the
[latest release](https://github.com/wulfftech/reefarr/releases/latest) and Docker Compose 2.24 or later:

```bash
mkdir -p reefarr/config && cd reefarr
base=https://github.com/wulfftech/reefarr/releases/latest/download
curl -fL --remote-name-all "$base"/{docker-compose.yml,docker-compose.image.yml,config.example.yml}
cp config.example.yml config/config.yml
```

In `.env`:

```ini
SONARR_API_KEY=...
COMPOSE_FILE=docker-compose.yml:docker-compose.image.yml
```

`docker-compose.image.yml` puts the published image in place of the build and changes nothing else.
With `COMPOSE_FILE` set, compose stops reading `docker-compose.override.yml` by itself: if you have
one, add it to the end of the list. An override file is also the place for your own mounts: a
downloaded `docker-compose.yml` loses its edits when you download the next one.

`docker-compose.yml` expects the arr stack's network to be `arr_default`, the downloads at
`/media/downloads` and the library at `/media/tv`. Edit `config.yml`. Then give its directory and
the staging one to uid 10001, which the containers run as (see **Who owns what**, below), and start
them:

```bash
sudo mkdir -p /media/downloads/reefarr
sudo chown -R 10001:10001 config /media/downloads/reefarr
docker compose up -d
```

`REEFARR_VERSION` in `.env` picks the version:

| `REEFARR_VERSION` | What it follows |
|---|---|
| Not set | The latest release |
| `0.1` | The latest 0.1 release |
| `0.1.0` | That release only |

To update, read the [changelog](../CHANGELOG.md), then:

```bash
docker compose pull
docker compose up -d
```

A release can change the compose files too. Its notes say so when it does.

## From source

```bash
git clone https://github.com/wulfftech/reefarr.git && cd reefarr
mkdir -p config
cp config.example.yml config/config.yml
```

Put `SONARR_API_KEY=...` in `.env`, without `COMPOSE_FILE`, and edit `config.yml`. Then:

```bash
sudo mkdir -p /media/downloads/reefarr
sudo chown -R 10001:10001 config /media/downloads/reefarr
docker compose up -d --build
```

The last line again after every `git pull`.

## The API key

The API key goes in `.env` beside the compose file and nowhere else. `config.yml` is gitignored,
so you can't casually commit your library layout either. A `sonarr.api_key:` written in the YAML anyway is read only where
`SONARR_API_KEY` is unset (a CLI run with no `.env`), and each container's log says so once
per start, without the key, until the line is gone.

## When config.yml is refused

If `config.yml` isn't there, doesn't parse, is empty, or has something in it that can't be used,
the fetch loop won't start. It says why on its way out (`docker compose logs reefarr`), and Docker keeps
restarting it until the file's fixed. The web UI starts anyway and says the same thing on every
page, because a page that only renders when the config is fine is no use for fixing the config.
A loop that's already running when the file breaks carries on with the last one it could read.

Empty counts as broken. A file with nothing in it, or nothing but comments, or none of the keys the
example has (`sonarr:`, `series:`, ...), would otherwise load as every default at once: no series, no staging directory, a stack that comes up and does nothing. That is also what a file cut short by a
full disk or a killed editor looks like, so it's refused by name like any other bad file. One key is
enough: `sonarr:` on its own is a config, and so is `series: []`.

Two more are refused by name and not read as something kinder. A `recon:` block with no `manage:`
beside it is the old name for that block: rename it, nothing under it changes, and the scan's file
is `.manage.json` now. A `manage:` that is a scalar or a list is refused too, because
`manage: false` would otherwise read as the scan on with every default; when it was false the
message says to write `enabled: false` under it. A `manage:` with nothing under it reads as the
defaults.

Every amount is refused by name as well, and what was written is never said back: a word, a
`true`, a NaN or an infinity, a fraction where a whole number goes (`max_per_run: 5.9` is not 5),
and a number past where it means anything (`fuzzy_threshold` over 1, `catalogue_limit: 0`,
`manage.interval_days` under 0.01). At the top level and under `manage:`, `queue:`, `fallback:`
and a provider, a number in quotes is refused too, and the message says to take them off. A series
entry's `tvdb_id`, `seasons_from` and `min_duration` read a number in quotes as the number, as its
`seasons:` does.

A key under a block that nothing reads (`grace_dyas:` under `fallback:`, say, or anything under a
series, a source, `sonarr:`, `notify:`, `manage:`, `queue:`, a provider or `yt_dlp:`) is said in
each container's log once per start, by name and never with its value, and changes nothing: the
file still loads, so a key a newer version reads can't stop an older one. Keys at the top level
aren't checked, because config.yml can hold another tool's keys too.

## Containers

All four containers run with `init: true`, so PID 1 is Docker's tini and not Python. Two reasons
each for the first two; the quality fallback's and the episode splitter's only need the second.
In the fetch loop, a download killed by the download queue can leave an ffmpeg behind it; in the web
container, a grab-page look-up killed at its 45 seconds, or a series form's check killed when its
save's 45 run out, can leave an ffmpeg or a yt-dlp helper behind the child it started. Only a real
init reaps those. And Python as PID 1 installs no SIGTERM handler,
which means the kernel never delivers `docker stop`'s SIGTERM to it at all: without an init every
stop is a ten-second wait and then a SIGKILL. Under tini the SIGTERM does arrive, and it's the same
SIGKILL-shaped death, just without the wait.
Nothing needs a graceful stop - anything that was downloading picks up from its partial file when the
loop comes back, and a look-up is thrown away and asked again.

The web UI, the fallback and `reefarr-episodemgr` have Docker health checks, so `docker ps` says `(unhealthy)` when one
is up and not doing its job, rather than just `Up`. The web UI is healthy while it answers
`/healthz`, a page that reads neither config.yml nor Sonarr (a broken config or Sonarr down is
said on every page, and isn't a sick container). The fallback is healthy while it has written
`.fallback.json` in the last 15 minutes, the same rule its page uses to say it isn't answering,
and the `reefarr-episodemgr` container (the episode splitter and verification) likewise with `.split.json`
and `.verify.json`, each within its own window, both at once.
The fetch loop has none: between cycles it sleeps for up to an hour with nothing written, so there
is nothing to check without adding a heartbeat. Docker only marks a container; nothing restarts
an unhealthy one.


## Who owns what

All four containers run as uid and gid 10001, a user the image makes and the box needn't have.
Not root, so a process that gets out of its container isn't root on the box either; and not
the box's first login (1000 nearly everywhere), which usually has sudo, for the same reason.
That uid owns:

- `config/` and everything in it. Every state file is written as a temp file renamed over the old
  one, which needs the directory, and `.credentials.json` is 0600, so its owner is the only one
  who can read it. `config.yml` can be read by anyone and written only by 10001, which is how
  it should be: the web UI and the scan write it, through `configwriter`, and a hand edit goes
  through `docker exec`, which runs as 10001 too.
- The staging directory. Downloads land there as 10001's, 0644, in a 0755 directory. Sonarr
  imports by moving them out, so it has to be able to write that directory: a Sonarr
  that runs as root (`PUID=0`) can. One that runs as some other
  user can't, and every import fails; that needs a group the two share and a umask of 002,
  which this image doesn't set.
- The Python packages, in `/opt/venv` inside the image, so the loop's daily yt-dlp update can
  replace yt-dlp. yt-dlp's own cache (10's login tokens) is in `/home/reefarr/.cache`.

The code in `/app` is root's, so the process can't rewrite what it runs.

A file root makes there is one the containers can't replace or, if it's 0600, read: a
`docker exec -u root` that writes one, or a build from before this that ran as root. Going back to
such a build needs nothing (root reads everything), but coming forward again after it means the
`chown -R 10001:10001` above once more, with the containers stopped so nothing writes a root
file in between.

## The two paths that look like one path

```yaml
staging_dir: /staging                     # where this container writes
sonarr_staging_dir: /downloads/reefarr   # where Sonarr sees those exact same files
```

Same directory. Named twice. Because the arr stack mounts `/media/downloads` under a different
name in every container and always has.

Get these wrong and Sonarr will cheerfully report a successful scan of a path containing
absolutely nothing.


## Running it

`run --tvdb 256949` narrows a run to one series. `-v`, before the command, if you want to watch it think.

Unmonitoring a series in Sonarr pauses Reefarr for it too, no `config.yml` edit
required - checked at the series level as well as per-episode, since Sonarr doesn't
always cascade one to the other.

One series raising doesn't stop the ones after it. An option its source can't use (a
`title_regex` that isn't a pattern) or a bug in one of its sources gets that series logged by
tvdb id and drawn on the tracked-series page as `failed:` and what it raised, and every series
behind it still runs. The run still fails, with the first exception, once they
have: `run --interval` backs off, a one-shot `run` exits non-zero. So a series that stays broken
keeps the loop in backoff for all of them until its entry is fixed.

Sonarr not answering is not a series raising. Every series puts its requests to the same
Sonarr: the library lookup, what's missing, the episode list, the scan that hands a file back.
When one of them fails the cycle ends there, after one timeout, as it always did, and the rows
of the last good cycle stay on the page. A Sonarr that hangs costs the client's 30 seconds on
every request, so asking again for each of 22 series would be 11 minutes instead of 30 seconds,
and 22 `failed: ConnectionError` rows over what was there. It's where the exception was raised
that decides it, not what it is: a source's own network error (YouTube, iview, CuriosityStream)
is that series failing, and the ones behind it still run. So is the disk around the hand-back:
a staging mount that has gone stale fails the series whose file it was, not Sonarr.

## Keeping yt-dlp current

The fetch loop refreshes yt-dlp once a day in `--interval` mode and then exits,
so Docker's restart policy brings it back on the new version. A new image comes with a release, or
when you build one, and neither is as often as yt-dlp changes - hence the self-refresh. The
`watchtower.enable=false` label is there because a locally built image has nothing for watchtower
to pull. `--no-refresh-ytdlp` turns it off if
you'd rather manage that yourself.

With the download queue running, pip can't just go ahead: it would be replacing yt-dlp's modules
under a yt-dlp that's still importing them. So when downloads are going, the loop first asks pip
whether there's a newer yt-dlp at all, and on the days there isn't - most days - nothing is
interrupted. When there is, nothing new starts ("held for the yt-dlp update") until the running
downloads finish, or for half an hour at most. Anything still going then is stopped and picks up
from its partial file after the restart, its cap still counting. Half an hour because most
downloads finish in minutes, and a broken extractor, which is what the refresh is for, shouldn't
wait longer than that.
