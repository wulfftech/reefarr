# Layout

```
reefarr/
├── __main__.py       the CLI: check, discover, web, scan, profile, run, fallback, split, verify, episodemgr (and fetch-one, probe-one and check-one, hidden)
├── config.py         yaml in, secrets from the environment
├── configwriter.py   the only thing that writes config.yml back out (ruamel; comments survive but for a few it drops)
├── discover.py       sonarr-monitored series with no config.yml entry
├── manage.py         the other direction: what a platform has that sonarr doesn't
├── catalogues.py     a whole platform's list of shows (not episodes — see manage.py)
├── statefile.py      how the state files under config/ and config.yml are read (a regular file and nothing else); for a state file, a bad value is no value and the rest is kept
├── statuscache.py    last-run outcome per series, for the web UI's tracked-series list
├── history.py        what each download came to, for a fortnight: the page's last 24 hours
├── cutoffcache.py    how far each series is below its quality cutoff, loop -> web UI
├── progress.py       live "what the run is doing now", loop -> web UI
├── schedule.py       when the loop last ran and when it goes next, loop -> web UI
├── runrequest.py     "run this one now", one of three channels pointing web UI -> loop
├── manualgrab.py     ...another: one pasted URL, pointed at one episode by hand; its look-up runs in a child
├── downloads.py      the download queue's file, and the third channel: cancel, try it again
├── pump.py           ...and what runs the queue: start, pace, cap and reap the downloads
├── fetchone.py       one queued download in a process of its own, killed at the cap
├── fallback.py       the quality fallback: an x264 once an episode has waited long enough for an x265,
│                     and clearing magnets stuck at "downloading metadata"
├── leftovers.py      torrents left in one qBittorrent category too long: asks, and only asks
├── health.py         Docker's health checks for the web UI, the fallback, the splitter, verification and both together
├── split/            the episode splitter: library files on more than one episode, cut one per
│                     episode once their series is approved (find.py: which files; measure.py:
│                     black, silence and keyframes around each join, and their cache; rules.py:
│                     where each file is cut, by its series' rule; cut.py: the cut by stream
│                     copy, the held copy, and the check of every piece; smart.py: what a smart
│                     cut can match and how its parts join, and smartcut.py: one piece re-encoded
│                     to its first keyframe and copied from there; smartavi.py: the same for MPEG-4
│                     with B-frames in an AVI, by counting frames; state.py: .split.json,
│                     its history and the page's asks; pictures.py: the pictures either side of
│                     each cut; daemon.py: the reefarr-episodemgr container's splitter turn; flow.py: one
│                     approved file through Sonarr, put back and carry on)
├── verify/           episode verification: a series' files checked against TVDB's stills and
│                     descriptions when the page asks. stills.py: keyframes against stills;
│                     dialogue.py: subtitles and transcripts against descriptions; stt.py: the
│                     speech-to-text client; same.py: a season's files compared with each other;
│                     verdict.py: scores to verdicts; state.py: .verify.json,
│                     its asks, its cache and each series' results; daemon.py: the reefarr-episodemgr
│                     container's verification turn; reimport.py: a reimport job, a file put on the
│                     episode it is, through Sonarr
├── web/              the tracked-series / discover / add-series web UI (`reefarr web`); splitpage.py draws the Episode splitter's two pages, verifypage.py Episode verification's, activitypage.py Activity's, sameorigin.py which requests are answered, banners.py what a button's banner may say
├── validate.py       is the show really behind that address, asked before a save, in a child
├── playability.py    ...and will yt-dlp play it (validate_playability, two probes a save)
├── sonarr.py         the handful of API endpoints that matter
├── sources/          iview, youtube, curiositystream, tenplay (10), and a registry to add more
├── providers.toml    what the code knows about each provider: its name, pacing, hosts, login's
│                     environment variables, TVDB networks and season numbering. A new provider
│                     is a class in sources/, a line in its registry and an entry here;
│                     providers.py reads it
├── ytdlopts.py       the short, closed list of yt-dlp options a source may set for itself
├── credentials.py    logins for sources that need one — not config.yml, not rendered back
├── dnsfallback.py    config.yml's dns_fallback: names the box's DNS won't answer, looked up over HTTPS
├── cataloguecache.py a source's episode listing, reused for its catalogue_ttl_hours
├── probecache.py     what a probe learned about a video, so it isn't asked again every run
├── matcher.py        date > hint > title > fuzzy
├── nearmiss.py       what a "no source has it" episode came nearest to, and the title_strip that would fix it: words only
├── numbering.py      a printed S1E1, believed only when the same title names the show
├── naming.py         the filename, which is the whole trick
├── downloader.py     yt-dlp, wearing a hat
├── staging.py        sonarr's in-tray, and a grab only counts once the file has left it
├── notify.py         one POST when a file gets stuck in staging, one when it leaves
├── plex.py           each episode's link to play it in Plex, for the verification page
├── plexauth.py       signing in to Plex from Settings, and the account's server
└── runner.py         the loop
```

Beside it: `tests/` is the suite (`tests/fixtures/` holds recorded listings), and `tools/` is
what a person runs by hand:

| Tool | What it does |
|---|---|
| `probe_cs_seasons.py` | Reads the stored scan |
| `mutate.py` | Proves a test pins a behaviour by breaking the code one way at a time |
| `preflight.py` | Tries code about to be deployed against the box's real `config/` before anything there changes |
| `measure_matching.py` | Counts, read-only on the box, what two proposed matching changes (a sibling veto for the fuzzy pass, and refusing a tie in the date pass) would change |
| `measure_tenplay_halves.py` | Counts what `split_at_break` would cut on one 10 show |


