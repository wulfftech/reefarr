# Editing config.yml

## Options only config.yml can hold

A source takes more options than the series form has fields for. `title_regex` is a YouTube one,
for a channel whose naming scheme buries the episode's title: the first capture group of the first
match in the title as the channel wrote it is the title, so `'^(.+?) \| Some Show'` turns
`Puppy Rescue | Some Show | HD` into `Puppy Rescue`. A title it doesn't match, a pattern with no
group, or a match whose first group took no part in it (a branch of `|` without the group, as in
`'^(.+) \| Some Show$|^Trailer'`) is cleaned by `title_strip` as usual. `config.example.yml` has one, commented out.

The series form shows a source's `title_regex` on its card, read-only, and a save keeps it as
`config.yml` has it. It can't be typed or changed there: the page has no authentication, and a
pattern runs over every title in every listing the fetch loop reads, which is how a hostile one
would hang it. So the save never reads one off the form. It copies the pattern from the source
`config.yml` has on that row, while the source is still YouTube, and an add never writes one.
Change it in `config.yml`.

`timeout` is iview's, CuriosityStream's and 10's, `segments` and `split_at_break` are 10's,
`year_seasons` is any source's (see [Seasons numbered by year](matching.md#seasons-numbered-by-year)), so is
`match_by_day` (see [Numbered by the day](matching.md#numbered-by-the-day-match_by_day)), and
there will be whatever the next source class learns to take. The form saves by replacing the whole
entry with what it posted, so it would drop every key like that without a word. So it refuses
instead: the edit page says "Source 3 has `timeout`, which this form can't show" as soon as it
opens, and Save says the same and writes nothing, not one byte of the file. Edit `config.yml` by
hand for that series. The refusal is a list of what the form *does* own (each source's address,
`label`, `season`, `title_strip` as one piece of text, `title_regex`, `catalogue_limit`,
`catalogue_ttl_hours` and the `yt_dlp:` block) rather than of what hurts, so a key nobody has
thought of yet is refused too.

`title_strip` has a field, but of one line, and in `config.yml` it can be a list as well, for a
channel that decorates its titles more than one way. Some of Planet America's uploads end
` | Planet America | ABC News` and others ` | Planet America`, and with only the shorter one the
first kind keeps ` | ABC News` and is never the episode's exact title:

```yaml
title_strip:
  - " | Planet America | ABC News"
  - " | Planet America"
```

Each item is taken out of the title wherever it is, in the order written, and the ends are tidied
once after the last, as they are for one. So a longer item that holds a shorter one goes first:
the other way round, ` | Planet America` comes out of the middle of ` | Planet America | ABC News`
and leaves ` | ABC News` behind. An empty list, an empty item, and an item YAML reads as something
other than text (a bare `yes` or `2019`, which wants double quotes here as anywhere) are refused
when the file loads. The form can't show a list in one line, so a series with one is refused like
a key it has no field for: "Source 2 has a title_strip that is a list, which this form can't
show", on the edit page and again at Save, which writes nothing. `config.example.yml` has one,
commented out. A `title_strip` a `no source has it` row suggests for a source that has one already
is written this way, the suggestion last: it was worked out from titles the first had already been
taken out of.

A build from before lists doesn't refuse one. It loads the file and then fails on the list every
cycle (depending on its age, it fails that series and the run, or ends the cycle
there, so the series after it go unchecked), and its form shows the list as one
line of Python, which a Save writes back as text. So before going back to an older build, put one
piece of text back in its place. (A build from before 10 has a second thing to take out first:
every `type: tenplay` source; see [10](sources/tenplay.md).)

`manual_grab.tenplay_login` is a switch only `config.yml` holds. It gives a 10 episode pasted on
**Manual grab** the operator's 10 login (see [10](sources/tenplay.md#pasting-an-episode-on-manual-grab)),
and the Settings page has no tick for it, because that page has no login either: a tick there would
let anyone on the LAN turn on the thing that lets anyone on the LAN use the account. It takes `true`
or `false`, and left out it's off. Anything else, a quoted `"true"` included, is refused by name
(`manual_grab.tenplay_login has to be true or false`): at the fetch loop's start that stops it, and
mid-run it keeps the config it had. A typo read as off would leave it off while you thought it on,
and every 10 paste would then fail for want of a login, which points at the Settings page instead.

## What a save keeps

Saving rewrites that one entry and nothing around it. What you wrote inside it goes with it, the
end-of-line notes and the comments between its keys, so `note:` is the place for a remark that has
to last. Every other comment stays where it was: the one above the entry, the one above the next
series, the paragraph after `series:` that is really about the key below it. Comments, not bytes.
The file is written back in one layout (two-space indents, list dashes two in), so a file laid out
another way is re-indented by its first save, with each comment left at the column it was written
in. Line endings are the exception: a CRLF file is written back CRLF and an LF one LF, by whichever
the first line has. A save that changes nothing doesn't touch the file, and that includes an entry
whose `title_strip` has a space at either end (the example's ` | Planet America`): the form keeps it
as typed, because the runner takes it out of a title verbatim and ` HD` is not `HD`. Only a value of
nothing but blanks is dropped. Adding a series, or a source to one, puts it above those lines rather
than under them.

Text typed into the form is written as text. The writer reads YAML 1.2 and the loader reads
1.1, which takes `yes`, `no`, `on` and `off` (any casing) for a bool and `1:30` for the number
90, so a `title_strip` of `yes` written bare would be read as `True`, which the loader refuses,
and a yt-dlp `format` of `on` on the Settings page would stop the whole file loading. A value
like that is written in double quotes (`title_strip: "yes"`), and every other value is written
as ruamel writes it. If a value would still come back as something else, the save is refused
and the message names the field.

Typed into `config.yml` by hand, the same `yes` is refused when the file loads, by series,
source and option: `config.yml: series 256949, source 2 (playlist): title_strip: has to be
text, or a list of text that isn't empty and has no empty item, and YAML read it as true or
false (a bare yes, no, on or off is one). Write it in double quotes`. Like every other refusal
of the file, that stops the loop at its first load and is what every page of the web UI says,
and mid-run the loop carries on with the last config that loaded. Every option a source takes
is held to its kind that way: `label`, `url`, `show` and `title_regex` are text and
`title_strip` text or a list of it (a bare `7.30` is the number 7.3 and `2019-01-01` a date, so
those want quotes too), `series` is an id or an address, `timeout` a number of seconds,
`catalogue_limit` a whole number and `catalogue_ttl_hours` a number of hours, and a `yes` is
none of those. In quotes a number is text, which `timeout` can't take (requests refuses `"30"`),
and where taking the quotes off would load it the refusal says so. A key no source reads is let
through. The series form holds its `catalogue_limit` and `catalogue_ttl_hours` fields to the
same kinds before it writes, so it can't save a number the loader would then refuse: a
`catalogue_ttl_hours` of 400 digits, more than the float the runner reads it as can hold, is
refused on the form and nothing is written.

"Every other comment" means every one that ruamel, the library that writes the file, keeps.
It drops a few kinds on any load and dump with nothing changed, and so on any save of anything:
a comment between two one-line list items (`- {tvdb_id: 1, ...}`) when the second has a note at
the end of its line, every comment written inside a list or map that spreads over several lines
(`seasons: [1,   # first` with `2]` under it comes back as `seasons: [1, 2]`; only a note after
the closing bracket survives), one above an explicit `---` (the `---` and `...` lines go too, and
what follows a `...`), one on a line of nothing but spaces in the middle of a run of comments (a
line with nothing on it stays), one after a list nested inside a list that ends in an empty `-`,
and every comment in a file that has nothing else in it. It moves a few instead: a note at the end
of the line of an alias (`c: *x`), a merge (`<<: *x`), an anchor on a block (`a: &x`) or an empty
`-` item comes back on a line of its own beside it, where it reads as being about what comes
after. `tests/test_configwriter_ruamel_losses.py` pins each. None of them is in
`config.example.yml`, which a load and dump gives back byte for byte. The list comes from trying a
comment in every place a line has room for one, in that file and in ones of odd shapes, alone and
in pairs. That's a search, not a proof.

One shape is worse than a lost comment: ruamel writes text that isn't YAML. It needs a list whose
key has something of its own before the first item, which is a note beside the key (`sources: #
order`, or `series: # mine`) or a comment line or a blank line under it, with no note beside the key
at all. And it needs a first item that is a one-line `{...}` with a note of its own (`- {type:
iview, show: a} # canonical`). Both halves: a comment above the key, nothing under it, or an item
with no note is a list like any other. A line of what comes after is then joined to the one above
it, the second key of an item written over several lines (`- type: youtube url: https://...`) or the
dash of an item after a block one that has no note. A load and dump of the file does it, so every
save refuses it. A file that comes back as it was can still refuse an append: a list that is only
the one-line item is enough for anything with two keys in it. A source is that (a second source from
Manage shows, or `manage.auto_source`, which ships off, appending one to a series the file already
fetches), and so is a whole series (Manage shows' Add, and `manage.auto_source` wiring up a series
Sonarr monitors that the file doesn't fetch yet: it writes an entry into config.yml and adds nothing
to Sonarr). So every save reads back what it is about to write, with ruamel and with PyYAML (what
the loop and the pages read with), and one that wouldn't load is refused: `config.yml` is left as it
was, byte for byte, and the page says where in what it would have written the text stops being YAML,
and what to change. What ends it is an edit to the file: whatever is on or under the key taken off
(the note, the comment line, the blank line), or the note on the first item, or the first item
written out over several lines. For a file that only an append refuses, the add page says that
adding a series is what's refused and that a settings save and a series edit still work, and saving
the series that has the one-line item from its edit form writes it out over several lines too, and
takes the notes inside that entry with it. The check is of the text and not of the shapes, which are
the ones that were found, so it refuses one that wasn't as well.
`tests/test_configwriter_unloadable_output.py` pins them.

## Two saves at once

Two saves at once are safe, in the web container and across the containers. The web app is
threaded, so a double-click on Save is two requests that load the file together, and the fetch
loop's scan appends to the file when `auto_source` is on. Every write, and every check that
reads `config.yml` to decide something, takes one lock in its process and an `flock` on
the directory `config.yml` is in, and holds both from the load to the rename, so a save and
the loop's append wait for each other. Manage shows' Add asks Sonarr between its check and its
write without holding the lock, so a scan's append in that moment is the one thing it can miss. The second click loads what the first wrote and
finds its entry already as posted. On the edit form it writes nothing. The add form's button
reads Save this series too: there the series is in the file once and both clicks get the
redirect. A different second add (a stale tab) is still refused with "already in config.yml", so
it can't replace what the other tab saved. Each write goes through a temp file of its own,
`config.yml.<pid>.<thread>.<hex>.tmp` beside the file (a rename only works inside one
filesystem). It is made 0600, given `config.yml`'s permissions before the first byte goes into it,
and taken away again on any failure, a read-only `config.yml` on Windows included. A crash in the
middle of a write can leave one behind; nothing reads it and nothing removes it. A refusal that
says `config.yml` isn't YAML is never a race's: it means the file.

The stored scan, `.manage.json`, has two writers too: the loop's scan, which writes it whole, and
Manage shows' Add, which records the press so the row stops being offered. Neither holds a lock
across the containers. Each reads the file again just before it writes: Add puts its press on the
file as it is then, not the report the page was drawn from, and the scan (and `auto_source` after
it) keeps any press made while it ran. So an Add landing as a scan finishes no longer puts last
week's scan back, and an Add made during a scan isn't dropped. What is left is the instant between
that read and the write, and the worst it costs is one press, made again.

The lock is held for the whole save, so a save that takes long is a wait for the pages that go
through it: the series add and edit forms, Manage shows' Add and every save. The pages that read
`config.yml` with `Config.load` (the index, Settings, Manage shows, Discover, Grab) never touch it
and don't wait. What reaches them is the file a slow save leaves behind: an entry that heavy makes
every later read slow, about a fifth of a second a read at 400 KB. And a form can post something
that takes long: 400 KB of seasons held the lock for seven seconds. So what one form can cost is
capped where it's read, all of it before anything is written:

- the whole request body takes 128 KB, urlencoded or multipart, and is refused with a 413 past that;
- a POST that doesn't say how long its body is (chunked, or no `Content-Length` at all) is refused
  with a 411, because a length that isn't stated can't be held to the 128 KB: the body would be
  cut off there and the form saved short. A browser always sends one with a form (0 for a button
  with no fields). A script posting by hand has to say it too: `curl -d ''` does, `curl -X POST`
  on its own doesn't;
- the seasons field takes 100 numbers (`2019+` says the rest) and is refused with a 400 past that.
  That is a cap on growth and not on the list: a series that already lists more (numbered by
  calendar year, 1907 to 2026) saves unchanged, and can't get longer.

`tests/test_web_form_caps.py` pins them. They bound what one form adds to `config.yml` and not the
file: a save loads, dumps and reads back the whole of it, so a run of forms that each add up to
128 KB still makes a file that every save, and every `Config.load` after it, is slow on. Nothing
here stops that; edit `config.yml` by hand to trim it.

The lock stops at the container. The fetch loop is the other writer: with `manage.auto_source` on
(it ships off), a scan appends a source or a series to the same file. A web save that overlaps one
of those appends can lose it, or the append can lose the save: whichever renames last wins and the
other edit is gone, with no message. The window is one save's load-to-rename, about a tenth of a
second at 60 series, against a scan that runs weekly and a person pressing Save. That is the limit
and it stays. A lock file wouldn't reach Manage shows' Add either, which asks Sonarr between
checking the file and writing it. `tests/test_configwriter_concurrent_saves.py` pins the part that
is fixed.

The comments are kept by moving ruamel's private comment tokens about, and a release that
files them differently would write valid YAML with a comment on the wrong entry, which nothing
above catches. So `requirements.txt` takes ruamel.yaml from 0.18 up to, not including, 0.20, the
releases the configwriter tests were run on, and `tests/test_ruamel_canary.py` fails when the
installed one is outside that or the common comment shapes in its small test document are filed
somewhere the writer doesn't read. A shape it doesn't hold is caught by the configwriter tests
alone. Raising the cap means re-running `tests/test_configwriter*.py` on the new release first.
