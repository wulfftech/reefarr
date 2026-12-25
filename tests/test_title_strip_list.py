"""A YouTube source's title_strip can be a list of literals, taken out in the order written.

title_strip is one literal taken out of every title the source lists, verbatim,
before the ends are tidied (YoutubeSource._clean). A channel that decorates its
titles more than one way needs more than one: some of Planet America's uploads
end " | Planet America | ABC News" and others " | Planet America", and with only
the shorter literal the first kind keeps " | ABC News" and is never the episode's
exact title. So title_strip can be a list in config.yml, each item taken out in
turn and the ends tidied once after the last. The order is the operator's, and it
matters: a longer literal that holds a shorter one has to come first.

One piece of text cleans every title exactly as it did. Config.load takes a list
of text that isn't empty and has no empty item, and refuses anything else by
name. The series form's Title strip field is one line, so it can't show a list:
the edit page says so and Save writes nothing, the way a key with no field is
refused (web._form_refusal), and nothing the form posts is written as a list.
"""

from __future__ import annotations

import datetime as dt
import html
import re
from pathlib import Path

import pytest
from ruamel.yaml import YAML

from helpers import episode
from test_configwriter import _PYYAML
from test_probecache import make_runner, queue_listing
# names, never test functions, or they would be collected twice. See
# test_form_unshowable_source_keys.py, which borrows the same fixture.
from test_web import _FakeSonarr, web_client  # noqa: F401

import reefarr.config as config_mod
from reefarr import configwriter
from reefarr import web as web_module
from reefarr.config import SeriesSpec, SourceSpec
from reefarr.sources import build
from reefarr.sources.youtube import YoutubeSource

ROOT = Path(__file__).resolve().parent.parent

TVDB = 256949  # Planet America
LONGER = " | Planet America | ABC News"
SHORTER = " | Planet America"
SEARCH = "https://www.youtube.com/@AbcNewsIndepth/search?query=Planet%20America"
# one episode, as the channel titles it either way
DECORATED = ["Trump on Trial | Planet America | ABC News", "Trump on Trial | Planet America"]

needs_pyyaml = pytest.mark.skipif(_PYYAML is None, reason="PyYAML isn't installed")


def _source(title_strip) -> YoutubeSource:
    return YoutubeSource(SEARCH, title_strip=title_strip)


# ── what the source makes of a title ────────────────────────────────────────


@pytest.mark.parametrize("raw", DECORATED, ids=["longer", "shorter"])
def test_each_literal_in_the_list_is_taken_out_of_the_title(raw):
    """Either decoration comes off, and what is left is the episode's title."""
    assert _source([LONGER, SHORTER])._clean(raw) == "Trump on Trial"


def test_the_literals_are_taken_out_in_the_order_written():
    """The other way round, the shorter literal comes out of the middle of the
    longer one and leaves " | ABC News" behind, where the longer can no longer
    find it. Nothing puts them in another order: the order is the operator's,
    and README and config.example.yml say which way round it goes."""
    assert _source([SHORTER, LONGER])._clean(DECORATED[0]) == "Trump on Trial | ABC News"
    assert _source([SHORTER, LONGER])._clean(DECORATED[1]) == "Trump on Trial"


def test_the_ends_are_tidied_once_after_the_last_literal():
    """Not after each: a literal is looked for in what the ones before it left,
    separators and all. Here the show's name comes off the front and leaves
    " | ABC News | ..." for the next literal, which a tidy in between would
    have made "ABC News | ...", with nothing in front of it to match."""
    title = "Planet America | ABC News | Trump on Trial"

    assert _source(["Planet America", " | ABC News"])._clean(title) == "Trump on Trial"


def _as_it_was(strip, title: str) -> str:
    """What _clean made of a title with one literal, before a list could be
    given, written out from the code as it was: the literal taken out wherever
    it is, where there is one, and then the ends tidied."""
    if strip:
        title = title.replace(strip, "")
    return title.strip(" -|–—")


# One literal as a title_strip has been given one: nothing after the key, empty
# quotes, the example's own, a padded one, a prefix, the tidied characters, and
# one that is most of a title
_ONE = [None, "", SHORTER, LONGER, " HD", "HD", "Mr Men, ", " | ", "-", "–", "Trump on Trial", " "]
# ...and titles that hold them at either end, in the middle, twice, and not at all
_TITLES = [*DECORATED, "Trump on Trial", "SHD Zoo Vets HD", "Mr Men, Mr Happy", "HDHD",
           " | Planet America | Planet America | ", "— Foo – Bar -", "", "-", "x"]


@pytest.mark.parametrize("strip", _ONE, ids=repr)
def test_one_piece_of_text_cleans_every_title_exactly_as_it_did(strip):
    source = _source(strip)

    assert [source._clean(t) for t in _TITLES] == [_as_it_was(strip, t) for t in _TITLES]


@pytest.mark.parametrize("strip", [s for s in _ONE if s], ids=repr)
def test_a_list_of_one_cleans_as_that_one_piece_of_text_does(strip):
    single, listed = _source(strip), _source([strip])

    assert [listed._clean(t) for t in _TITLES] == [single._clean(t) for t in _TITLES]


def test_the_listing_carries_titles_cleaned_with_every_literal(ydl):
    """What enumerate() hands the runner, and what the catalogue cache keeps."""
    ydl.queue.append({"entries": [
        {"id": "a1", "title": DECORATED[0], "duration": 1800},
        {"id": "b2", "title": "Socialist States of America? | Planet America", "duration": 1800},
    ]})

    cands = _source([LONGER, SHORTER]).enumerate(limit=10)

    assert [c.title for c in cands] == ["Trump on Trial", "Socialist States of America?"]


# ── what the runner matches with it ─────────────────────────────────────────

_UPLOAD = {"id": "a1", "title": DECORATED[0], "url": "https://y/watch?v=a1", "duration": 1800}


def _search(title_strip) -> SeriesSpec:
    return SeriesSpec(tvdb_id=TVDB, sources=[
        SourceSpec(type="youtube", options={"url": SEARCH, "title_strip": title_strip})])


def test_with_both_literals_the_longer_decoration_is_matched_by_exact_title(tmp_path, ydl):
    """What the list is for: a free match on the upload, before any probe."""
    runner = make_runner(tmp_path)
    ep = episode(title="Trump on Trial")
    queue_listing(ydl, [_UPLOAD])

    plan = runner._plan(_search([LONGER, SHORTER]), [ep])

    assert plan.assignments[ep.id][0].id == "a1"
    assert plan.assignments[ep.id][1] == "title-exact"
    assert runner.probes_used == 0


def test_with_only_the_shorter_literal_it_is_not_matched_at_all(tmp_path, ydl):
    """The control, and the reason for the list: " | ABC News" stays on the
    title, which is then neither the episode's title nor close enough to it for
    the fuzzy pass."""
    runner = make_runner(tmp_path)
    ep = episode(title="Trump on Trial")
    queue_listing(ydl, [_UPLOAD])

    plan = runner._plan(_search(SHORTER), [ep])

    assert ep.id not in plan.assignments


# ── what config.yml may hold ────────────────────────────────────────────────


def _load(raw, tmp_path, monkeypatch):
    """Config.load of `raw` as YAML would have parsed it (the suite's PyYAML is
    a stub)."""
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: raw)
    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")
    return config_mod.Config.load(path)


def _with(title_strip) -> dict:
    return {"series": [{"tvdb_id": TVDB, "sources": [
        {"type": "youtube", "url": SEARCH, "title_strip": title_strip}]}]}


@pytest.mark.parametrize("value", [[LONGER, SHORTER], [SHORTER]], ids=["two", "one"])
def test_a_list_of_text_loads_and_is_handed_on_as_written(tmp_path, monkeypatch, value):
    got = _load(_with(value), tmp_path, monkeypatch).series[0].sources[0].options["title_strip"]

    assert got == value
    assert type(got) is list


# What a list can hold that isn't text to take out, by what it is. "sekrit" is
# there to be looked for: a refusal never says the value.
_NOT_TEXT_TO_TAKE_OUT = {
    "nothing in it": [],
    "an empty item": [LONGER, ""],
    "only an empty item": [""],
    "an item with nothing after its dash": [LONGER, None],
    "a yes": [LONGER, True],
    "a number": [LONGER, 7.3],
    "a date": [LONGER, dt.date(2019, 1, 1)],
    "a list": [LONGER, ["sekrit"]],
    "a block": [LONGER, {"sekrit-key": "sekrit-value"}],
}


@pytest.mark.parametrize("value", list(_NOT_TEXT_TO_TAKE_OUT.values()),
                         ids=list(_NOT_TEXT_TO_TAKE_OUT))
def test_a_list_that_isnt_text_to_take_out_is_refused_by_name(tmp_path, monkeypatch, value):
    """By series, source and option, with what the option has to be, as every
    other option of the wrong kind is (config._option), and never the value. An
    empty list or an empty item takes nothing out: it is a list somebody
    stopped writing."""
    with pytest.raises(SystemExit) as raised:
        _load(_with(value), tmp_path, monkeypatch)

    assert str(raised.value) == (f"config.yml: series {TVDB}, source 1 (youtube): title_strip: "
                                 "has to be text, or a list of text that isn't empty and has no "
                                 "empty item")


def _written(tmp_path, *lines: str) -> Path:
    path = tmp_path / "config.yml"
    path.write_text(
        "sonarr:\n"
        "  url: http://sonarr.invalid\n"
        "series:\n"
        f"  - tvdb_id: {TVDB}\n"
        "    sources:\n"
        "      - type: youtube\n"
        f'        url: "{SEARCH}"\n'
        + "".join(f"        {line}\n" for line in lines),
        encoding="utf-8")
    return path


@needs_pyyaml
@pytest.mark.parametrize("lines", [
    ("title_strip:", f'  - "{LONGER}"', f'  - "{SHORTER}"'),
    (f'title_strip: ["{LONGER}", "{SHORTER}"]',),
], ids=["block", "flow"])
def test_a_list_written_in_config_yml_reaches_the_source_as_written(tmp_path, monkeypatch,
                                                                    lines):
    """Read by the parser that reads config.yml, and built the way the runner
    and the series form's check build a source (sources.build)."""
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod, "yaml", _PYYAML)

    options = config_mod.Config.load(_written(tmp_path, *lines)).series[0].sources[0].options

    assert options["title_strip"] == [LONGER, SHORTER]
    assert [build("youtube", options)._clean(raw) for raw in DECORATED] == ["Trump on Trial"] * 2


@needs_pyyaml
def test_the_example_configs_list_loads_in_place_of_the_one_line_above_it(tmp_path,
                                                                          monkeypatch):
    """config.example.yml shows the list on its channel-search source, commented
    out under the one-line title_strip it would replace. Put in that way, it
    loads, and nothing else in the file changes."""
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod, "yaml", _PYYAML)
    text = (ROOT / "config.example.yml").read_text(encoding="utf-8")
    one_line = f'        title_strip: "{SHORTER}"\n'
    commented = f'        # title_strip:\n        #   - "{LONGER}"\n        #   - "{SHORTER}"\n'
    assert commented in text
    above, _, below = text.partition(commented)
    # the one line it replaces is the same source's, above the comment
    assert one_line in above.rsplit("      - type:", 1)[1]
    put_in = ("".join(above.rsplit(one_line, 1))
              + commented.replace("        # ", "        ") + below)

    def sources(version: str) -> list[dict]:
        path = tmp_path / "config.yml"
        path.write_text(version, encoding="utf-8")
        return [s.options for spec in config_mod.Config.load(path).series for s in spec.sources]

    was, now = sources(text), sources(put_in)

    changed = [i for i, (a, b) in enumerate(zip(was, now)) if a != b]
    assert len(was) == len(now) and len(changed) == 1
    assert now[changed[0]]["label"] == "channel-search"
    assert now[changed[0]]["title_strip"] == [LONGER, SHORTER]
    assert {**now[changed[0]], "title_strip": SHORTER} == was[changed[0]]


# ── the series form ─────────────────────────────────────────────────────────

_STORED = ("series:\n"
           f"  - tvdb_id: {TVDB}\n"
           "    sources:\n"
           "      - type: iview\n"
           "        show: planet-america\n"
           "      - type: youtube\n"
           "        label: channel-search\n"
           f'        url: "{SEARCH}"\n'
           "        title_strip:\n"
           f'          - "{LONGER}"\n'
           f'          - "{SHORTER}"\n')

def _error(body: str) -> str | None:
    """What the form's refusal says, entities read, or None for no refusal."""
    found = re.search(r'<p class="error"><svg class="i"><use href="#i-x"></use></svg><span>(.*?)</span></p>',
                      body, re.S)
    return html.unescape(found.group(1)) if found else None


def _named(text: str) -> list[tuple]:
    """Which sources of a stored entry the form can't show whole, and how many things on each
    (web._unshowable_keys), by source number."""
    entry = YAML().load(text)["series"][0]
    return [(number, len(names)) for number, names in web_module._unshowable_keys(entry)]


def _put(config_path, text: str, newline: str) -> bytes:
    """The file as bytes, in the line ending asked for: the working tree of this
    repo is CRLF and the box's config.yml is LF."""
    raw = text.replace("\n", newline).encode("utf-8")
    config_path.write_bytes(raw)
    return raw


def _in_sonarr():
    _FakeSonarr.series = [{"tvdbId": TVDB, "title": "Planet America", "monitored": True}]


def _post(client, **extra):
    """A save that would otherwise go straight through, with the shorter
    literal typed into the field: confirm skips the listing check, so a refusal
    here is the one under test."""
    return client.post(f"/series/{TVDB}/edit", data={
        "source_count": "2", "s1_type": "iview", "s1_value": "planet-america",
        "s2_type": "youtube", "s2_label": "channel-search", "s2_value": SEARCH,
        "s2_title_strip": SHORTER, "confirm": "1", **extra})


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_the_edit_page_says_it_cant_show_the_list_and_save_writes_nothing(web_client, newline):
    """Said before anybody presses Save, and again when they do, naming the
    source. A save would put one literal, or none, where the list is."""
    client, config_path, _ = web_client
    _in_sonarr()
    before = _put(config_path, _STORED, newline)

    page = client.get(f"/series/{TVDB}/edit")
    resp = _post(client)

    assert _named(_STORED) == [(2, 1)], "the list, on source 2"
    assert page.status_code == 200
    said = _error(page.get_data(as_text=True))
    assert said is not None and re.findall(r"\d+", said) == ["2"], "said on load, naming source 2"
    assert resp.status_code == 400
    assert _error(resp.get_data(as_text=True)) == said, "and again on Save"
    assert config_path.read_bytes() == before


def test_the_field_is_left_empty_and_not_filled_with_the_list(web_client):
    """A one-line field can't hold a list, and what str() makes of one is not
    something to show, or to save if the refusal were not there."""
    client, config_path, _ = web_client
    _in_sonarr()
    _put(config_path, _STORED, "\n")

    page = client.get(f"/series/{TVDB}/edit").get_data(as_text=True)

    assert 'name="s2_title_strip" value=""' in page
    assert "ABC News" not in page


def test_a_list_and_a_key_with_no_field_are_named_together(web_client):
    client, config_path, _ = web_client
    _in_sonarr()
    before = _put(config_path, _STORED + "        timeout: 90\n", "\n")

    resp = _post(client)

    assert _named(_STORED + "        timeout: 90\n") == [(2, 2)], "both, on source 2"
    said = _error(resp.get_data(as_text=True))
    assert resp.status_code == 400 and said is not None
    assert "timeout" in said and re.findall(r"\d+", said) == ["2"], "named together, against source 2"
    assert config_path.read_bytes() == before


def test_a_list_on_one_source_is_named_against_that_source_only(web_client):
    client, config_path, _ = web_client
    _in_sonarr()
    stored = _STORED.replace("      - type: iview\n        show: planet-america\n",
                             "      - type: youtube\n"
                             f'        url: "{SEARCH}"\n'
                             f'        title_strip: "{SHORTER}"\n')
    _put(config_path, stored, "\n")

    body = client.get(f"/series/{TVDB}/edit").get_data(as_text=True)

    assert _named(stored) == [(2, 1)], "source 1's one piece of text is the form's to show"
    assert re.findall(r"\d+", _error(body)) == ["2"]


def test_a_title_strip_posted_twice_is_written_as_the_first_and_as_text(web_client):
    """The control, and the hostile half: with no list stored the save goes
    through, and the form reads one value a field, so nothing it is sent is
    written as a list."""
    client, config_path, _ = web_client
    _in_sonarr()
    _put(config_path, _STORED.replace(f'        title_strip:\n          - "{LONGER}"\n'
                                      f'          - "{SHORTER}"\n',
                                      f'        title_strip: "{SHORTER}"\n'), "\n")

    resp = _post(client, s2_title_strip=[LONGER, SHORTER])

    assert resp.status_code == 302
    saved = YAML().load(config_path.read_text(encoding="utf-8"))["series"][0]["sources"][1]
    assert saved["title_strip"] == LONGER
    assert isinstance(saved["title_strip"], str)


def test_adding_a_series_still_writes_the_field_as_text(web_client):
    """The add form has no stored entry to refuse, and writes what is typed."""
    client, config_path, _ = web_client
    _in_sonarr()

    resp = client.post(f"/series/{TVDB}", data={
        "source_count": "1", "s1_type": "youtube", "s1_value": SEARCH,
        "s1_title_strip": [LONGER, SHORTER], "confirm": "1"})

    assert resp.status_code == 302
    entry = configwriter.get_series_entry(config_path, TVDB)
    assert entry["sources"][0]["title_strip"] == LONGER


# ── the scan's writer ───────────────────────────────────────────────────────


@needs_pyyaml
@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_the_scan_can_still_append_a_source_after_a_list(tmp_path, monkeypatch, newline):
    """Manage shows' "Also fetch from X" and auto_source append to an entry with
    configwriter.add_source_to_series, unattended for auto_source. A list at the
    end of the entry's last source is a block that the lines after it hang on,
    and it has to come through whole, with the comment above the next series
    left above it, and the file has to load."""
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(configwriter, "yaml", _PYYAML)
    monkeypatch.setattr(config_mod, "yaml", _PYYAML)
    path = tmp_path / "config.yml"
    _put(path, "sonarr:\n  url: http://sonarr.invalid\n" + _STORED
         + "  # the next one\n  - tvdb_id: 1\n    sources:\n      - type: iview\n        show: a\n",
         newline)

    configwriter.add_source_to_series(path, TVDB, {"type": "iview", "show": "another"})

    text = path.read_text(encoding="utf-8")
    assert "  # the next one\n  - tvdb_id: 1\n" in text
    sources = config_mod.Config.load(path).series[0].sources
    assert sources[1].options["title_strip"] == [LONGER, SHORTER]
    assert (sources[2].type, sources[2].options) == ("iview", {"show": "another"})
