"""What one form post can make a config.yml save cost, and what it takes to post one.

configwriter holds one lock from a save's load to its rename, so a save that takes long
is a wait for every page that goes through configwriter, and a body with no upper bound
is a way to make one. Three things bound it, all before anything is written:

  * the request body as a whole is capped at 128 KB, urlencoded or multipart, with a
    Content-Length that says so (a 413);
  * a POST that does not say how long its body is (chunked, or no length at all) is
    refused with a 411, because a length that is not stated cannot be compared with the
    cap: werkzeug cuts the body off at it and the form is saved short;
  * a seasons list may not grow past 100 numbers, or past what the stored entry already
    has: an unchanged Save of a series numbered by calendar year stays a no-op.

The numbers are written out, not read off web's constants: a cap that moved would
otherwise take its own test with it.

A chunked body is only ever a chunked body on a real server (the WSGI server is what
takes the chunking off), so those go to a real threaded werkzeug server on a free port
on 127.0.0.1, as app.run makes one.
"""
from __future__ import annotations

import contextlib
import http.client
import re
import threading
import urllib.parse

from werkzeug.serving import make_server

from test_web import _FakeSonarr, web_client  # noqa: F401
from reefarr import configwriter

_CAP = 128 * 1024
_FORM = {"source_count": "1", "s1_type": "iview", "s1_value": "same", "note": "hello", "confirm": "1"}
_URLENCODED = {"Content-Type": "application/x-www-form-urlencoded"}


def _config(seasons: list[int] | None = None) -> str:
    listed = "" if seasons is None else f"    seasons: [{', '.join(str(n) for n in seasons)}]\n"
    return ("sonarr:\n  url: http://sonarr:8989\n\nseries:\n"
            "  - tvdb_id: 1\n    sources:\n      - type: iview\n        show: other\n"
            f"  - tvdb_id: 2\n    note: hello\n{listed}    sources:\n      - type: iview\n        show: same\n")


def _setup(web_client, seasons: list[int] | None = None):
    client, config_path, _ = web_client
    config_path.write_text(_config(seasons), encoding="utf-8", newline="")
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Two", "monitored": True}]
    return client, config_path


def _seasons_field(numbers) -> str:
    return ",".join(str(n) for n in numbers)


def _entry(config_path, tvdb_id: int = 2):
    return configwriter.get_series_entry(config_path, tvdb_id)


def _room(resp) -> str:
    """The first number the form's refusal says: how many seasons it may hold."""
    error = re.search(r'<p class="error">.*?<span>(.*?)</span></p>', resp.get_data(as_text=True), re.S)
    assert error, "no refusal on the form"
    return re.findall(r"\d+", error.group(1))[0]


@contextlib.contextmanager
def _serving(app):
    """The app on a real threaded server, port 0 so the OS picks a free one."""
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def _chunked_post(port: int, path: str, body: bytes) -> int:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        conn.request("POST", path, body=iter([body]), encode_chunked=True,
                     headers={**_URLENCODED, "Transfer-Encoding": "chunked"})
        return conn.getresponse().status
    finally:
        conn.close()


def _post_with_a_length(port: int, path: str, body: bytes) -> int:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        conn.request("POST", path, body=body, headers=_URLENCODED)
        return conn.getresponse().status
    finally:
        conn.close()


# ── a body with no stated length ─────────────────────────────────────────


def test_a_chunked_post_is_refused_with_a_411_and_config_yml_is_left_alone(web_client):
    """A chunked body has no length to hold to the cap, so werkzeug cuts it off at
    128 KB and the save goes ahead with what came before the cut. What is refused is
    the chunking, not the size: a form of a few bytes is refused the same."""
    client, config_path = _setup(web_client)
    before = config_path.read_bytes()

    with _serving(client.application) as port:
        status = _chunked_post(port, "/series/2/edit", urllib.parse.urlencode(_FORM).encode())

    assert status == 411
    assert config_path.read_bytes() == before


def test_a_post_with_no_length_at_all_is_refused_with_a_411(web_client):
    """What `curl -X POST` sends with nothing after it: no Content-Length and no
    chunking. It is refused for the same reason, and a browser never sends one."""
    client, config_path = _setup(web_client)
    before = config_path.read_bytes()

    with _serving(client.application) as port:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        try:
            conn.putrequest("POST", "/series/2/edit")
            conn.putheader("Content-Type", _URLENCODED["Content-Type"])
            conn.endheaders()
            status = conn.getresponse().status
        finally:
            conn.close()

    assert status == 411
    assert config_path.read_bytes() == before


def test_every_post_route_refuses_a_chunked_body(web_client):
    """The refusal is the app's, not one route's: a route added later is covered, and
    the ones that post nothing worth reading (Run now) are too. The header is what
    makes werkzeug call the length unknown, so this needs no server."""
    client, config_path = _setup(web_client)
    before = config_path.read_bytes()
    posts = [rule for rule in client.application.url_map.iter_rules() if "POST" in rule.methods]
    assert len(posts) > 10    # a sweep that found none would pass vacuously

    for rule in posts:
        url = "/" + "/".join("1" if part.startswith("<") else part
                             for part in rule.rule.strip("/").split("/"))
        refused = client.post(url, data=_FORM, headers={"Transfer-Encoding": "chunked"})
        assert refused.status_code == 411, rule.rule

    assert config_path.read_bytes() == before


def test_a_form_that_has_a_length_is_not_refused_for_want_of_one(web_client):
    """What a browser sends, through a real server: a form with its Content-Length
    saves, and a POST with no fields at all (the Run now button) carries
    Content-Length: 0, which is a length."""
    client, config_path = _setup(web_client)

    with _serving(client.application) as port:
        saved = _post_with_a_length(port, "/series/2/edit",
                                    urllib.parse.urlencode({**_FORM, "note": "edited"}).encode())
        empty = _post_with_a_length(port, "/run/1", b"")

    assert saved == 302
    assert empty == 302
    assert _entry(config_path)["note"] == "edited"


# ── a body of any length that is over the cap ────────────────────────────


def test_a_body_of_many_fields_each_under_the_cap_is_refused_as_a_whole(web_client):
    """Multipart is capped per field by werkzeug unless the body is capped: three
    fields of 100 KB are each well inside a 128 KB limit and 300 KB together. A
    hostile form has as many fields as it likes."""
    client, config_path = _setup(web_client)
    before = config_path.read_bytes()

    refused = client.post("/series/2/edit", content_type="multipart/form-data", data={
        **_FORM, "note": "x" * 100_000, "pad1": "y" * 100_000, "pad2": "z" * 100_000})

    assert refused.status_code == 413
    assert config_path.read_bytes() == before

    saved = client.post("/series/2/edit", content_type="multipart/form-data",
                        data={**_FORM, "note": "edited"})

    assert saved.status_code == 302
    assert _entry(config_path)["note"] == "edited"


def test_one_field_over_the_cap_is_refused_and_a_body_of_exactly_the_cap_is_saved(web_client):
    client, config_path = _setup(web_client)
    before = config_path.read_bytes()
    empty = len(urllib.parse.urlencode({**_FORM, "note": ""}))

    huge = client.post("/series/2/edit", data={**_FORM, "note": "x" * 1_200_000})

    assert huge.status_code == 413
    assert config_path.read_bytes() == before

    over = client.post("/series/2/edit", data={**_FORM, "note": "x" * (_CAP + 1 - empty)})

    assert over.status_code == 413
    assert config_path.read_bytes() == before

    at_the_cap = client.post("/series/2/edit", data={**_FORM, "note": "x" * (_CAP - empty)})

    assert at_the_cap.status_code == 302
    assert len(_entry(config_path)["note"]) == _CAP - empty


# ── seasons: growth is what is capped ────────────────────────────────────

_BY_YEAR = list(range(1907, 2027))    # 120: a show numbered by calendar year


def test_a_stored_list_past_a_hundred_saves_unchanged_and_writes_nothing(web_client, monkeypatch):
    """GET prefills the edit form with the stored list, so an unchanged Save posts
    120 numbers back. It was a no-op success before there was a cap and stays one."""
    client, config_path = _setup(web_client, _BY_YEAR)
    before = config_path.read_bytes()
    dumps = []
    monkeypatch.setattr(configwriter, "_dump", lambda *args: dumps.append(args))

    saved = client.post("/series/2/edit", data={**_FORM, "seasons": _seasons_field(_BY_YEAR)})

    assert saved.status_code == 302
    assert dumps == []
    assert config_path.read_bytes() == before


def test_a_stored_list_past_a_hundred_may_change_but_not_grow(web_client):
    client, config_path = _setup(web_client, _BY_YEAR)
    before = config_path.read_bytes()

    for count in (121, 200):
        refused = client.post("/series/2/edit", data={
            **_FORM, "seasons": _seasons_field(range(1907, 1907 + count))})
        assert refused.status_code == 400, count
        assert _room(refused) == str(len(_BY_YEAR)), "the room is what the stored list has"
        assert config_path.read_bytes() == before, count

    one_changed = [*_BY_YEAR[:-1], 3000]
    same_length = client.post("/series/2/edit", data={**_FORM, "seasons": _seasons_field(one_changed)})

    assert same_length.status_code == 302
    assert _entry(config_path)["seasons"] == one_changed

    shorter = client.post("/series/2/edit", data={**_FORM, "seasons": _seasons_field(_BY_YEAR[:50])})

    assert shorter.status_code == 302
    assert _entry(config_path)["seasons"] == _BY_YEAR[:50]

    # a shorter list is a shorter stored list: the room is what it has now
    regrown = client.post("/series/2/edit", data={**_FORM, "seasons": _seasons_field(range(1, 102))})

    assert regrown.status_code == 400
    assert _room(regrown) == "100"


def test_a_series_that_is_being_added_has_no_stored_list_to_be_as_long_as(web_client):
    client, config_path = _setup(web_client)
    _FakeSonarr.series = [{"tvdbId": 999, "title": "New", "monitored": True}]
    before = config_path.read_bytes()

    refused = client.post("/series/999", data={**_FORM, "seasons": _seasons_field(range(1, 102))})

    assert refused.status_code == 400
    assert _room(refused) == "100"
    assert config_path.read_bytes() == before

    added = client.post("/series/999", data={**_FORM, "seasons": _seasons_field(range(1, 101))})

    assert added.status_code == 302
    assert _entry(config_path, 999)["seasons"] == list(range(1, 101))


def test_the_form_prefills_a_stored_list_past_a_hundred_whole(web_client):
    """What makes the unchanged save above the usual case and not a corner: the field
    holds the WHOLE stored list, so pressing Save posts every season back. Read off the
    seasons input itself, since "2026" is also in the field's own hint (`2025,2026`)."""
    client, config_path = _setup(web_client, _BY_YEAR)

    page = client.get("/series/2/edit").get_data(as_text=True)

    prefilled = urllib.parse.unquote(page.split('name="seasons" value="', 1)[1].split('"', 1)[0])
    assert prefilled == _seasons_field(_BY_YEAR)
