"""Config.load refuses an option under a source that isn't the kind it is read as.

A source's options are handed to its class as they are, and PyYAML reads YAML 1.1,
where a bare yes, no, on or off is a bool. So without a check `title_strip: yes` or
`url: yes` loads and the source raises on its first video of every cycle, and
`catalogue_limit: yes` is int(True): a listing one video deep that nothing says
anything about. Every option a source takes has a kind (config.SOURCE_OPTIONS), and
a value that isn't one is refused when the file loads, the way every other shape
Config.load can't use is: fatal at the first load, the last good config kept
mid-run, and the web UI's page that says what is wrong. The refusal names the
series, the source (by number, and by label or type) and the option, says what it
has to be, and where YAML read a value meant as text as something else, how to
write it so it's text. It never says the value: an address can carry a login.

The tests are in four groups: what is refused and what it says, what still loads
(the example config's sources included), the refusal reaching the loop and the web
UI, and the table against the source classes, so that an option can't be added
without its kind. Most of it hands Config.load the parsed value through the suite's
stubbed PyYAML; what YAML makes of a bare word is the premise of the rest, so that
part runs the real one.
"""

from __future__ import annotations

import datetime as dt
import html
import inspect
import logging
import math
import re
import types
from pathlib import Path

import pytest
from helpers import real_pyyaml

import reefarr.__main__ as cli
import reefarr.config as config_mod
from reefarr import web as web_module
from reefarr.sources import REGISTRY

ROOT = Path(__file__).resolve().parent.parent

TVDB = 4242

# A source of each type with its address, for an option to be put under.
_BASE = {
    "youtube": {"type": "youtube", "url": "https://www.youtube.com/@base"},
    "iview": {"type": "iview", "show": "planet-america"},
    "curiositystream": {"type": "curiositystream", "series": "https://curiositystream.com/series/2"},
}

# What YAML makes of a bare word, number or date meant as text (`yes`, `off`,
# `987654`, `98765.4321`, `1999-12-31`, `1999-12-31 10:00:00`): each is
# something a refusal that quoted the value would show. A date with a time on
# it is a datetime, which is a date too.
_DATE = dt.date(1999, 12, 31)
_DATETIME = dt.datetime(1999, 12, 31, 10, 0)
_SCALARS = [True, False, 987654, 98765.4321, _DATE, _DATETIME]
# ...and what isn't text however it's written
_SHAPES = [["sekrit-in-a-list"], {"sekrit-key": "sekrit-value"}]

# option: (the type it's put under, values that load, values that are refused,
# what a refusal says it has to be)
CASES = {
    "label": ("youtube", ["playlist", "", None], _SCALARS + _SHAPES, "text"),
    # ...a list of it too, each item taken out in turn (tests/test_title_strip_list.py)
    "title_strip": ("youtube", [" | Planet America", "", None,
                                [" | Planet America | ABC News", " | Planet America"]],
                    _SCALARS + [{"sekrit-key": "sekrit-value"}, [], ["sekrit-in-a-list", ""]],
                    "text, or a list of text that isn't empty and has no empty item"),
    "title_regex": ("youtube", [r"^(.+?) \| Some Show", "", None], _SCALARS + _SHAPES, "text"),
    "url": ("youtube", ["https://www.youtube.com/@ZeeKayEducation"],
            _SCALARS + _SHAPES + [None], "text"),
    "show": ("iview", ["planet-america", "7.30"], _SCALARS + _SHAPES + [None], "text"),
    "series": ("curiositystream", ["https://curiositystream.com/series/2", "2063", 2063],
               [True, False, 98765.4321, 2063.0, _DATE, None] + _SHAPES,
               "a series id or its address"),
    # "9" * 5000: more digits than int() reads out of text, refused by name all
    # the same
    "timeout": ("iview", [30, 2.5],
                [True, False, "30", "2.5", "1e3", "1.0e3", "030", "9" * 5000, "sekrit-word",
                 None, math.nan, math.inf, _DATE] + _SHAPES,
                "a number of seconds"),
    "catalogue_limit": ("youtube", [40, 700, 0, 40.0, "40"],
                        [True, False, 2.5, "40.0", "2.5", "sekrit-word", "", None, math.nan,
                         math.inf, _DATE] + _SHAPES, "a whole number"),
    "catalogue_ttl_hours": ("youtube", [24, 0, 0.5, "24"],
                            [True, False, "sekrit-word", "", None, math.nan, -math.inf, "nan",
                             "inf", 10 ** 400, _DATE] + _SHAPES, "a number of hours"),
}


def _params(good: bool, keep=lambda option, value: True):
    """CASES as pytest params: (option, value), for the values that load or for
    the ones that are refused, narrowed by `keep`."""
    out = []
    for option, (_, loads, refused, _) in CASES.items():
        for i, value in enumerate(loads if good else refused):
            if keep(option, value):
                out.append(pytest.param(option, value, id=f"{option}-{type(value).__name__}-{i}"))
    return out


def _text(option) -> bool:
    """An option that takes text: on its own, or as title_strip does, a list of it too."""
    return CASES[option][3].startswith("text")


def _quotes_fix(option, value) -> bool:
    """A value meant as text that YAML read as something else, which double
    quotes make text again."""
    return _text(option) and isinstance(value, (bool, int, float, dt.date))


def _not_a_switch(option, value) -> bool:
    """A yes or a no where something other than text goes."""
    return not _text(option) and isinstance(value, bool)


# A number in quotes where the option takes the number and not the text, and
# the number YAML reads it as with them taken off. "1e3", "1.0e3" and "030"
# are not here: without quotes YAML 1.1 reads the first two as text (its
# exponent needs a point and a sign) and the third as the octal 24, so taking
# them off isn't the way out.
_UNQUOTED = {("timeout", "30"): 30, ("timeout", "2.5"): 2.5, ("catalogue_limit", "40.0"): 40.0}


def _unquoting_fixes(option, value) -> bool:
    return isinstance(value, str) and (option, value) in _UNQUOTED


def _load(raw, tmp_path, monkeypatch):
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: raw)
    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")
    return config_mod.Config.load(path)


def _series(*sources) -> dict:
    return {"series": [{"tvdb_id": TVDB, "sources": [dict(s) for s in sources]}]}


def _with(option, value) -> dict:
    """One series with one source of the type CASES puts `option` under, holding
    `value` for it."""
    stype = CASES[option][0]
    return _series({**_BASE[stype], option: value})


def _refusal(raw, tmp_path, monkeypatch) -> str:
    with pytest.raises(SystemExit) as raised:
        _load(raw, tmp_path, monkeypatch)
    return str(raised.value)


def _named(option) -> str:
    """How a refusal starts for `option` under the source _with builds."""
    stype, _, _, kind = CASES[option]
    return f"config.yml: series {TVDB}, source 1 ({stype}): {option}: has to be {kind}"


# ── what is refused, and what it says ───────────────────────────────────────


@pytest.mark.parametrize("option, value", _params(good=False))
def test_a_value_that_isnt_the_kind_its_read_as_is_refused_by_name(
        tmp_path, monkeypatch, option, value):
    """Named by series, by source number and type (the label is what's wrong in
    the label's cases, so it can't name the source), and by option, with what the
    option has to be. Never the value: what an address holds can be a login."""
    said = _refusal(_with(option, value), tmp_path, monkeypatch)

    assert said.startswith(_named(option))
    assert "sekrit" not in said
    if value != "":
        assert str(value) not in said


@pytest.mark.parametrize("option, value", _params(good=False, keep=_quotes_fix))
def test_text_that_yaml_read_as_something_else_is_told_to_go_in_double_quotes(
        tmp_path, monkeypatch, option, value):
    """`title_strip: yes`, `show: 7.30` and `label: 2019-01-01` are each text to
    the person who wrote them, and a bool, a number and a date to PyYAML. The
    way out is the same for all three."""
    said = _refusal(_with(option, value), tmp_path, monkeypatch)

    read_as = ("true or false (a bare yes, no, on or off is one)" if isinstance(value, bool)
               else "a date" if isinstance(value, dt.date) else "a number")
    assert said == f"{_named(option)}, and YAML read it as {read_as}. Write it in double quotes"


@pytest.mark.parametrize("option, value", _params(good=False, keep=_not_a_switch))
def test_a_yes_or_no_where_a_number_or_an_id_goes_is_said_as_not_true_or_false(
        tmp_path, monkeypatch, option, value):
    """`catalogue_limit: yes` was int(True), a listing one video deep. Quoting it
    is no way out there, so the refusal says what it is instead."""
    said = _refusal(_with(option, value), tmp_path, monkeypatch)

    assert said == f"{_named(option)}, not true or false"


@pytest.mark.parametrize("option, value", _params(good=False, keep=_unquoting_fixes))
def test_a_number_in_quotes_where_the_number_goes_is_told_to_take_them_off(
        tmp_path, monkeypatch, option, value):
    """`timeout: "30"` is 30 seconds to whoever wrote it and text to requests,
    which refuses it, so every listing request fails. The quotes are the whole
    problem, and the refusal says so."""
    said = _refusal(_with(option, value), tmp_path, monkeypatch)

    assert said == f"{_named(option)}, and in quotes it is text. Write it without them"


@pytest.mark.parametrize("option, value", _params(
    good=False, keep=lambda o, v: not (_quotes_fix(o, v) or _not_a_switch(o, v)
                                       or _unquoting_fixes(o, v))))
def test_a_value_quotes_cant_fix_is_told_only_what_it_has_to_be(tmp_path, monkeypatch,
                                                                option, value):
    """A list, a block, nothing at all, or a number that isn't one the option
    takes: there is no way to write that value as one, so the refusal says what
    goes there and stops. So is a number in quotes that, with them taken off,
    YAML would read as text or as some other number (1e3, 030)."""
    said = _refusal(_with(option, value), tmp_path, monkeypatch)

    assert said == _named(option)


def test_the_source_is_named_by_its_number_and_its_label(tmp_path, monkeypatch):
    """As the yt_dlp: block's refusal names it, by label where there is one, and
    with the number too, since two sources of one type are told apart by it."""
    raw = _series(_BASE["iview"], {**_BASE["youtube"], "label": "channel-search",
                                    "title_strip": True})

    said = _refusal(raw, tmp_path, monkeypatch)

    assert said.startswith(f"config.yml: series {TVDB}, source 2 (channel-search): "
                           "title_strip: has to be text")


def test_an_empty_label_names_the_source_by_its_type(tmp_path, monkeypatch):
    """SourceSpec.label reads an empty label as no label, and so does this."""
    raw = _series({**_BASE["youtube"], "label": "", "catalogue_limit": True})

    said = _refusal(raw, tmp_path, monkeypatch)

    assert said.startswith(f"config.yml: series {TVDB}, source 1 (youtube): catalogue_limit:")


def test_a_series_with_no_tvdb_id_is_named_by_where_it_is(tmp_path, monkeypatch):
    raw = {"series": [{"sources": [{**_BASE["youtube"], "url": True}]}]}

    said = _refusal(raw, tmp_path, monkeypatch)

    assert said.startswith("config.yml: series: entry 1, source 1 (youtube): url: has to be text")


@pytest.mark.parametrize("stype", list(_BASE))
def test_an_option_is_held_to_its_kind_whatever_the_type_it_is_under(tmp_path, monkeypatch,
                                                                     stype):
    """As a source's season: is (config._season): a value that isn't the kind is
    a typo whichever type it was typed under, and iview and CuriosityStream drop
    a title_strip today only because they don't read one yet."""
    said = _refusal(_series({**_BASE[stype], "title_strip": True}), tmp_path, monkeypatch)

    assert said.startswith(f"config.yml: series {TVDB}, source 1 ({stype}): title_strip: "
                           "has to be text")


# ── what still loads ────────────────────────────────────────────────────────


@pytest.mark.parametrize("option, value", _params(good=True))
def test_a_value_of_its_kind_loads_and_is_handed_on_as_it_was(tmp_path, monkeypatch,
                                                              option, value):
    """The check doesn't convert anything: the source and the runner read what
    the file holds, as they always have. A "40" is a whole number to the int()
    the runner reads catalogue_limit with, and nothing after the key is how a
    title_strip, a title_regex and a label say there isn't one."""
    cfg = _load(_with(option, value), tmp_path, monkeypatch)

    got = cfg.series[0].sources[0].options[option]
    assert got == value
    assert type(got) is type(value)


def test_a_key_no_source_reads_still_loads_as_it_was(tmp_path, monkeypatch):
    """Config.load lets an option it doesn't know through, and the source drops
    it (**_ignored). The series form is what refuses to save over one
    (web._unshowable_keys)."""
    source = {**_BASE["youtube"], "made_up": True, "notes": ["sekrit-in-a-list"]}

    cfg = _load(_series(source), tmp_path, monkeypatch)

    assert cfg.series[0].sources[0].options == {k: v for k, v in source.items() if k != "type"}


# ── with the real PyYAML: the premise, the fix, the loop and the web UI ────


# the real PyYAML, past conftest's stub, or None where it isn't installed
_PYYAML = real_pyyaml()

needs_pyyaml = pytest.mark.skipif(_PYYAML is None, reason="PyYAML isn't installed")


@pytest.fixture
def real_yaml(monkeypatch):
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod, "yaml", _PYYAML)


_FIRST = "url: https://www.youtube.com/@first"


def _file(tmp_path, *lines: str, stype: str = "youtube", address: str = _FIRST) -> Path:
    """A config.yml with one series and one source, `lines` written under it."""
    path = tmp_path / "config.yml"
    path.write_text(
        "sonarr:\n"
        "  url: http://sonarr.invalid\n"
        "series:\n"
        f"  - tvdb_id: {TVDB}\n"
        "    sources:\n"
        f"      - type: {stype}\n"
        f"        {address}\n"
        + "".join(f"        {line}\n" for line in lines),
        encoding="utf-8")
    return path


@needs_pyyaml
@pytest.mark.parametrize("bare", ["yes", "No", "on", "OFF", "true"])
def test_a_bare_yes_or_no_is_refused_and_quoting_it_loads_it_as_text(tmp_path, real_yaml,
                                                                     bare):
    """The case this exists for, read by the parser that reads config.yml. The
    refusal's way out is the fix: quoted, the same word loads as the text it is."""
    with pytest.raises(SystemExit) as raised:
        config_mod.Config.load(_file(tmp_path, f"title_strip: {bare}"))

    said = str(raised.value)
    assert said.startswith(f"config.yml: series {TVDB}, source 1 (youtube): title_strip: "
                           "has to be text, or a list of text that isn't empty and has no "
                           "empty item, and YAML read it as true or false")
    assert said.endswith("Write it in double quotes")

    cfg = config_mod.Config.load(_file(tmp_path, f'title_strip: "{bare}"'))
    assert cfg.series[0].sources[0].options["title_strip"] == bare


@needs_pyyaml
@pytest.mark.parametrize("bare, read_as", [
    ("7.30", "a number"),        # 7.3 to PyYAML
    ("0730", "a number"),        # YAML 1.1 octal: 472
    ("1:30", "a number"),        # sexagesimal: 90
    ("2019-01-01", "a date"),
    ("2019-01-01 10:00:00", "a date"),    # a datetime
], ids=["float", "octal", "sexagesimal", "date", "datetime"])
def test_a_bare_number_or_date_meant_as_text_is_refused_and_quoting_it_loads(
        tmp_path, real_yaml, bare, read_as):
    """An iview slug that looks like a number is read as a different one, so
    the address it names isn't the one written."""
    with pytest.raises(SystemExit) as raised:
        config_mod.Config.load(_file(tmp_path, stype="iview", address=f"show: {bare}"))

    assert str(raised.value) == (f"config.yml: series {TVDB}, source 1 (iview): show: has to "
                                 f"be text, and YAML read it as {read_as}. Write it in double "
                                 "quotes")

    cfg = config_mod.Config.load(_file(tmp_path, stype="iview", address=f'show: "{bare}"'))
    assert cfg.series[0].sources[0].options["show"] == bare


@needs_pyyaml
def test_a_yes_for_how_deep_to_list_is_refused_rather_than_read_as_one(tmp_path, real_yaml):
    """int(True) is 1: a source that lists one video every cycle and says
    nothing about why."""
    with pytest.raises(SystemExit) as raised:
        config_mod.Config.load(_file(tmp_path, "catalogue_limit: yes"))

    assert str(raised.value) == (f"config.yml: series {TVDB}, source 1 (youtube): "
                                 "catalogue_limit: has to be a whole number, not true or false")


@needs_pyyaml
@pytest.mark.parametrize("option, text", list(_UNQUOTED))
def test_a_number_told_to_lose_its_quotes_loads_without_them(tmp_path, real_yaml, option,
                                                             text):
    """The way out the refusal gives is the fix, read by the parser that reads
    config.yml: without its quotes the same text loads as the number it says."""
    stype = CASES[option][0]
    # the address line of _BASE's source of that type, as config.yml has it
    address = next(f"{key}: {value}" for key, value in _BASE[stype].items() if key != "type")

    with pytest.raises(SystemExit) as raised:
        config_mod.Config.load(_file(tmp_path, f'{option}: "{text}"', stype=stype,
                                     address=address))

    assert str(raised.value) == (f"config.yml: series {TVDB}, source 1 ({stype}): {option}: "
                                 f"has to be {CASES[option][3]}, and in quotes it is text. "
                                 "Write it without them")

    got = config_mod.Config.load(_file(tmp_path, f"{option}: {text}", stype=stype,
                                       address=address)).series[0].sources[0].options[option]
    assert got == _UNQUOTED[(option, text)]
    assert type(got) is type(_UNQUOTED[(option, text)])


# Text a refusal can find in quotes where a number goes: plain decimal numbers,
# which it reads, and the rest, which it leaves alone. YAML reads some of the
# rest as a number too, and some of those as another number than Python does.
# The last three are 30 in Arabic-Indic digits, after a space and after a
# no-break space. int() reads each as 30, and YAML reads the first and the
# last as text.
_PLAIN = ["30", "2.5", "40.0", "0", "-5", "+5", "30."]
_NOT_PLAIN = ["030", "1e3", "1.0e3", "1.0e+3", "1_000", ".5", "1:30", "0x1E", ".nan",
              "\u0663\u0660", " 30", "\u00a030"]


@needs_pyyaml
@pytest.mark.parametrize("text", _PLAIN + _NOT_PLAIN)
def test_a_number_read_out_of_quotes_is_the_one_yaml_reads_without_them(text):
    """What the refusal asks of the option is what it would be given with the
    quotes off: the number the parser that reads config.yml makes of the same
    text, an int or a float as it reads it. Where it can't be sure of that it
    reads no number at all, and the refusal says nothing about quotes."""
    number = config_mod._unquoted(text)

    if text in _PLAIN:
        assert number is not None
    if number is not None:
        read = _PYYAML.safe_load(text)
        assert number == read
        assert type(number) is type(read)


@needs_pyyaml
def test_every_source_in_the_example_config_still_loads_as_written(tmp_path, real_yaml):
    """A new install starts from config.example.yml, so every source in it has to
    load, its options handed on as written. Its title_regex is commented out, as
    an example to copy, so the file is loaded again with it in."""
    text = (ROOT / "config.example.yml").read_text(encoding="utf-8")
    commented = r"# title_regex: '^(.+?) \| Some Show'"
    assert commented in text
    path = tmp_path / "config.yml"

    for version in (text, text.replace(commented, commented[2:])):
        path.write_text(version, encoding="utf-8")
        written = [{k: v for k, v in source.items() if k != "type"}
                   for entry in _PYYAML.safe_load(version)["series"]
                   for source in entry["sources"]]

        cfg = config_mod.Config.load(path)

        assert written
        assert [source.options for spec in cfg.series for source in spec.sources] == written
    assert any(options.get("title_regex") == r"^(.+?) \| Some Show" for options in written)


@needs_pyyaml
def test_a_refusal_mid_run_keeps_the_last_good_config(tmp_path, real_yaml, monkeypatch,
                                                      caplog):
    """The loop re-reads config.yml every cycle. A hand edit that writes a bare
    yes is a refusal at the first load, and mid-run the cycle runs on what loaded
    last, with the refusal in the log."""
    path = _file(tmp_path)
    good = config_mod.Config.load(path)
    sonarr = object()
    _file(tmp_path, "title_strip: yes")
    monkeypatch.setattr(cli, "Sonarr", lambda *a: pytest.fail("rebuilt Sonarr from a bad config"))

    with caplog.at_level(logging.ERROR):
        cfg, kept = cli._reload(types.SimpleNamespace(config=path, limit=None), good, sonarr)

    assert cfg is good
    assert kept is sonarr
    assert "carrying on with the last good one" in caplog.text
    assert f"series {TVDB}, source 1 (youtube): title_strip: has to be text" in caplog.text


@needs_pyyaml
def test_the_web_ui_says_the_refusal_and_does_not_fall_over(tmp_path, real_yaml, monkeypatch):
    """Every page is the config-refused page, the poll included, saying what is
    wrong where the reader can fix it."""
    monkeypatch.setattr(web_module, "Config", config_mod.Config)
    client = web_module.create_app(str(_file(tmp_path, "title_strip: yes"))).test_client()

    for url in ("/", "/manage", "/progress.json"):
        body = html.unescape(" ".join(client.get(url).get_data(as_text=True).split()))

        assert f"series {TVDB}, source 1 (youtube): title_strip: has to be text" in body, url
        assert "Traceback" not in body, url


# ── the table can't drift from the options the sources take ─────────────────

# A source class's option with a check of its own, and so not in the table.
_CHECKED_ON_THEIR_OWN = {"season"}   # config._season


def _takes() -> set[str]:
    """Every option a shipped source class takes: its constructor's named
    parameters. **_ignored is how the classes drop what they don't read."""
    names = set()
    for cls in REGISTRY.values():
        for name, param in inspect.signature(cls.__init__).parameters.items():
            if name != "self" and param.kind not in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
                names.add(name)
    return names


def _read_off_options() -> set[str]:
    """Every option read off a source's options by name anywhere in the package,
    in double quotes or single (the package writes single ones inside
    f-strings): SourceSpec.label's, and the runner's and the series form's
    catalogue_limit and catalogue_ttl_hours."""
    names = set()
    for path in (ROOT / "reefarr").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        names |= set(re.findall(r"""\boptions\.get\(\s*["'](\w+)["']""", text))
        names |= set(re.findall(r"""\boptions\[\s*["'](\w+)["']\s*\]""", text))
    return names


def test_every_option_a_source_class_takes_has_a_kind():
    """A parameter added to a source class without a kind here is a value that
    loads whatever it is and raises in the middle of a run."""
    takes = _takes()

    assert _CHECKED_ON_THEIR_OWN <= takes
    assert takes - _CHECKED_ON_THEIR_OWN <= set(config_mod.SOURCE_OPTIONS)


def test_every_option_read_off_a_source_has_a_kind_and_the_table_holds_nothing_else():
    """The same for an option read off SourceSpec.options rather than taken by a
    class, and the other way round: a kind for an option nothing reads would
    refuse a key that is let through as unknown everywhere else."""
    read = _read_off_options()

    assert {"label", "catalogue_limit", "catalogue_ttl_hours"} <= read
    assert set(config_mod.SOURCE_OPTIONS) == (_takes() | read) - _CHECKED_ON_THEIR_OWN
