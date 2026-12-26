# State files

Everything under `config/` that the loop or a page reads is read as if somebody had edited it by
hand, because somebody can. The staging ledger, the probe cache (`.probe-cache.json`), the
catalogue cache (`.catalogue-cache.json`), `.status.json`, the download history (`.history.json`),
`.cutoff.json`, `.progress.json`,
`.schedule.json`, the two notes the web UI leaves for the loop (`.requests.json` and `.manual.json`),
`.notified.json`, `.credentials.json`, the quality fallback's `.fallback.json` and the Run now it
leaves for it, `.fallback-asks.json`, and the episode splitter's four (`.split.json`, its history
`.split-history.json`, the page's asks `.split-asks.json` and the measurement cache
`.split-measure.json`), and episode verification's (`.verify.json` with its `reimport` block and the `stopped` ones, the page's asks
`.verify-asks.json` (check, stop, reimport, unsub and dismiss; a reimport ask is `<series id>:<file id>:<episode
id>[+<episode id>...][,<file id>:<episode id>...]`, a file going onto as many episodes as it is on
(at most 10), at most 100 files, five waiting), the cache `.verify-cache.json`, each file's print under `.verify.d/prints/`,
the text read off a file's frames under `.verify.d/cards/`,
and each series' results in `.verify.d/<series id>.json`), and the three that Settings keeps beside the
credentials file at mode 0600 (`.plex.json`, the Plex sign-in's client id, token and server;
`.bazarr.json`, Bazarr's address and key; `.vision.json`, the vision models and their secrets), are each read a field at a time, and a value of the wrong
kind is no value: a word where a number goes, a number where text goes, a date that isn't one, an
infinity or a NaN, a number wider than any real one, half of a character. The rest of the file is
kept. A result row with a bad season is left off the tracked-series page and its neighbours stay; a
cached probe or listing with anything wrong in it is dropped whole and asked for again, which is
what never having cached it costs (so is a measurement of a file the splitter keeps, which is
measured again, and a file's scores or print that verification keeps, which is decoded again; a frame
of its text with something wrong in it is read again, and the other frames stay); a note for the loop that isn't what the page writes (a "Run
now" for a series that isn't a number, a pasted address that isn't a web address, an approval
whose digest isn't 64 hex digits) is not acted on; a note for the loop that isn't what the page writes (a "Run
now" for a series that isn't a number, a pasted address that isn't a web address) is not acted
on. Reading never deletes or rewrites the file and never logs about it, because the loop looks at
some of them every few seconds. The next save writes back what could be read. The download
queue's files are read this way too (see [the download queue](download-queue.md#restarts-and-the-file)), numbers and NaN
included.

A time that parses and is still no time this program wrote is held to what reads it. Everything
the program writes is UTC and says so. The snapshot's `updated` is subtracted from the clock to
decide whether the loop has gone quiet, so one with no zone ("2026-09-29T10:00:00", a date on
its own) reads as no time at all, which is stale: the strip shows the loop idle until its next
write. A probe failure dated more than a day ahead is asked about again: dated ahead, it would
never come to be `probe_retry_days` old, and the video would stay refused. A cached listing
dated more than a day ahead is dropped for the same reason, and the source is listed again.

They are opened the way the download queue's file is: a regular file and nothing else, so a FIFO
left under the name is an empty file and not a page view that waits for good. The one difference is
a symlink to a regular file, which is followed (a Docker secret mounted under a state file's
name works) where the queue's file refuses a link. The whole of a file is still read.
The stored scan (`.manage.json`) is opened the same way, on every cycle of the loop and every page
that draws it, and so is `config.yml` by `Config.load`: a FIFO under the scan's name is a scan that
has never run, and one under `config.yml`'s is a config that can't be read, said as one. The one
read of `config.yml` that isn't is the web UI's editor's own, when a save opens it to edit it. The
stored scan is the one file here that does log what it left out: once, in counts, per state of the
file (see [Scanning](scanning.md)).


`.status.json` has one writer, the fetch loop, which reads it once and writes the whole of it back.
There is no lock on it, so a hand edit made while a cycle runs, or a second loop on the same
`config/`, is written over.

Everything the loop remembers lives beside `config.yml` in `config/`, gitignored with it: the
caches, the staging ledger, what's been notified, the web UI's notes to the loop. With the
download queue on there are three more, `.downloads.json`, the `.downloads.d/` directory and
`.downloads-asks.json`. If you move the fetch loop to another box, they go with the rest. Lose
`.downloads.json` and what was queued is forgotten, along with which videos were being skipped;
the next scan queues what's still missing again.

`.requests.json` holds a note per series asked for, keyed by TVDB id, and one more under `every`
while a run of every series is waiting (the tracked-series page's strip). A key that is neither is
no note. `every` with a value that isn't the page's is still an ask, one with no time to it: the
key is the ask. Claiming the series' notes leaves it in place, and only the loop's own claim of it
takes it out.

`.history.json` is what each download came to (imported, Sonarr wouldn't take it, failed, killed
over the cap, refused before it started) for the last fourteen days, at most 2,000 of them. It is
the only record of an episode landing once the next run stops wanting it, and the tracked-series
page counts its last 24 hours from it and draws each row's last fourteen days. The loop writes it as each download ends, the inline ones
and the queue's alike, and so does a one-shot `reefarr run` beside the loop; each write holds an
flock on `.history.json.lock` beside it, so two at once wait for each other instead of one losing
the other's event. The lock file is empty and never written; delete it whenever, and the next
write makes it again. The web UI only reads the history. A bad event is left out and the rest are kept;
a file that can't be read at all starts again from the next download, with its `started` time
saying so, and the page counts from there. Lose it and the page's counts start again the same way.
