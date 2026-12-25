# Being told when it's stuck

The stuck-file note on the tracked-series page only works on somebody who opens the tracked-series
page, and in its first two days that happened once. Five days of a 685 MB file sitting in staging
was never a problem anybody went looking for, so now it comes to you: one POST to a webhook the
first time a file gets stuck — a grab that ended `unimported`, or a leftover the sweep couldn't hand
over — and one more when it finally leaves staging. Not one an hour. A slow import that's still
going (`not confirmed yet`) isn't stuck and says nothing, and a dry run says nothing at all. A
single-series run (`--tvdb`, or **Run now**) still tells you about its own grab; leftovers wait
for the next full cycle, because only a full cycle sweeps. With the download queue on, a run
doesn't make the grab, so it doesn't send that message either: the queue does, when it next looks
after that download ends with its import stuck, whenever that is. Same message, `found_by: import`,
series and episode filled in.

It's off, and it takes both halves to turn on: `notify: {enabled: true}` in config.yml, and
`NOTIFY_WEBHOOK_URL` in the `.env` beside docker-compose.yml, then `docker compose up -d` so the
container actually gets it. The address never goes in the YAML. A Home Assistant webhook id is a
password that happens to look like a URL, so is an ntfy topic on the public server, and this repo
is public. Nothing logs it either, including the bits of it requests and urllib3 like to quote back
in their error messages. Toggling `enabled` counts from the next cycle; a new address needs the
`up -d`.

`reefarr check` says whether it's on and whether the address is set, and that's all it says.
Run it in the fetch loop's container — `docker compose exec reefarr python -m reefarr check`
— because that's the only one that gets the variable. Asked in the web container you get the same
line back, and there it means nothing: that one never sends and is never given the address, so it
says "not set in this container" whether or not the fetch loop is sending fine.

| Receiver | `NOTIFY_WEBHOOK_URL` | What arrives |
|---|---|---|
| Home Assistant | `http://<ha>:8123/api/webhook/<webhook_id>`, from a webhook trigger | the JSON below, as `trigger.json` |
| ntfy | the **topic** URL — `https://ntfy.sh/<topic>`, or your own server's | a notification with a real title and message |

ntfy is the awkward one. JSON posted to a topic URL comes out as a notification that *is* the raw
JSON, and ntfy's JSON mode wants the root URL with a `topic` field in the body, which is no use to
Home Assistant. So the one POST also carries three headers Home Assistant ignores — `X-Title`,
`X-Template: yes` and `X-Message: {{.message}}` — and ntfy v2.10 or newer builds the notification
out of the body itself. An older ntfy gets the title right and shows the JSON as the message.

A topic that needs a login takes it in the URL, as ntfy's `?auth=` parameter, because the URL is
the only thing this sends. That parameter is **not** the token. It's the whole `Authorization`
value — `Bearer tk_…` — base64'd with the `=` padding stripped, and a bare token pasted there
gets a 401 every cycle.

```json
{
  "event": "stuck",
  "file": "Planet America - S2026E23 - Socialist States of America [WEBDL-720p][AAC 2.0][h264]-iview.mkv",
  "detail": "Sonarr didn't import it after 2 scan(s) — Sonarr says: Not an upgrade for existing episode file(s); it's still in staging",
  "found_by": "import",
  "series": "Planet America",
  "episode": "S2026E23",
  "tvdb_id": 256949,
  "title": "Reefarr: Sonarr won't import a file",
  "message": "Planet America - S2026E23 - … .mkv: Sonarr didn't import it … Nothing deletes it — look at it in Sonarr's manual import, or remove it by hand."
}
```

`event` is `stuck` or `cleared`. `found_by` is `import` for a grab that just failed to hand over
and `sweep` for a leftover. The sweep only has the file name to go on, so a leftover arrives with
`series`, `episode` and `tvdb_id` null — the name says which show it is, if you read it, but
nothing here pretends to have looked it up. `episode` is Sonarr's numbering, not whatever the file
name was written with. `detail` and `message` are capped at a thousand-odd characters, because
Sonarr's reasons are joined with no limit and a receiver that refuses one oversized message would
otherwise refuse it every cycle, forever, in front of everything else. `cleared` only means the
file left staging. That's what Sonarr importing it looks like, and also what you deleting it looks
like; it can't tell which, so it doesn't pretend to.

It can't cost a run much, and what it can cost has a ceiling. It sends after the run has saved
everything else and the progress strip has gone back to idle, every error is swallowed and logged,
and the first failure stops sending for the rest of the run — a dead endpoint and thirty stuck
files cost one timeout, not thirty. The timeout is five seconds to connect and five for each read,
which a receiver dribbling its answer out a byte at a time would never trip, so each POST also gets
ten seconds all told, and a run's POSTs get twenty between them. A stuck file that hasn't gone by
then goes next cycle; a `cleared` that hasn't is dropped (see below). A POST that runs out its ten
seconds counts as a failure and is left to finish on its own, and nothing else is sent until it
has, so a receiver that never finishes answering holds one connection, not one a cycle. Only the
status code is read, never the body. So the worst a notification can add to a cycle is about half a
minute. The download queue's message for a stuck import goes through the same sender with the same
twenty seconds, sent between runs rather than at the end of one, and never while a run is sending
its own. Nothing counts as sent until the receiver says 2xx, so a stuck file that didn't go goes
again next cycle instead of being quietly written off. A redirect is a failure too: requests
follows a 301 by turning the POST into a GET with no body, and the far end says 200 to having been
told nothing. An `http://` address behind a proxy that bounces everything to `https://` is the
usual culprit, and the fix is the address it bounces to.

Home Assistant answers 200 to a POST at almost any webhook address, so two mistakes are invisible
from here and cost you every message, because a 200 is recorded as sent:

- **A typo in the webhook id.** HA logs "Received message for unregistered webhook" at INFO, and a
  default install only shows WARNING and up. While you set this up, raise just that one logger in
  HA's configuration.yaml; `default: warning` keeps everything else where it was:

  ```yaml
  logger:
    default: warning
    logs:
      homeassistant.components.webhook: info
  ```

- **A local-only webhook reached from outside the LAN.** That's the webhook trigger's default, and
  a request through the Nabu Casa cloud URL counts as outside. HA drops it with a WARNING,
  "Received remote request for local webhook". Use HA's LAN address, which is what the fetch loop
  can reach anyway.

`config/.notified.json` remembers what's been sent, and forgets a file once it's left staging, the
way the staging ledger does. So `cleared` gets one go at most, and if the endpoint's down that
cycle, or the twenty seconds run out first, it's gone: a file leaving is news, not a problem. It
goes only once that forgetting has been saved, so while `/config` can be read and not written it
waits, rather than going out again every hour.

A `stuck` doesn't wait. With `/config` full, or its mount gone read-only, none of the run's saves
can be written. Each one says so in the log by name, the rest are still tried, and notify still
sends, because that's exactly when nobody is looking at staging. The run still counts as failed,
so the loop backs off. With nowhere to write down that a `stuck` went, the loop writes it down in
memory instead, for as long as the process lives. Each stuck file is said once, and again only
after a restart, if `/config` still can't be written by then: one message a restart, not one a
cycle. Only a message the receiver answered 2xx to goes in, so one that failed still goes again.
When `/config` can be written again, what was said meanwhile is written down with the next save and
nothing repeats. A file that leaves staging while it can't be written is forgotten without a
`cleared`, because that only goes once the forgetting is saved. A one-shot `reefarr run` has no
memory to keep, and says a stuck file again on every run it can't save. A **Run now** pressed
meanwhile waits for the disk too. A request that can't be cleared isn't run, because it would come
straight back and run again after every series.

Forgetting a file once it's left also means `cleared` believes an empty staging directory. If the
disk behind `/media/downloads` doesn't mount, Docker creates the missing `/media/downloads/reefarr` as an
empty directory and mounts that instead, and from inside the container that looks exactly like
Sonarr taking every stuck file at once. (Docker makes that directory root's, so every download into
it fails too, on permission.) You get a `cleared` for each of them, and a `stuck` for
each again once the disk is back. A false all-clear arriving in a batch is worth checking the mount
for. `.notified.json` keeps forgetting while notify is switched off, too, and sends nothing while
it does, so turning it back on after a month doesn't get you a month's worth of `cleared` for files
you'd long since stopped caring about. A stuck file is keyed by its mtime as well as its name,
because the stuck message's own advice is "remove it by hand" — do that while the episode's still
wanted and the next cycle downloads it again under the very same name, and if Sonarr refuses that
one too, it's a new stuck file and you hear about it. Lose `.notified.json` and you get told about
each file still stuck once more, which is the right way round. Turning this on with files already
stuck sends one message for each of them on the next full cycle.
