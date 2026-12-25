"""A refused save draws the form the operator opened: an edit's, or an add's.

_save must not pass the redirect key ("edited"/"added") to the template as its
mode: series_form.html tests for "edit", so every refused edit would come back
titled "edited X", saying "this adds the series" over a "Save this series"
button. A refusal an edit meets (a stored key the form has no field for)
lands on exactly that page.
"""

from __future__ import annotations

import re

# names, never test functions, or they would be collected twice
from test_web import _FakeSonarr, web_client  # noqa: F401

_MR_MEN = ("series:\n"
           "  - tvdb_id: 1\n"
           "    sources:\n"
           "      - type: youtube\n"
           "        url: https://www.youtube.com/@mrmenofficial\n"
           "        timeout: 90\n")


def _mode_marks(page: str) -> tuple[str, str]:
    """What tells an edit form from an add form: the line under its heading, after the TVDB
    id, and its Save button."""
    intro = re.search(r'<p class="hint">[^<]*<span class="mono">\d+</span>(.*?)</p>', page, re.S)
    button = re.findall(r'<button type="submit">(.*?)</button>', page, re.S)[-1]
    return intro.group(1), button


def _title(page: str) -> str:
    return re.search(r"<title>(.*?)</title>", page, re.S).group(1)


def _errors(page: str) -> list[str]:
    return re.findall(r'<p class="error">(.*?)</p>', page, re.S)


def test_a_refused_edit_says_edit_where_the_get_did(web_client):
    client, config_path, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Alpha Show", "monitored": True},
                          {"tvdbId": 2, "title": "Beta Show", "monitored": True}]
    config_path.write_text(_MR_MEN, encoding="utf-8")

    got = client.get("/series/1/edit").get_data(as_text=True)
    add = client.get("/series/2").get_data(as_text=True)
    resp = client.post("/series/1/edit", data={
        "source_count": "1", "s1_type": "youtube",
        "s1_value": "https://www.youtube.com/@mrmenofficial", "confirm": "1"})
    body = resp.get_data(as_text=True)

    assert resp.status_code == 400
    (error,) = _errors(body)
    assert "timeout" in error, "the stored key the form has no field for"
    # the refusal page and the page it refused are the same form, and not the add form
    assert _title(body) == _title(got) and "Alpha Show" in _title(body)
    assert _mode_marks(body) == _mode_marks(got)
    assert _mode_marks(body)[0] != _mode_marks(add)[0]


def test_a_refused_add_still_says_add(web_client):
    client, config_path, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Alpha Show", "monitored": True},
                          {"tvdbId": 2, "title": "Beta Show", "monitored": True}]
    config_path.write_text(_MR_MEN, encoding="utf-8")

    got = client.get("/series/2").get_data(as_text=True)
    edit = client.get("/series/1/edit").get_data(as_text=True)
    # no source: refused by the form's own parse, before anything is written
    resp = client.post("/series/2", data={"source_count": "1"})
    body = resp.get_data(as_text=True)

    assert resp.status_code == 400
    assert len(_errors(body)) == 1
    assert _title(body) == _title(got) and "Beta Show" in _title(body)
    assert _mode_marks(body) == _mode_marks(got)
    assert _mode_marks(body)[0] != _mode_marks(edit)[0]


def test_a_saved_edit_and_a_saved_add_still_redirect_with_their_banner_keys(web_client):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Alpha Show", "monitored": True},
                          {"tvdbId": 2, "title": "Beta Show", "monitored": True}]
    form = {"source_count": "1", "s1_type": "iview", "s1_value": "some-show", "confirm": "1"}

    edited = client.post("/series/1/edit", data=form)
    added = client.post("/series/2", data=form)

    assert "edited=Alpha" in edited.headers["Location"]
    assert "added=Beta" in added.headers["Location"]
