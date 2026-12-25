"""A stored source with a key the edit form has no field for is refused, not rewritten.

update_series_entry replaces the whole entry with what the form posted, and the
form only posts what it has fields for. So a source key with no field went
without a word on the next Save. So the save is refused, the way a stored source
past the last rendered row is (web._too_many_sources). `timeout`, a real option
of iview and CuriosityStream that no field sets, is the case used here.

The check is the other way round from a list of known-dangerous keys: anything
the form neither carries nor deliberately regenerates is refused by name, so the
next key somebody teaches a source class is refused by default.

title_regex was refused this way until the form could show it. The Mr. Men
Show's @mrmenofficial source carries one, and losing it brings the wrong-episode
numbering back. It still has no field (no auth in front of the page, and a
hostile pattern can hang the fetch loop): the card shows it read-only, under no
field name, and a save copies it from the stored row, never from the post.
"""

from __future__ import annotations

import html
import re

import pytest

# names, never test functions, or they would be collected twice. See
# test_manage_season.py, which borrows the same fixture the same way.
from test_web import _FakeSonarr, web_client  # noqa: F401
from reefarr import web as web_module

_MR_MEN = ("series:\n"
           "  - tvdb_id: 1\n"
           "    sources:\n"
           "      - type: youtube\n"
           "        url: https://www.youtube.com/@mrmenofficial\n"
           "        title_regex: '^(.+?) \\| The Mr. Men Show'\n")


def _put(config_path, text: str, newline: str) -> bytes:
    """The file as bytes, in the line ending asked for. The working tree of this
    repo is CRLF and the box's config.yml is LF, and a byte-for-byte check has to
    hold on both."""
    raw = text.replace("\n", newline).encode("utf-8")
    config_path.write_bytes(raw)
    return raw


def _errors(body) -> list[str]:
    """What each error on the page says, as text. `body` is a response or its HTML."""
    if not isinstance(body, str):
        body = body.get_data(as_text=True)
    return [html.unescape(re.sub(r"<[^>]+>", "", said))
            for said in re.findall(r'<p class="error">(.*?)</p>', body, re.S)]


def _refusal(body) -> str:
    """The one error the page carries: the refusal."""
    (said,) = _errors(body)
    return said


def _numbers(said: str) -> list[str]:
    return re.findall(r"\d+", said)


def _hidden(said: str) -> list[str]:
    """The iview shows (s1 to s6 below) a refusal names."""
    return re.findall(r"\biview (s\d)\b", said)


def _series():
    _FakeSonarr.series = [{"tvdbId": 1, "title": "The Mr. Men Show", "monitored": True}]


def _post(client, **extra):
    """A save that would otherwise go straight through: confirm skips the
    listing check, so a refusal here can only be the one under test."""
    return client.post("/series/1/edit", data={
        "source_count": "1", "s1_type": "youtube",
        "s1_value": "https://www.youtube.com/@mrmenofficial", "confirm": "1", **extra,
    })


_TIMEOUT = ("series:\n"
            "  - tvdb_id: 1\n"
            "    sources:\n"
            "      - type: youtube\n"
            "        url: https://www.youtube.com/@mrmenofficial\n"
            "        timeout: 90\n")


def _saved(config_path):
    import ruamel.yaml
    return ruamel.yaml.YAML().load(config_path.read_text(encoding="utf-8"))["series"][0]


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_a_source_with_an_unowned_key_is_refused_and_the_file_is_untouched(web_client, newline):
    client, config_path, _ = web_client
    _series()
    before = _put(config_path, _TIMEOUT, newline)

    page = client.get("/series/1/edit")
    resp = _post(client)

    # said before anybody presses Save, and then again when they do
    assert page.status_code == 200
    said = _refusal(page)
    assert "timeout" in said and _numbers(said) == ["1"], "the key, by its source"
    assert resp.status_code == 400
    assert _refusal(resp) == said
    assert config_path.read_bytes() == before


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_a_title_regex_is_shown_read_only_and_kept_by_a_save(web_client, newline):
    client, config_path, _ = web_client
    _series()
    _put(config_path, _MR_MEN, newline)

    page = client.get("/series/1/edit").get_data(as_text=True)
    resp = _post(client)

    assert not _errors(page)
    # drawn, read-only, and under no name, so it is never posted
    assert ('<input type="text" id="s1_title_regex" class="mono" '
            'value="^(.+?) \\| The Mr. Men Show" readonly>') in page
    assert 'name="s1_title_regex"' not in page
    assert resp.status_code == 302
    assert _saved(config_path)["sources"][0]["title_regex"] == r"^(.+?) \| The Mr. Men Show"


def test_a_posted_title_regex_cannot_change_the_stored_one(web_client):
    """The post is never read for it: config.yml's pattern is the one written,
    whatever a stale tab or a hand-built POST sends."""
    client, config_path, _ = web_client
    _series()
    _put(config_path, _MR_MEN, "\n")

    resp = _post(client, s1_title_regex="(a+)+$", title_regex="(a+)+$")

    assert resp.status_code == 302
    assert _saved(config_path)["sources"][0]["title_regex"] == r"^(.+?) \| The Mr. Men Show"
    assert "(a+)+$" not in config_path.read_text(encoding="utf-8")


def test_a_title_regex_goes_with_its_row_past_a_blanked_one(web_client):
    """Row 2 is stored source 2 whether or not row 1 was emptied ahead of it,
    and a pattern goes with the source it was written for."""
    client, config_path, _ = web_client
    _series()
    _put(config_path, (
        "series:\n"
        "  - tvdb_id: 1\n"
        "    sources:\n"
        "      - type: iview\n"
        "        show: the-mr-men-show\n"
        "      - type: youtube\n"
        "        url: https://www.youtube.com/@mrmenofficial\n"
        "        title_regex: 'kept'\n"), "\n")

    resp = client.post("/series/1/edit", data={
        "source_count": "2", "s1_type": "iview", "s1_value": "",
        "s2_type": "youtube", "s2_value": "https://www.youtube.com/@mrmenofficial",
        "confirm": "1"})

    assert resp.status_code == 302
    sources = _saved(config_path)["sources"]
    assert len(sources) == 1 and sources[0]["title_regex"] == "kept"


def test_a_title_regex_is_dropped_with_a_type_that_ignores_it(web_client):
    """The same as a Title strip: a source changed to iview has no titles to
    tidy, and its card stops showing the pattern."""
    client, config_path, _ = web_client
    _series()
    _put(config_path, _MR_MEN, "\n")

    resp = _post(client, s1_type="iview", s1_value="the-mr-men-show")

    assert resp.status_code == 302
    assert "title_regex" not in _saved(config_path)["sources"][0]


def test_an_add_never_writes_a_title_regex(web_client):
    """An add has no stored row to carry one from, so a posted one goes nowhere."""
    client, config_path, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Beta Show", "monitored": True}]

    resp = client.post("/series/2", data={
        "source_count": "1", "s1_type": "youtube", "s1_value": "https://www.youtube.com/@x",
        "s1_title_regex": "(a+)+$", "confirm": "1"})

    assert resp.status_code == 302
    assert "title_regex" not in config_path.read_text(encoding="utf-8")


def test_the_refusal_names_the_source_it_is_about(web_client):
    client, config_path, _ = web_client
    _series()
    before = _put(config_path, (
        "series:\n"
        "  - tvdb_id: 1\n"
        "    sources:\n"
        "      - type: iview\n"
        "        show: the-mr-men-show\n"
        "      - type: youtube\n"
        "        url: https://www.youtube.com/playlist?list=PL1\n"
        "      - type: youtube\n"
        "        url: https://www.youtube.com/@mrmenofficial\n"
        "        timeout: 90\n"), "\n")

    body = client.get("/series/1/edit").get_data(as_text=True)
    resp = client.post("/series/1/edit", data={
        "source_count": "3", "s1_type": "iview", "s1_value": "the-mr-men-show",
        "s2_type": "youtube", "s2_value": "https://www.youtube.com/playlist?list=PL1",
        "s3_type": "youtube", "s3_value": "https://www.youtube.com/@mrmenofficial",
        "confirm": "1",
    })

    said = _refusal(body)
    assert "timeout" in said and _numbers(said) == ["3"], "source 3, and no other"
    assert resp.status_code == 400
    assert _refusal(resp) == said
    assert config_path.read_bytes() == before


def test_two_keys_on_one_source_are_both_named(web_client):
    """`timeout` is a real constructor option of the iview and CuriosityStream
    sources, and no field on the form sets it."""
    client, config_path, _ = web_client
    _series()
    before = _put(config_path, (
        "series:\n"
        "  - tvdb_id: 1\n"
        "    sources:\n"
        "      - type: youtube\n"
        "        url: https://www.youtube.com/@mrmenofficial\n"
        "        some_future_option: true\n"
        "        timeout: 90\n"), "\r\n")

    resp = _post(client)

    assert resp.status_code == 400
    said = _refusal(resp)
    assert _numbers(said) == ["1"]
    assert -1 < said.index("some_future_option") < said.index("timeout"), "both, as stored"
    assert config_path.read_bytes() == before


def test_keys_on_two_sources_are_named_against_their_own_source(web_client):
    client, config_path, _ = web_client
    _series()
    before = _put(config_path, (
        "series:\n"
        "  - tvdb_id: 1\n"
        "    sources:\n"
        "      - type: iview\n"
        "        show: a\n"
        "        timeout: 90\n"
        "      - type: youtube\n"
        "        url: https://www.youtube.com/@b\n"
        "        some_future_option: true\n"), "\n")

    said = _refusal(client.get("/series/1/edit"))

    # each key after its own source's number
    assert re.search(r"\b1\b[^;]*\btimeout\b[^;]*;[^;]*\b2\b[^;]*\bsome_future_option\b", said), said
    assert config_path.read_bytes() == before


def test_an_unknown_key_is_refused_by_default(web_client):
    """The point of failing closed: a key nobody has heard of yet."""
    client, config_path, _ = web_client
    _series()
    before = _put(config_path, (
        "series:\n"
        "  - tvdb_id: 1\n"
        "    sources:\n"
        "      - type: youtube\n"
        "        url: https://www.youtube.com/@mrmenofficial\n"
        "        some_future_option: true\n"), "\n")

    resp = _post(client)

    assert resp.status_code == 400
    said = _refusal(resp)
    assert "some_future_option" in said and _numbers(said) == ["1"]
    assert config_path.read_bytes() == before


def test_the_address_key_of_another_type_is_not_carried(web_client):
    """A youtube source with a `show:` beside its url: the form's youtube row
    has one address field, so `show` is a key it can't show."""
    client, config_path, _ = web_client
    _series()
    plain = ("series:\n"
             "  - tvdb_id: 1\n"
             "    sources:\n"
             "      - type: youtube\n"
             "        url: https://www.youtube.com/@x\n")
    _put(config_path, plain, "\n")
    assert not _errors(client.get("/series/1/edit"))

    _put(config_path, plain + "        show: leftover\n", "\n")

    said = _refusal(client.get("/series/1/edit"))
    assert re.search(r"\bshow\b", said) and _numbers(said) == ["1"]


def test_an_entry_with_only_carried_keys_still_saves(web_client):
    """The control: every key the form owns, on every source type that has them.
    Refusing one of these would make the form unable to save what it wrote."""
    import ruamel.yaml
    client, config_path, _ = web_client
    _series()
    _put(config_path, (
        "series:\n"
        "  - tvdb_id: 1\n"
        "    note: kept\n"
        "    sources:\n"
        "      - type: youtube\n"
        "        url: https://www.youtube.com/@x\n"
        "        label: Channel\n"
        "        title_strip: 'Show'\n"
        "        catalogue_limit: 200\n"
        "        catalogue_ttl_hours: 6\n"
        "        yt_dlp:\n"
        "          player_client: android\n"
        "          format: b\n"
        "      - type: curiositystream\n"
        "        series: '123'\n"
        "        season: 2\n"), "\n")

    page = client.get("/series/1/edit").get_data(as_text=True)
    form = web_module._form_from_entry(ruamel.yaml.YAML().load(
        config_path.read_text(encoding="utf-8"))["series"][0])
    resp = client.post("/series/1/edit", data={**form, "source_count": "2", "confirm": "1"})

    assert not _errors(page)
    assert resp.status_code == 302
    saved = ruamel.yaml.YAML().load(config_path.read_text(encoding="utf-8"))["series"][0]
    assert saved["sources"][0]["title_strip"] == "Show"
    assert saved["sources"][0]["yt_dlp"] == {"player_client": "android", "format": "b"}
    assert saved["sources"][1]["season"] == 2


def test_a_season_on_a_type_that_takes_none_is_not_a_refusal(web_client):
    """The form draws Season and Title strip on every row and deliberately drops
    them where the type would ignore them (web._parse_source). That is the form
    regenerating a key it owns, not one it can't show."""
    client, config_path, _ = web_client
    _series()
    _put(config_path, (
        "series:\n"
        "  - tvdb_id: 1\n"
        "    sources:\n"
        "      - type: iview\n"
        "        show: a\n"
        "        season: 2\n"
        "        title_strip: ' | x'\n"), "\n")

    assert not _errors(client.get("/series/1/edit"))


def test_a_posted_key_the_form_has_no_field_for_never_reaches_the_file(web_client):
    """The hostile-input half. The refusal is asked of the stored entry, and the
    entry that gets written is built only from named fields, so a title_regex
    smuggled in as a form field on an entry that had none is not written."""
    client, config_path, _ = web_client
    _series()
    _put(config_path, (
        "series:\n"
        "  - tvdb_id: 1\n"
        "    sources:\n"
        "      - type: youtube\n"
        "        url: https://www.youtube.com/@x\n"), "\n")

    resp = client.post("/series/1/edit", data={
        "source_count": "1", "s1_type": "youtube", "s1_value": "https://www.youtube.com/@x",
        "s1_title_regex": "(a+)+$", "s1_timeout": "9999", "title_regex": "(a+)+$",
        "s1_yt_dlp": "x", "confirm": "1",
    })

    assert resp.status_code == 302
    text = config_path.read_text(encoding="utf-8")
    assert "title_regex" not in text and "timeout" not in text and "(a+)+$" not in text


def test_a_post_cannot_talk_its_way_past_the_refusal(web_client):
    """The stored file decides, not the form: naming the key, blanking the
    source, or leaving `confirm` off changes nothing."""
    client, config_path, _ = web_client
    _series()
    before = _put(config_path, _TIMEOUT, "\n")

    for data in ({"s1_timeout": "x"}, {"s1_type": "iview", "s1_value": "other"},
                 {"confirm": ""}, {"source_count": "0"}):
        resp = client.post("/series/1/edit", data={
            "source_count": "1", "s1_type": "youtube",
            "s1_value": "https://www.youtube.com/@mrmenofficial", "confirm": "1", **data})
        assert resp.status_code == 400, data
        assert config_path.read_bytes() == before, data


def test_a_series_past_the_row_ceiling_keeps_its_own_message(web_client):
    """Both refusals live on the same two pages; the older one is not replaced."""
    client, config_path, _ = web_client
    _series()
    rows = "".join(f"      - type: iview\n        show: s{i}\n" for i in range(1, 7))
    before = _put(config_path, "series:\n  - tvdb_id: 1\n    sources:\n" + rows, "\n")

    said = _refusal(client.get("/series/1/edit"))

    assert _hidden(said) == ["s5", "s6"], "the sources past the last row, by what they are"
    assert config_path.read_bytes() == before


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_the_row_ceiling_message_wins_over_an_unowned_key(web_client, newline):
    """A series that trips both refusals says the older one, on both pages.

    _form_refusal checks the sources past the last row first: that is the bigger
    hole (a whole source deleted), and the keys on the rows it has to hide can't
    be seen to anyway. A test with only one of the two present passes whichever
    way round the checks are written, so this entry carries both."""
    client, config_path, _ = web_client
    _series()
    rows = "".join(f"      - type: iview\n        show: s{i}\n" for i in range(1, 7))
    rows = rows.replace("        show: s1\n", "        show: s1\n        timeout: 30\n")
    before = _put(config_path, "series:\n  - tvdb_id: 1\n    sources:\n" + rows, newline)

    page = client.get("/series/1/edit")
    resp = client.post("/series/1/edit", data={
        "source_count": "6", "s1_type": "iview", "s1_value": "s1", "confirm": "1"})

    assert page.status_code == 200 and resp.status_code == 400
    for body in (page, resp):
        said = _refusal(body)
        assert _hidden(said) == ["s5", "s6"] and "6" in _numbers(said), "of its 6 sources"
        assert "timeout" not in said, "the row ceiling's refusal, not the key's"
    assert config_path.read_bytes() == before
