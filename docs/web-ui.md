# The web UI

## The rail

The rail down the left (a bar across the top on a narrow screen) links every page. Three of its
links count what waits on their page:

| Link | Counts |
|---|---|
| **Manage shows** | Shows new at the last scan that are still on its worklist, less any added from the page since. The page itself asks Sonarr and takes off a show added there some other way; the count doesn't ask Sonarr, so it keeps one until the next scan |
| **Quality fallback** | Episodes past their grace period and still missing, the page's own table |
| **Episode verification** | Files that look like another episode or carry another's subtitles |

Each comes from the state file its page reads, by that page's own rule. A count that wants
somebody (the last two) has an alert mark and warning ink; new shows don't. A count of none
isn't drawn, one past 99 says `99+`, and the number's meaning is in the link's tooltip and its
accessible name. On the top bar only the two warning counts are shown, and on a phone they sit
on the icon's corner. A config.yml that can't be read names none of those files, so its page has no
counts. Reading the stored scan for this on every page costs about as long as Manage shows'
own read, around 11 ms for a 1,600-show scan; the rows the Manage shows filter fetches as you
type draw no rail, and don't pay it.

## An address with nothing behind it

An address no page has, or a page asked for a series that isn't there, answers 404 with the rail and
strip of any other page and links to **Tracked Series** and **Manage Shows**. It never repeats the
address, because a link could put any words in one.

## Tables in a narrow window

Below 1100px a table that no longer fits scrolls sideways in its own box rather than moving the
page (the tracked-series table from 1280px, since it has the most columns), and the edge with more of the table past it fades out, so a column off to the side shows
it's there. The fade needs the page's script; without it the table still scrolls. In that band a
table's head doesn't stay at the top of the window as it does on a wider one: a box that scrolls
sideways can't also let its head stick to the page. Below 560px tables
stack, a block per row.

## Manage shows

**Manage shows** (`/manage`; `/recon`, which it used to be, redirects and keeps whatever search
and sort a bookmark was saved with) shows what the last catalogue scan found; see [Scanning](scanning.md). It reads the stored report rather than scanning on page load, because a scan walks
a whole catalogue and a page that did that on every refresh would be a way to hammer ABC by
holding down F5.

Three sections, in page order:

| Section | What's in it |
|---|---|
| **Track shows from Sonarr** | The series Sonarr monitors that no source fetches. Collapsed on arrival, its summary carrying its count, because it isn't the worklist you came to the page for. It reopens itself when you use it: sorting that table or pressing a button in it doesn't shut the list you're working down |
| **Add a second source** | The series already tracked that another platform also carries. A table like the rest of them, showing what the platform calls the show beside what your library calls it, because you are the last check that they are the same show |
| **Add from sources** | The worklist: everything Sonarr could take |

That last one is one table for every platform, a hundred rows to a page, with nothing held back.
What turned up since the last scan is at the top of it, each row marked with a *New* pill; the
rest follow sorted by source and then by name, so a platform's rows start where its name sorts
rather than wherever the biggest source runs out. Arrivals had a collapsible section of their own
above this table until they were merged into it - which meant two lists of shows that could both
be added, the second missing however many rows the first had taken, and a sentence under the
heading explaining the difference.

The filter runs as you type, and it runs on the server: the list is paged, so most of a real
catalogue is not in the page being looked at and a filter over the rendered rows would only ever
search the hundred on screen. What comes back is the same fragment the page embeds, so a row can't
gain a link or lose a button depending on how it arrived, and with JavaScript off the Filter
button is an ordinary GET that does the same thing. Every page link and every row button carries
the search and the page you were on - add a show from page six and you come back to page six. The
page is a worklist, so it lists **only rows Sonarr could take**: films and name-ties stay in the
stored report for the resolve cache and for `scan --all`, but no button here could act on them, so
they are not shown.

Every row carries a TVDB column with TVDB's own name for the show, linked to its TVDB entry in a new
tab. The column sits in dim ink; where that name disagrees with the catalogue's, that one name is
lifted to full ink and called out for a screen reader - the one cheap check against a wrong match,
and it needs the rest of the column dim to be worth anything. Case and quote style are folded and
punctuation isn't, because iview's *Play On* resolving to TVDB's *Play On!* is exactly
the error worth seeing.

**Track shows from Sonarr** adds two columns Sonarr already knows: Missing and Cutoff Unmet, sorted
highest-missing first, so the series actually costing you something lead. Every column sorts, by a
link in its header. Missing is asked as the page renders; Cutoff Unmet can only be asked
library-wide, and that one query took Sonarr 29 seconds on an instance of a few hundred series - the whole of
what a /manage load used to cost - so the fetch loop asks it once a cycle, leaves the answer in
`/config/.cutoff.json`, and the page says how old it is. Before the loop has answered once, that
column is em dashes. Where `sonarr.web_url` is set, the series name links to its record in Sonarr -
that key is optional and ships unset, and it is never derived from `sonarr.url`, which is the
address the containers use and may carry a proxy login. Set it on the **Settings** page rather
than by hand.

The two Sonarr-side sections each have a button that writes the `sources:` entry. Those rows are
kept out of the add-to-Sonarr worklist, because Sonarr has them already and an Add button there
could only ever answer "already in Sonarr under a different name" - and so is every other row that
resolved to a series Sonarr has, offered as a source or not. The page asks Sonarr what it holds on
every load, so removing a series is enough on its own to withdraw the offer; if Sonarr is down,
those sections are simply absent and the rest still renders.

**Add from Sonarr** (`/discover`) is the same question from the other end: series Sonarr monitors
with no `sources:` entry, a hundred to a page with a filter by name. Its whole job was to make you paste an address - so where the last scan
resolved one to exactly that series, the row gets a button instead of a form, and the form stays
for everything else.

## Manual grab

**Manual grab** (`/grab`) is for the gaps nothing can close on its own. Paste a video address and
it says what the address turned out to be - real title, length, when it was posted - then guesses
which series and which episode, with both changeable before anything is fetched. It pulls that one
video, once, names it for the episode you chose and hands it to Sonarr the same way a run does.

It exists because some episodes are not on any channel worth pointing a source at. Mr Men's "Mr
Dizzy" is the worked example: the official channel carries 27 of that series' 28 episodes and has
never carried that one, and the only upload of it sits on a stranger's channel that would drag two
hundred unrelated videos in behind it the moment it became a `sources:` entry. So this is not a
source and is not shaped like one - it enumerates nothing, no scan sees it, and it never runs on
its own.

Every series Sonarr has is offered, not just the ones Reefarr tracks: a manual grab is a file,
and a series needs no source here to receive one. The episode guess has no threshold, because
`fuzzy_threshold` is the bar for acting on a title *unsupervised* and this is the opposite - "Mr
Men, Mr Dizzy" against "Mr Dizzy" scores 0.696, under the line a run may act on alone and a
perfectly clear answer to somebody looking at both names.

Nothing about it is kept per series and nothing reaches the status cache, because an entry there
is a claim about what a source found and no source found this. What is kept is the last few
outcomes, which is not a history - it is the only place a download that failed after you navigated
away would otherwise be visible, the alternatives being the container log and a gap in Sonarr.

Two things it does that a scheduled run does not. It tries each YouTube player client until one
answers, because the default is refused for Made for Kids videos with "This video is not
available" - which reads as a video that has been taken down and is not one; the client that
answered travels with the grab so the download uses the same one. And it spends no part of
`max_per_run`: that budget stops a cycle storming a provider, and one deliberate grab is not a
storm. The DRM check is not skipped, and never will be.

A pasted address is given no login, so a 10 episode, whose playback answers nobody who isn't logged
in, fails its look-up here unless `config.yml` has `manual_grab.tenplay_login: true`. With that on,
an address that is exactly a 10 episode's is looked up and downloaded with the 10 login, and its
look-up is one probe rather than one per player client. A 10 address that is refused without the
login says what it went without: no login set, the switch off, or an address the login doesn't go
to. Which addresses count, and what turning it
on opens, are in [10](sources/tenplay.md#pasting-an-episode-on-manual-grab).

Queued means written. If `/config` is full or read-only the page says nothing was queued
(HTTP 500), the way Drop it says a grab is still waiting, instead of showing the Queued banner
over a queue that is empty.

The look-up has a clock on it. Each client's probe gets a 10-second socket timeout and none of
yt-dlp's retries, and the paste as a whole gets 45 seconds, over all five clients together, so a
host that hangs costs one wait and not five. That total is a real wall clock and not another socket
timeout: DNS, a server that drips a byte at a time, or one that never stops sending never trips the
latter. So the probe runs in a child process (`reefarr probe-one`, which nobody types and which
reads no config; a request on its stdin that isn't one ends it with exit 2 and nothing on stdout),
and at 45 seconds the web process kills the child's process group and the page says the address was
slow or unreachable and that nothing was queued (HTTP 504), rather than saying nothing could read
it. A child, not a thread, because a thread cannot be stopped from outside: an abandoned probe runs until it ends on its own, and a host that answers and then streams a page without end keeps it, and its memory, growing for as long as the host cares to send. A killed child gives back
its memory and its connection, so nothing a host does outlasts the 45 seconds. The child hands back
only the handful of fields the page reads (title, length, date, id, format, DRM flag), as one line
of JSON. It also ends itself if it grows past 512 MiB (where the container's `/proc` can say how big
it is), because a fast link fills a lot of memory in 45 seconds, and it ends itself about ten
seconds past the budget if the web process that started it is gone.

A refusal and a look-up that fell over are worded differently. When something read the address
and said no, the page says "nothing could read that address" in yt-dlp's own words (HTTP 400): a
host that answers with a redirect to a `file://` address is that, and it reads as the refusal it is
(the file is never read). When the look-up itself broke, because its child could not be started,
died, or printed something that is not an answer, the page says the look-up stopped, that nothing
was queued and that the log says why (HTTP 502), with no verdict on the address, since the fault
is not in what was pasted. That includes anything that is not yt-dlp's to say: a missing
dependency, a full temp directory, a bug in an extractor. Those are not turned into a refusal, and
the traceback stays in the log rather than on the page. One outcome does name the address: a host
that sends more than the child will hold (512 MiB) gets "that address sent more than a look-up
will hold, so it was not read" (HTTP 502), because that one is the host's doing.

The probe's own log lines (`could not probe <address>: ...`, once per player client, and the
traceback when yt-dlp raises) and the runner's line for a queued paste that fails mask what a pasted
address can carry: a `user:pass@`, a query and a fragment show as `<hidden>`. Scheme, host and path
stay. yt-dlp's own text is masked as well, and it does not repeat the query as it was written. It
puts a "video id" in front of its error, and that is whatever follows the address's last `/`, cut
at the last `.` and percent-decoded, so a JWT loses its signature to the dot and `%3D` comes back as
`=`. The masking looks for that form too. The reason the page shows is not masked. Once a queued
paste's download has started, its log lines (yt-dlp's own error text, `download failed for ...`) name
the address the way any download's do.

Past four look-ups running at once a paste is turned away at once instead of starting a fifth (HTTP
504, and the page says to try again in a minute), and the log says how many are running and for
which host (the host only, never the rest of the address). The four places are shared with the
series form's checks, which run in the same kind of child (see [save checks](save-checks.md#a-saves-checks-run-in-a-child)),
so four is what the web container's children come to between them. That cap can be filled on
purpose: the web UI has no auth, so any page in a browser on the LAN can send four look-ups to a
host that never answers, and while it keeps doing so every paste on this one page is turned away
as busy, and every source a series save would check reads "not checked - other checks are already
running" on its row, a warning that Save anyway saves past. That isn't "could not be checked", which
only a check that started and gave no answer says, and which refuses the save. Each of those places
is free again when its 45 seconds are up, so the lockout lasts only as long as the pasting does;
nothing needs a restart, and the web process holds none of what the hostile host sent.
45 is under the minute a reverse proxy usually gives a response, and well over the seconds a healthy
paste takes, including one where the default client refuses and android answers. A look-up's
child is started the way a series form's check child is, which costs about two seconds before the
network matters, half a second of it importing yt-dlp (see [save checks](save-checks.md#a-saves-checks-run-in-a-child)).

With the download queue on, a grab still gets every check here, and then goes into the queue
rather than downloading on the spot: at the front, ahead of anything a scan or **Run now** put
there, and past the queue's limit if it's full, because a person is waiting on it. What it isn't
spared is the queue's manners. It waits out its provider's gap, the provider read off the
address's own site, counts against that provider's `max_concurrent`, and is killed at the cap like
anything else. It shows under Downloads while it runs, and its result lands under Recent manual grabs when
it's done. A second paste for an episode that's still waiting replaces the first, since the later
choice is the one you meant; one for an episode that's already downloading is refused, with how
long it has been going and when the cap stops it.

## Episode splitter

**Episode splitter** (`/split`) is the episode splitter's page (see [the episode
splitter](splitting.md)): what it is doing now, the files that stopped, the series it found on
more than one episode, its mapping problems, the history of every file it finished, and its log.
A stopped file is a red banner above the title, and its row in Needs attention has **Put it back**
(the held copy is imported for all of the file's episodes again) and **Carry on** (the series goes
on to its next file once the stopped one's episodes have files). The page reloads every 30 seconds
while the splitter measures or splits.

The Series list shows only series that want somebody: a proposed file that is not approved, left out
or done, or a series that has stopped part way. The rest (approved and waiting or being split, nothing
to split, done, a wrong mapping, or not measured yet) are left off until **Show all** (`?show=all`) is
pressed; the Library line counts every series either way, and the heading counts the series shown (`Series · 43`).

A series' page (`/split/<series id>`) has the series' state and counts, **Withdraw Approval** while
one stands, **Refresh**, the rule form, and the proposal, 25 files to a page with the ones that want
a look first (a piece that opens with a lead or a stretch, or whose first seconds are re-encoded by a
smart cut, then the cuts furthest from where the rule aimed). Each file lists the episodes it would
be cut into, by number and title, with where each starts and ends in the file and how long it is,
each cut's time and black, and the pictures either side of it.
Below it, the files not proposed and why (with the episode titles they are on), the mapping problems, and that series' history.

**Selecting files.** The proposal is a list with a checkbox a file, unticked, and a select-all box in
the head (drawn once the page's script runs; it takes the files on the page shown and no others). A
bar above the table, which stays on screen as the rows go by, has **Split Selected** and **Ignore
Selected**, each with the count of files ticked once the script runs and off while none is. Without
the script the boxes and buttons still work, and pressing a button with nothing ticked says so. A
file already approved shows **Queued** (or **Splitting**) in place of a box. Files neither ticked nor
ignored stay proposed for later.

**Split Selected** asks the splitter to approve each file ticked, as the page drew it: the box
carries the file's id and its own digest (`file=<id>:<digest>`), and a file whose digest has moved
on since is not asked for; the page says the proposal changed and draws the new one. A request is
at most 500 files, and each is one ask in `.split-asks.json`, left in one write. The splitter checks
each digest again before it records anything (see the splitter's doc).

**Ignore Selected** adds the files ticked to the series' `leave_out` in config.yml in one write,
and they move from the proposal to the **Ignored** list below it, which has the same boxes and one
**Restore Selected** that takes them out of `leave_out` again. An ignored file is not offered, and
one that was already approved drops out of the approval. A series Sonarr gives no TVDB id has no
rule of its own to write to, so it has no Ignore. The old `/split/<id>/leave_out` address is gone.

**The rule form** saves `split.series.<tvdb id>` in config.yml, through the loader's own checks
first: two_cuts without an `at`, a gap that holds nothing, or a number out of range is refused by
name and nothing is written. Only what differs from a series with no entry is written, so `middle`
with nothing ignored is no entry at all. The rule form does not carry `leave_out`: the entry's
ignored files stay as they are.

Every button but the rule form, Ignore Selected and Restore Selected leaves an ask in `.split-asks.json` for the splitter, which takes
them within a minute, and none is left while the splitter is switched off: the page says to switch
it on under Settings first. A picture is served only when `.split.json` lists it for that file and
that cut, from a name made of the file id, the join and one word.

## Episode verification

**Episode verification** (`/verify`) is episode verification's page (see [episode
verification](verification.md)): what it is doing now, whether speech-to-text is on, the series
picker, the checks asked for and the one in hand, every series checked with its counts (the ones
with something to fix first), and its log. The picker is the series the container last listed
from Sonarr: a box that lists the ones holding what you type, each with its files, by mouse or by
the arrow keys and Enter. **Check Series** and **Open** wait until one is picked. Without a script the
whole list is there to pick from. **Check Series** opens a dialog of the ways of checking Settings offers, its
Default ones ticked, with how long the check would take with what is ticked, worked out again
as each box changes ([settings](verification.md#settings)); its **Check** asks for the series'
seasons from 1 on with those ways, and is disabled with none ticked. Without a script **Check
Series** asks straight away, with Settings' defaults. **Open** goes to the series' page. The page
reloads every 30 seconds while a check runs.

The Checked table has each series' **Correct**, the share of its episodes that match, in green at
95% and up, amber from 80%, red below; and its **Methods**, every way any of its seasons was
checked.

A series' page (`/verify/<series id>`) has what it is doing for that series, the counts from its
last check, a season select with **All** first and **Check** (all of the series, or one season with
files, each option carrying its files for the dialog's estimate; **Check** opens the same dialog),
and **Stop** while a check of it is in hand or waiting. Then a region per season checked that has
rows to show, its episodes counted in its heading: what to fix first (looks like another episode,
then another episode's subtitles, then a file that is the same video as another episode's or on more
episodes than it has the length of, then can't tell, then matches). A series with anything to fix opens on **Mismatch Detected**, which
leaves out the rest and leaves the select only the seasons that have one; **All** shows every
row, with a season that has nothing to fix closed unless it is the only one, so a long series'
matches are not laid out or their pictures fetched until opened. SpongeBob's page was 1.6 MB and
1,852 pictures with every season drawn open. The table has one row for each file. A file on two episodes (a two-story file) is one row
naming both, in episode order, with the worse of their verdicts on it and each episode's own verdict
and evidence inside it. Each episode is two rows: its title (a link into Plex, once signed in) and
its synopsis as written, across every column from **Resolved Episode** on, then its evidence
under the column heads. The **Episode** cell spans both, with the ident, the file and its run time.
Under **Resolved Episode** is the synopsis of the episode the file looks like, where that is
another one. The counts above the table stay one for each episode.

A row has its verdict and what it rests on (a match by the subtitle file alone says so), then a
**Still**, a **Title Card**, an **Audio** and a **Subtitles** column. Each of those four shows:

| Cell | Meaning |
|---|---|
| **Match** | That kind of evidence says the file is the row's own episode |
| **Mismatch**, with the episode it says | It says another episode (both, where it named a file's two stories) |
| A dash | It can't tell |
| Nothing | It wasn't taken |

Evidence that disagrees makes the verdict **Unable to Determine**, with each column
saying which way it went (SpongeBob 3x06's still matched, and its card, rightly, said 3x05).
Hovering a column shows what it rests on:

| Evidence | On hover |
|---|---|
| A pair | Which half is which |
| A still | Its percentages (the file against its own still, against the suggested episode's still, and that still against its own file; a note where that picture is one the show reuses) |
| The audio, the subtitles and an older still result | How well the filed episode's synopsis and the closest other's stand out against the season's other files: a strong match at the kind's threshold (z 4 for dialogue, 8 for a still), a weak one from half of that, and no match below |

The pictures sit under their verdicts: in **Still**, the file's nearest frame above TVDB's still,
and for one that looks like another episode, the file's frame nearest that episode's still above
that still; in **Title Card**, the frame the title was read from. With
`verify.same_video` on, a row also says which other episode's file it is the same video as, how
much matched in order and where in the file, and a season with any counts them.

Once Reefarr is signed in to Plex, each episode's title is a link that opens it in Plex's web app,
where Play is one click. **Sign In with Plex**, under Settings → Episode Verification, sends the
browser to plex.tv to sign in and approve Reefarr, then back: the password is typed only at
plex.tv, and Reefarr shows in the account's authorised devices, where it can be removed. Reefarr
then takes the first server the account owns with a LAN address, and Settings names it; **Sign
Out** forgets the token. The token and server are kept in `.plex.json` beside the credentials
file, at mode 0600, never in config.yml. `PLEX_URL` (the server, e.g. `http://192.0.2.20:32400`)
and `PLEX_TOKEN` in the `.env` beside docker-compose.yml win over the sign-in, and with the token
set there Settings has no button. The token is sent in a header, never in a URL. The web container asks Plex for the show
whose Guids hold the series' TVDB id, and that show's episodes by season and number (Plex reads the
library through its own mount, so a path is no use). A page waits for Plex four seconds at most and
is drawn without links if it isn't back; what Plex says is kept ten minutes, a failure two. A title
Plex hasn't got, or a series listed before the TVDB id was kept, is not a link.

Each season's table has a first column of boxes, on the rows that look like another episode. Such a
row has, under **Resolved Episode**, a select of the season's episodes with the suggested one chosen:
one for each episode the file is on, and a second, which can be left empty, for a file on one episode
that holds two others. A reimported file's old rows are gone, and its season is checked again.
**Reimport Selected (n)** above the table sends every ticked file, each to its own picks, as one job:
the count is live and the button off at none (the page's other script; without it the boxes, the
picks and the button still work, and a press with nothing ticked comes back saying so). The select-all
box in the header ticks only that table's rows. While a job runs the **Now** row says **Reimporting**
and its step, and the page reloads every 30 seconds; each job that stopped has a **Reimport** row
saying where each episode's file and the copies are, until its **Dismiss** is pressed ([reimport](verification.md#reimport)).

A row whose subtitles are another episode's has a box in the same first column while Bazarr is
set up, and the season's bar a **Remove Subtitles (n)** beside **Reimport Selected**, each button
counting only its own boxes. It asks first, in a dialog; once confirmed each ticked file shows
**Removal Queued** in place of its box until the container takes it, and the log says what Bazarr
did ([Remove Subtitles](verification.md#remove-subtitles)). The form names only the files: one not
on a subtitle mismatch in the results, or ticked twice, leaves nothing asked for any of them.

Every button leaves an ask in `.verify-asks.json`, which the container takes within a minute.
None is left while verification is switched off, or for a series (or a season with files) the
container hasn't listed from Sonarr: the page says which. A picture is served only when the
series' results list it for that episode, from a name made of the episode id and one word, and
another episode's still only when some episode's verdict names it. A reimport's form is held to
what the results offer before an ask is written: each `move` is the id of a file that a row that
looks like another episode lists, each `target-<file id>-<episode id>` (one for each episode the
file is on; `target-<file id>` for a file on one) an episode of that season's list (the suggested
one if it is missing), as many as the file has episodes and not the episodes it is on, no episode
twice, at most 100 files. Anything else writes no ask and the page says the selection does not match the results;
nothing ticked says no episodes were selected.

## Activity

`/activity` is what every part of Reefarr has done, newest first, and what is busy now: downloads,
shows and sources added from Manage shows, and the logs of the quality fallback, the episode
splitter and episode verification, so a check and a reimport are both in it. Each row links to its
part's page, the tabs show one part at a time (`?show=`), and it has 100 rows to a page. It reloads
every 30 seconds while a part is busy.

It asks Sonarr nothing and keeps no file of its own: the rows come from the files the parts' own pages
read, so it goes back as far as those do. That is fourteen days of downloads
(`.history.json`), the fallback's last 200 lines, the last 50 each of the splitter's and
verification's, and the shows and sources the stored scan still lists. What a busy part says it is
doing is left out once its container has stopped writing its file.

## Settings

`web` runs at `http://<host>:8600` (`reefarr-web` in docker-compose.yml, its own container so
it can sit there without being tangled up in the fetch loop).

Settings is in six tabs: **General** (Sonarr, scanning, checks and alerts), **Downloads**,
**Providers**, **Quality fallback**, **Episode splitter** and **Episode verification**. A save or a
refused save comes back on its own tab, and `/settings#verify` (or `#split`, `#fallback`) opens
that one. All of them are in the one page, so what is typed under a tab is kept while another is
read; each section still saves by its own button.

**Settings** (`/settings`) is where the login for a source that needs one goes (CuriosityStream's
subscription, 10's free account). The password field is always rendered empty - this page can ask
whether one is set and for whom, and nothing more - so leaving it blank on save keeps the stored
one rather than wiping it. A stored login is shown with **Remove Login** at the right of the same
line; it is a form of its own, so Enter in a field saves rather than removes.

The **Episode verification** tab has, besides the switch and the speech-to-text address, a row for
each way of checking an episode (Still, Title Card, Subtitles, Audio, Duplicate Video), each
**Off**, **Available** or **Default** ([settings](verification.md#settings)); **Vision Models**:
the gate's address, model and token and OpenRouter's key and models, kept in `.vision.json`
beside the credentials file, the models in use listed above them, the token and key never drawn;
**Plex**, its status with **Sign Out** at the right of the same line; and **Bazarr**. Every save
there says **Saved.** and nothing else.

It is also where `sonarr.web_url` is set - the address *your* browser opens Sonarr at, and the
only Sonarr address any page links to. That one is not a secret, so unlike the password it shows
what is stored. A save takes effect on the next page load, and blank means no Sonarr links are
shown. `sonarr.url`, which the containers use and which may carry a proxy login, is not on that
page at all.

Everything else that is a tick or a number lives there too, in three more sections: **scanning** is
the `manage:` block - whether the weekly scan runs, how often, whether it may wire up sources by
itself, and whether it reads a season out of a collection's title - **checks and alerts** is
the playback spot-check a source save makes and the stuck-import webhook, and **download queue** is
the `queue:` block: the switch, its places and its cap. Each provider's section also carries the
queue's two numbers for that provider, its gap and how many at once, blank meaning the built-in.
Those numbers are checked by the same code config.yml is loaded with, so a save can't write one
the next reload refuses. Each section is its own
form and its own route, because a browser posts nothing at all for an unticked box: one handler
reading them off a provider save would turn the scan off every time somebody edited a budget. A
setting left at its default is not written to config.yml at all, and a save that changes nothing
doesn't touch the file - it is live shared state the fetch loop reads, and a form submission is
not an edit.

Two things aren't on that page. `sonarr.url` is one. `NOTIFY_WEBHOOK_URL` is the
other: a webhook id is a password shaped like a URL, so it stays in the `.env` and only the fetch
loop is given it - which means the page can't tell you whether one is set.

## The tracked-series page

The landing page answers whether the episodes landed before anything else. A row of figures at
the top says two things, counted two ways.

- **Last 24 hours**: how many episodes were imported, and how many downloads didn't land (Sonarr
  wouldn't take the file, the download failed or went over the cap, or it was refused before it
  started). These are counted by episode from the download history, `config/.history.json` (see
  [State files](state-files.md)), because an episode that landed has no row in the next run. A
  download that failed and then landed on a retry is an import. The window is a rolling 24 hours
  because the loop runs on an interval (hourly by default) and has no night. A history begun
  inside the window says what it counts from. With no history at all (the day this is deployed)
  the heading says so, and a figure nothing backs is a dash, never a zero: imported can still be
  a number, from the latest runs' own grabs (see below).
- **Now**: refusals standing (`rejected`, `parse-mismatch`), episodes waiting to download (held by
  budget, queued, downloading, queue full), and Sonarr's own count of what is still missing, which
  is `?` while Sonarr isn't answering. A refusal is met again every run, so it is counted as it
  stands, not as an event. When some series are a cycle or more behind the rest (see below), the
  heading says how many (`3 series out of date`): their rows still count as they last stood.

With [left-behind torrents](quality-fallback.md#torrents-left-behind-in-a-qbittorrent-category)
switched on, a note above the page's heading counts the torrents qBittorrent still has too long
after, finished ones and unfinished ones apart, or says that the last look failed or the container has stopped. It's read
from `.fallback.json`, so the page asks qBittorrent nothing.

Under the figures is one row per series in config.yml, and the ones that want somebody come
first:
1. a problem, a series that wasn't searched, or one Sonarr no longer has;
2. a series with episodes waiting to download;
3. one that has never run;
4. the rest.

Rows are alphabetical within each of those. That order is the **Status** head's, and the
others sort the table too: **Series** A to Z, **Have** least on disk first, **Missing** most
first. Pressing the sorted head turns it round. A sort is part of the address (`?sort=missing`,
`&dir=asc`) and done on the server, like Manage shows'; the page with neither is the order
above, and anything else in them is ignored. Rows that tie keep the order above, and a row with
no count to sort by (Sonarr not answering for it) goes last either way.

Each row has:
- the title, which links to its form, with a chip for each source type it fetches from, named
  as the series form names it (`ABC iview`, `YouTube`);
- how much of the show is on disk (`38 / 300`, with a bar);
- how many episodes Sonarr has outstanding for it;
- the last fourteen days of downloads, a bar a day from the download history: tall for a day an
  episode was imported, half for a day of downloads that didn't land and none that did, a tick
  for a day with none, and no bar at all for a day before the history began. Days are 24 hours
  counted back from now, so the last bar is the figure row's window. Each bar's tooltip says its
  day and its counts. Sonarr's refusals aren't drawn: the history keeps downloads and not
  refusals, which repeat every run, and the reason line already says how long one has stood.
  With no history at all the column is a dash;
- a status column: what was imported in the last 24 hours, and what the latest run left standing.
  Each count has a drawn mark and a word (`2 rejected`, `3 held by budget`, `14 no match`). A
  status the page has no word for is still drawn, as the file spells it.

The standing states come from `status_cache` (`config/.status.json` by default).
`runner.py` overwrites one series' entry there every time it processes that series, so it is
"what happened last run". A row's imported count is the larger of the history's count and the
latest run's own grabbed rows, never the sum, because they are the same imports seen from two
sides. The grabbed rows count only when that run was inside the 24 hours, and the imported
figure is what the rows say, so the two always agree. There is no column of last-run
times: every series runs in the same minute of every cycle, and the line under the header says
when that was. A row a cycle didn't reach (a Sonarr failure ends a cycle at once, and the series
after it keep the cycle before's rows) says how old it is instead (`last checked 3h ago`): its
latest run is more than one and a half intervals old. A one-shot `run` has no interval, and
nothing is behind it. A series with no entry yet says "no run yet".
The one exception is the download queue's
two in-flight words: a `queued` or `downloading` row is read again from the queue as the page
renders, so it says where that download is now, or how it ended (`grabbed`, `unimported`,
`failed`, `killed`), rather than "queued" for the hour until the next run looks at the series.
A `failed` row that says "queued again" is read again too, but only for how its retry ended:
while the retry waits or runs it stays a failure, and once it's grabbed it says so. A row a
manual grab has since imported the episode of (one recorded on the grab page after the run that
wrote the row) is read as `grabbed`, so it doesn't go on saying `no source has it` until the next
run. `.status.json` itself stays the run's record.
A series that raised has no rows to count: its cell says `failed:`, the exception's type and
message on one line, cut to 300 characters with an ellipsis where it was cut. A network error
gets no message, because requests quotes the address it asked and this page has no login: it
says the type, and the HTTP status if something answered (`failed: HTTPError: HTTP 403`,
`failed: ConnectionError`). For anything else, a message that contains the stored login is
withheld and the type is still said, and `NOTIFY_WEBHOOK_URL` is replaced with `<webhook>` in
whatever spelling the message has it: the whole address, or just the path urllib3 prints for a
refused connection.

None of that needs Sonarr but the titles, the on-disk and missing counts and **Run now**, so with
Sonarr down the list still renders without those, and says why at the top. Every other page that
asks Sonarr something says it didn't answer, or what status it answered with, or that whatever
answered wasn't Sonarr's API (a proxy's login page, say), and what to check for that one: a 401
is the key, a 404 is `sonarr.url`, a 500 is Sonarr's own log. A redirect (a 301, a 302) isn't
followed, since the API key would go with it: `sonarr.url` needs the address it redirects to. That's instead of a 500 of our own.
A form or a button that lands there has changed nothing: each one asks Sonarr before it writes.

The rows behind those counts are split in two, because they don't mean the same thing. The
first problem is said in full under the title: a mark, the state in a word, the episode, and what
was said about it. Once the problem has stood for a day it also says how long (`first seen 3d ago`).
That comes from the row's `since`, which the status cache carries from run to run while the
episode keeps the same status. A download the queue has ended since the run counts from when the
queue ended it, not from when it was first queued. The rest of the problems are under **Show N more**. **Problems** is only ever `rejected` / `parse-mismatch` / `unimported` / `failed`, and with the
download queue on `killed`: something went wrong at this end and a person could do something about
it. Episodes nobody has uploaded (`no-match`), and ones found but left for the next run (`budget`),
sit under **Episodes still missing** instead, and so do the queue's three: `queued` and `downloading`, a
match found and on its way, and `queue-full`, one found that the next scan offers again once a
place frees up. A backfill
of a 300-episode show sits at 260 no-matches for months - calling those problems makes the word
mean nothing and buries the two rows that actually want looking at. Both piles are still listed
in full: an episode wrongly reported as no-match is exactly how the bare-channel-URL bug got
found.

A line under the header says when the next run is due (`Next run in 43m, then every 60m`), or
what's running right now, or - if the loop stopped writing and the due time slid past - that
nothing appears to be running. Between runs it also says when the last one finished and how long
it took (`Idle / Last run finished 17m ago and took 1m`), and a run that ends while the page is
open says so too. That comes from `schedule_file`, written by the fetch loop at
each end of a cycle. Unlike the download snapshot it's *not* ignored once it goes
stale: a next_run sitting in the past is the only way this page can tell that the other
container isn't there.

A row whose series is in Sonarr has a **Run now** button. The web container has no staging mount
and can't download anything, so the button doesn't run a thing - it writes a note to
`request_file`, and the fetch loop claims it. The row says "queued" until it does. If the loop is between
cycles that's within a few seconds; if a cycle is already running, the request jumps the queue
and goes next rather than waiting behind every other series, which on a seven-series library is
the difference between seconds and five minutes. A manual run doesn't move the scheduled one:
it comes out of the wait, not on top of it, so pressing the button every ten minutes can't
quietly turn an hourly poll into something else.

A row whose Run now can be pressed also has a box in front of its title. Tick several and the
head's **Run 3 now** asks for each of them in one go: the same note each row's button leaves,
so the loop runs them in its wait one after another and the schedule doesn't move. The box in
the head ticks or unticks them all. A tick is checked against config.yml, once per series, and
one whose series Sonarr has no record of is left out and said. Without the page's script the
head's select-all isn't drawn and the button is always there; pressed with nothing ticked it
says so. On a phone the boxes aren't drawn: each block keeps its own Run now.

The strip on this page has a **Run now** of its own, after the next-run time, for every series.
It doesn't queue each series for the wait: it starts the fetch loop's next cycle now, the one the
clock would have started (the staging sweep, every series, the weekly scan if it's due, the Cutoff
Unmet counts), and the cycle after it is an interval later. So unlike a row's, this one moves the
schedule. The loop sees it at its next poll, within a few seconds, or once a row's Run now it's
busy with has finished. A cycle that starts answers an ask made before it, whatever started that
cycle. Pressed twice before the loop has taken it, it's one ask, and the strip says when it was
made (`Every series queued 1m ago`) in place of the button. While a whole cycle is going the
button is drawn disabled and pressing it asks for nothing: that cycle is the run being asked for,
and a row's Run now is how to put one series next. It needs nothing from Sonarr, because the
cycle asks about each series itself. It's on this page only; Quality fallback has a Run now of
its own, for a different container. The note is one key, `every`, in `request_file` beside the
series' notes.

A series Sonarr has no record of gets no note: the loop would only skip it as not in Sonarr, and
`tvdb_id: 0`, config.example.yml's placeholder, isn't an id the request file keeps at all. Its row
has no button, but a page drawn before the series left Sonarr still has one. Pressing it writes
nothing, and the page says Sonarr has no series with that TVDB id, so there's nothing to run, and
what fixes it: add the series to Sonarr, or correct its `tvdb_id` in config.yml (for `0`, replace
the placeholder with the real id). That message stays only while it's true: a reload once Sonarr
has the series drops it.

With the download queue on, **Run now** jumps that queue too. What it finds goes in ahead of
anything a scan found (behind only a manual grab), and an episode a scan had already queued and
that's still waiting its turn is moved up to join it. It still waits out its provider's gap, so
"now" means the scan runs now and its downloads start as soon as they're allowed to, which isn't
always the same thing. A match it hands over reads `queued` rather than `grabbed`, because that's
the truth when the run ends, and the row catches up by itself when the download does (above).

A banner at the top says what the loop is doing right now: which series it's working on and
whether it's listing, probing, matching or downloading - with a progress bar only for the
download, since there's nothing to measure a probe sweep against and a bar that isn't measuring
anything is a lie that moves. Most of a cycle downloads nothing at all, and a page that only
lit up for bytes in flight looked identical during all of that to one whose loop had died.

The download queue's downloads have their own place on that line, because they run beside a run
and outlive it. A run's line gains "· 2 downloading" beside it. Between runs, exactly one download
gets the bar, with how many are waiting and "no data for 4m" when its bytes stop while its process
carries on - which is what the Mr Uppity stall looks like from here. Two or more say "2 at once",
linked to the Downloads list, and get **no bar**, because a bar over two unrelated downloads
measures nothing either. Nothing downloading but something waiting says when the next one can
start, or why nothing can. A download whose process hasn't reported for a minute and a half isn't
counted at all: a loop that died took its downloads with it, and the "nothing appears to be
running" line is the true one then.

That has to cross a container boundary - the UI and the loop are separate services sharing only
`/config` - so the loop writes `progress_file` about once a second and the page polls it. Only
the banner repaints: a whole-page refresh would slam shut every problem list you'd opened. A
snapshot that stops being updated is treated as nobody-home rather than believed, because a
container killed mid-download leaves a file behind still claiming to be busy.

## Add from Sonarr (`/discover`)

`/discover` is the secondary flow: Sonarr-monitored series with no config.yml entry at all
(`discover.py`'s `missing_series()`), each with a form to add a `sources:` entry - paste in a
YouTube playlist/channel URL or an iview show slug, optionally a second source for the
official-playlist-plus-channel-search-backfill pattern (see `config.example.yml`), hit save.
That gets appended to config.yml as a new `series:` entry in the exact shape `config.py`
expects - the rest of the file, including your own comments, is left alone (bar the few kinds
ruamel drops on any save; they are listed in [config.yml](config-yml.md#what-a-save-keeps)).

It will not pick the channel or playlist for you. That's the one judgement call in the whole
project that stays a human's - see [Things it will not do](../README.md#things-it-will-not-do) - so the form asks, it doesn't
guess.

Same trust level as Sonarr's own UI: it writes config.yml directly, so keep it on the LAN/arr
network like everything else here. There's no auth in front of it and there isn't meant to be.

## What it refuses

Not a login, and nothing a person on the LAN would notice (`web/sameorigin.py`):

- **A form another web site sent.** A page open in a browser that can reach Reefarr could otherwise
  send any of its forms: add a series, queue a video into an episode, change a setting. The browser
  says where a form came from (`Origin`, `Sec-Fetch-Site`), and one from anywhere but Reefarr's own
  pages gets a 403 and changes nothing. A request with neither header, which is curl or a script, is
  taken as before.
- **A name it isn't known by**, once `REEFARR_WEB_HOSTS` in `.env` lists the names a reverse proxy
  serves it under, comma-separated (`REEFARR_WEB_HOSTS=reefarr.example.com`). A site can point a name
  of its own at the box, and the browser then takes its pages for Reefarr's. An address
  (`192.0.2.10:8600`), a name with no dot and a local one (`.lan`, `.local`, `.home.arpa`,
  `.internal`, `.home`) always work. It is empty as shipped, and then no name is checked. A change
  takes effect when `reefarr-web` is made again (`docker compose up -d`).

- **Words a link made up.** The banner over a page after a button is pressed is told in the address
  (`/manage?added=…`), and is drawn only with the seal of the process that wrote it
  (`web/banners.py`). Restarting `reefarr-web` drops the banner from an old address, and nothing
  else.

A proxy that passes on a `Host` other than the one the browser asked for makes every form look sent
from elsewhere. Listing the public name in `REEFARR_WEB_HOSTS` settles that too.
