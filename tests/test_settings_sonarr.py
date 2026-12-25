"""The Sonarr browser address on /settings — the one thing on that page that
isn't a provider.

`sonarr.web_url` is the only Sonarr address any page renders, and this form is
where it gets set. Two halves read it: Config.load, for every page, and this
form, before it writes. They share one validator (config.web_url) and one table
of what it answers (ADDRESSES below), because a form that accepted what the
loader then refused would leave an operator with a saved address and no links
and nothing on any page to explain it.

The rest is the safety-critical part: this page has no auth in front of it, the
value becomes an href, and `sonarr.url` — the containers' address, which may
carry a proxy login — must never reach it by any route.
"""

from __future__ import annotations

import html
import re

import pytest
import ruamel.yaml

from reefarr import config as config_mod
from reefarr import web as web_module

from test_config import _load as load_config
from test_manage_shows import _sonarr_row, _tracked_by_sonarr
from test_web import _FakeSonarr, web_client  # noqa: F401

_CONTAINER_URL = "http://sonarr.invalid"
_ADDRESS = "http://10.0.0.5:8989"

# A config.yml with a comment in the block being edited, because every save here
# has to come back with that comment still in it.
_CONFIG = """\
sonarr:
  url: {url}
  # api_key comes from the SONARR_API_KEY environment variable
{key}
manage:
  state_file: {state}

series:
  - tvdb_id: 1
    sources:
      - type: iview
        show: already-configured
"""


@pytest.fixture
def settings_client(web_client, tmp_path, monkeypatch):
    """test_web's app, with the real Config.load reading the real config.yml on
    every request.

    That fixture hands every request one frozen namespace, which is right for
    every other field on this page and wrong for the one this file is about: the
    claim under test is that a save shows up on the next page load with nothing
    restarted. So the file on disk is what gets read, through Config.load — which
    is also what validates the key (config.web_url), the same reason
    test_manage_shows._set_web_url gives for never assigning the field by hand.

    The suite stubs PyYAML (conftest.py), so a parser has to be handed over.
    ruamel's is the one installed and the one configwriter writes with, so what
    is read back is what was written, by the same YAML the container's PyYAML
    reads. That is not the drift ADDRESSES exists to stop: that is about two
    *validators* disagreeing, and there is one of those.
    """
    client, config_path, _ = web_client
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(web_module, "Config", config_mod.Config)
    monkeypatch.setattr(config_mod.yaml, "safe_load", ruamel.yaml.YAML(typ="safe").load)
    _write_config(config_path, tmp_path)
    return client, config_path


def _write_config(config_path, tmp_path, url=_CONTAINER_URL, web_url=None):
    """config.yml as the operator has it, with web_url set to a raw value or
    absent. The scan's state file is named rather than defaulted, so
    _tracked_by_sonarr's rows are the ones /manage reads."""
    key = "" if web_url is None else f"  web_url: {web_url}\n"
    config_path.write_text(
        _CONFIG.format(url=url, key=key, state=(tmp_path / "manage.json").as_posix()),
        encoding="utf-8")


def _stored(config_path) -> str | None:
    """web_url as it now stands in config.yml, or None when the key is gone."""
    sonarr = ruamel.yaml.YAML(typ="safe").load(config_path.read_text(encoding="utf-8"))["sonarr"]
    return sonarr.get("web_url")


def _body(resp) -> str:
    return html.unescape(" ".join(resp.get_data(as_text=True).split()))


def _field(body: str) -> str:
    """What the Sonarr address field is filled in with, having first checked that
    it rendered at all — so "the value isn't there" can't pass on a page that
    never drew the form."""
    tag = re.search(r'<input[^>]*name="sonarr_web_url"[^>]*>', body)
    assert tag, "the Sonarr address field didn't render at all"
    value = re.search(r'value="([^"]*)"', tag.group(0))
    return value.group(1) if value else ""


def _banners(body: str, kind: str) -> str:
    """Every banner of one kind, as its own text — so an assertion about what a
    message says can't be answered by the field the value was typed into. All of
    them together because this page carries two notes: the standing one about
    having no auth, and a refusal when there is one."""
    return " ".join(re.findall(rf'<p class="{kind}">(.*?)</p>', body, re.S))


def _notes(body: str) -> list[str]:
    """Each note on the page, standing ones included."""
    return re.findall(r'<p class="note">(.*?)</p>', body, re.S)


# ── the one table both halves answer to ─────────────────────────────────────
#
# (typed, stored, reason): `stored` is what lands in config.yml — "" for unset,
# which is also what a valid save of "" means — and `reason` is the fragment the
# refusal has to carry, "" when there isn't one. Every row is exercised three
# ways: against config.web_url, through Config.load, and through a POST to the
# form. Add a case here and all three ask about it.

ADDRESSES = [
    # unset: the shipped default, and not a problem to report. Whitespace-only
    # is one of these rather than a refusal on purpose: it is what .strip() means
    # everywhere else in this validator, and the answer the operator gets says
    # what happened ("The Sonarr address is cleared") rather than pretending a
    # save. See the commit.
    (None, "", ""),
    ("", "", ""),
    ("   ", "", ""),
    ("\t\n", "", ""),
    ("\x0b", "", ""),                                   # str.strip takes it

    # accepted, and normalised to the string that reaches the href
    (_ADDRESS, _ADDRESS, ""),
    ("https://sonarr.example/sonarr", "https://sonarr.example/sonarr", ""),
    ("http://10.0.0.5:8989/", _ADDRESS, ""),
    ("https://sonarr.example/sonarr/", "https://sonarr.example/sonarr", ""),
    ("http://10.0.0.5:8989///", _ADDRESS, ""),
    ("  http://10.0.0.5:8989  ", _ADDRESS, ""),
    ("HTTP://10.0.0.5:8989", _ADDRESS, ""),
    # whitespace at the ends is a paste artefact, whichever character it is:
    # trimming it changes no host and no port, and the rows above already accept
    # a trailing space. Inside the address is a different thing — the refusal
    # rows below.
    ("http://10.0.0.5:8989\n", _ADDRESS, ""),
    ("http://10.0.0.5:8989\t", _ADDRESS, ""),
    ("\r\nhttp://10.0.0.5:8989", _ADDRESS, ""),
    ("http://[::1]:8989", "http://[::1]:8989", ""),     # why [ and ] are allowed
    ("http://xn--80ak6aa92e.com", "http://xn--80ak6aa92e.com", ""),
    ("http://a%20b.example", "http://a%20b.example", ""),
    # an empty query or fragment is falsy, so that check never fires and
    # urlunsplit drops the delimiter. Accepted, not refused.
    ("https://sonarr.example/sonarr?", "https://sonarr.example/sonarr", ""),
    ("https://sonarr.example/sonarr#", "https://sonarr.example/sonarr", ""),

    # the scheme: the one that matters on a page with no auth
    ("javascript:alert(1)", "", "http:// or https://"),
    ("JaVaScRiPt:alert(1)", "", "http:// or https://"),
    ("data:text/html,x", "", "http:// or https://"),
    ("vbscript:msgbox(1)", "", "http:// or https://"),
    ("file:///etc/passwd", "", "http:// or https://"),
    ("ftp://sonarr.lan", "", "http:// or https://"),
    # a look-alike scheme, which is not the scheme it reads as
    ("ｊａｖａｓｃｒｉｐｔ:alert(1)",
     "", "http:// or https://"),
    ("ｈｔｔｐ://10.0.0.5", "", "http:// or https://"),
    # protocol-relative: the browser would fill in the page's own scheme and go
    # to somebody else's host
    ("//evil.example", "", "http:// or https://"),
    ("//evil.example/series/x", "", "http:// or https://"),
    # no scheme at all. Refused rather than guessed at — see the commit.
    ("192.0.2.10:8989", "", "http:// or https://"),
    ("sonarr.lan:8989", "", "http:// or https://"),
    ("/sonarr", "", "http:// or https://"),
    ("sonarr", "", "http:// or https://"),

    # a login. The @ lands in the path rather than the netloc on the second one,
    # so checking the netloc alone misses it and the whole credential survives.
    ("http://tvg:pw@sonarr.lan:8989", "", "has a login in it"),
    ("http://tvg:pa/ss@sonarr.lan:8989", "", "has a login in it"),

    # a host that isn't there. `http://:8989` has a netloc, which is truthy.
    ("http://", "", "has no host in it"),
    ("http:///series", "", "has no host in it"),
    ("http://:8989", "", "has no host in it"),

    # a port that never parses, so every use of the address would raise
    ("http://x:99999", "", "has a port that isn't one"),
    ("http://x:abc", "", "has a port that isn't one"),

    # <base>/series/<slug> after either of these goes nowhere
    ("http://sonarr.lan?tab=series", "", "query or fragment"),
    ("http://sonarr.lan#series", "", "query or fragment"),

    # not an address at all
    ("http://[::1:8989", "", "isn't an address"),       # urlsplit's own ValueError
    (8989, "", "isn't an address"),
    (True, "", "isn't an address"),
    (["http://x"], "", "isn't an address"),

    # characters that can't be in one: controls and invisibles, which the parser
    # and the eye read differently...
    ("http://10.0.0.5:8989\x00javascript:x", "", "can't be part of an address"),
    ("http://a\x01b", "", "can't be part of an address"),
    ("http://a\x7fb", "", "can't be part of an address"),
    ("http://a\x0bb", "", "can't be part of an address"),
    ("http://a\x0cb", "", "can't be part of an address"),
    # ...the three the parser would have closed up rather than refused, which is
    # why they are checked before it and not by the allow-list: `:89<tab>89`
    # parses as port 8989, an address nobody submitted
    ("http://10.0.0.5:89\t89", "", "can't be part of an address"),
    ("http://10.0.0.5:89\r89", "", "can't be part of an address"),
    ("http://10.0.0.5:89\n89", "", "can't be part of an address"),
    ("http://10.0.0.5:8989/\ta", "", "can't be part of an address"),
    ("http://10.0.0.5:8989/\u2028x", "", "can't be part of an address"),
    ("http://\u200bsonarr.lan", "", "can't be part of an address"),
    # ...the ones that would leave the attribute the address sits in...
    ('http://10.0.0.5:8989" onmouseover="alert(1)', "", "can't be part of an address"),
    ("http://10.0.0.5:8989'/x", "", "can't be part of an address"),
    ("http://10.0.0.5:8989/<script>", "", "can't be part of an address"),
    ("http://10.0.0.5:8989/`x`", "", "can't be part of an address"),
    # ...a space, wherever it falls...
    ("http://10 .0.0.5:8989", "", "can't be part of an address"),
    ("http://10.0.0.5:8989/a b", "", "can't be part of an address"),
    # ...a backslash, which a browser reads as a slash...
    ("http://10.0.0.5:8989\\..\\x", "", "can't be part of an address"),
    ("http://x/\\/evil.example", "", "can't be part of an address"),
    ("http:/\\evil.example", "", "can't be part of an address"),
    # ...and a host that looks like a host it isn't (Cyrillic с)
    ("http://сonarr.lan:8989", "", "can't be part of an address"),

    # longer than anybody typed
    ("http://" + "a" * 400, "", "longer than 300 characters"),
]

_IDS = [repr(row[0])[:44] for row in ADDRESSES]


@pytest.mark.parametrize("typed, stored, reason", ADDRESSES, ids=_IDS)
def test_the_loader_answers_every_address_the_way_the_validator_does(tmp_path, monkeypatch,
                                                                    typed, stored, reason):
    """Config.load's answer *is* config.web_url's answer, and both are the
    table's. The non-string rows can only be asked here: request.form hands over
    a str or nothing at all, so they arrive from a hand-edited config.yml — which
    is exactly why the isinstance check exists and must not be tidied away.
    """
    address, refused = config_mod.web_url(typed)

    assert address == stored
    assert reason in refused if reason else refused == ""
    if refused:
        assert refused.startswith("sonarr.web_url "), "the refusal has to name the key"
    # ...and an address it accepts is one it accepts again. A stored value the
    # next load refused would be the worst thing this change could do.
    if address:
        assert config_mod.web_url(address) == (address, "")

    cfg = load_config({"sonarr": {"url": _CONTAINER_URL, "web_url": typed}},
                      tmp_path, monkeypatch)

    assert (cfg.sonarr_web_url, cfg.sonarr_web_url_refused) == (address, refused)


@pytest.mark.parametrize("typed, stored, reason", [row for row in ADDRESSES
                                                  if isinstance(row[0], str)],
                         ids=[i for i, row in zip(_IDS, ADDRESSES) if isinstance(row[0], str)])
def test_the_form_saves_or_refuses_exactly_what_the_loader_would(settings_client, tmp_path,
                                                                 typed, stored, reason):
    """The other half of the same table. A refusal writes nothing and says why;
    an accepted address is stored as the loader would normalise it, so the string
    that passed the checks is the string that reaches the href.

    Over a config.yml that already has an address, so that every arm is
    observable: an empty row has a key to remove, and a refused one leaves the
    old address exactly where it was.
    """
    client, config_path = settings_client
    _write_config(config_path, tmp_path, web_url="http://previous.example:8989")
    before = config_path.read_text(encoding="utf-8")

    resp = client.post("/settings/sonarr", data={"sonarr_web_url": typed})

    if reason:
        assert resp.status_code == 400
        assert reason in _banners(_body(resp), "error")
        assert config_path.read_text(encoding="utf-8") == before, "wrote a refused address"
    else:
        assert resp.status_code == 302
        assert _stored(config_path) == (stored or None)


# ── what the field shows ────────────────────────────────────────────────────


def test_the_field_renders_the_address_that_is_set(settings_client, tmp_path):
    """Unlike the password beside it: this is not a secret, and retyping an
    address to change nothing else about it is how a typo gets in."""
    client, config_path = settings_client
    _write_config(config_path, tmp_path, web_url=_ADDRESS)

    body = _body(client.get("/settings"))

    assert _field(body) == _ADDRESS


def test_the_field_is_empty_when_no_address_is_set(settings_client):
    client, _ = settings_client

    body = _body(client.get("/settings"))

    assert _field(body) == ""
    tag = re.search(r'<input[^>]*name="sonarr_web_url"[^>]*>', body).group(0)
    assert re.search(r'placeholder="[^"]+"', tag), "the placeholder says what empty means"


def test_a_stored_address_the_loader_refuses_is_said_and_not_rendered_back(settings_client,
                                                                          tmp_path):
    """The page that reports the refusal is not the page that leaks what was
    refused: a hand-edited value may have been refused *for* the login in it."""
    client, config_path = settings_client
    _write_config(config_path, tmp_path, web_url="http://tvg:PROXYPASSWORD@sonarr.lan:8989")

    body = _body(client.get("/settings"))

    assert "sonarr.web_url has a login in it" in _banners(body, "note")
    assert _field(body) == ""
    for secret in ("PROXYPASSWORD", "tvg:", "sonarr.lan"):
        assert secret not in body


# ── refusals: what they say, and what they hand back ────────────────────────


def test_a_refusal_hands_back_what_was_typed(settings_client, tmp_path):
    """So a typo is corrected rather than retyped. The bare host is the likely
    one — it is what somebody reads off their own browser's address bar."""
    client, config_path = settings_client
    before = config_path.read_text(encoding="utf-8")

    resp = client.post("/settings/sonarr", data={"sonarr_web_url": "192.0.2.10:8989"})
    body = _body(resp)

    assert resp.status_code == 400
    assert _field(body) == "192.0.2.10:8989"
    error = _banners(body, "error")
    assert "sonarr.web_url isn't an http:// or https:// address" in error, "the loader's reason"
    assert config_path.read_text(encoding="utf-8") == before
    # ...and no note about an empty field, on a refusal that didn't leave one:
    # that note belongs to the login case alone, and unconditional it would tell
    # somebody looking at their own typo that it wasn't filled in
    assert _notes(body) == _notes(_body(client.get("/settings")))


def test_a_tab_or_line_break_inside_an_address_is_refused_not_closed_up(settings_client,
                                                                       tmp_path):
    """urlsplit strips ASCII tab, CR and LF anywhere in the string before it
    parses, so this would have been stored as port 8989 — an address nobody
    submitted, under the banner that says the address is saved and with nothing
    on the page saying a character had been dropped.

    Refusing costs the operator nothing, which is why it is the answer. A
    browser strips CR and LF out of a single-line input's value and joins the
    fragments itself, so the url pasted out of a wrapped terminal line — the
    case this was accepted for — still arrives here whole; a tab moves focus
    rather than being typed. Delivering one takes a crafted post, and quietly
    rewriting the port of one of those is no service to anybody.
    """
    client, config_path = settings_client
    _write_config(config_path, tmp_path, web_url=_ADDRESS)

    resp = client.post("/settings/sonarr", data={"sonarr_web_url": "http://10.0.0.5:89\t89"})

    assert resp.status_code == 400
    assert "can't be part of an address" in _banners(_body(resp), "error")
    assert _stored(config_path) == _ADDRESS, "closed the address up and saved it"


def test_a_refusal_for_a_login_hands_back_nothing(settings_client):
    """The one exception, and the reason is what the refusal says: there is
    nothing to fix by hand in a value whose problem is the credential in it, and
    this page has no auth to keep one out of view-source."""
    client, config_path = settings_client

    resp = client.post("/settings/sonarr",
                       data={"sonarr_web_url": "http://tvg:PROXYPASSWORD@sonarr.lan:8989"})
    body = _body(resp)

    assert resp.status_code == 400
    assert _field(body) == ""
    assert "has a login in it" in _banners(body, "error")
    assert "PROXYPASSWORD" not in body
    assert _stored(config_path) is None


def test_a_refusal_that_hands_back_nothing_says_why_the_field_is_empty(settings_client,
                                                                      tmp_path):
    """The one refusal that can't hand back what was typed is the one refusal
    that has to account for the empty field it leaves.

    An operator who pastes their proxy URL by mistake gets the error, a blank
    field and the "no Sonarr links" placeholder, and reads those three together
    as the working address having just been wiped. It hasn't been — a refusal
    writes nothing — and the page is the only thing that can say so.
    """
    client, config_path = settings_client
    _write_config(config_path, tmp_path, web_url=_ADDRESS)

    resp = client.post("/settings/sonarr",
                       data={"sonarr_web_url": "http://tvg:PROXYPASSWORD@sonarr.lan:8989"})
    body = _body(resp)

    assert _field(body) == ""
    assert len(_notes(body)) == len(_notes(_body(client.get("/settings")))) + 1, \
        "a note of its own, for the field it left empty"
    assert _stored(config_path) == _ADDRESS
    # ...and the note is no more a place for the credential than the field is
    assert "PROXYPASSWORD" not in body


def test_a_refused_value_handed_back_cannot_leave_the_attribute_it_lands_in(settings_client):
    """Handing back what was typed puts arbitrary input into a value= on a page
    with no auth, and a refusal is exactly when that happens. The validator means
    none of these can ever be *stored*, and Jinja's autoescape is what keeps this
    one inside its attribute — asserted rather than assumed, because the whole
    template tree has one |safe in it and a second would be the hole."""
    client, _ = settings_client

    raw = client.post("/settings/sonarr",
                      data={"sonarr_web_url": 'http://x" onmouseover="alert(1)'}
                      ).get_data(as_text=True)

    assert 'value="http://x&#34; onmouseover=&#34;alert(1)"' in raw
    assert "onmouseover=\"alert" not in raw


@pytest.mark.parametrize("typed", [
    "http://tvg:PROXYPASSWORD@sonarr.lan:8989",
    "javascript:PROXYPASSWORD",
    "http://sonarr.lan?key=PROXYPASSWORD",
    'http://sonarr.lan:8989" PROXYPASSWORD="x',
    "http://PROXYPASSWORD" + "a" * 400,
    "http://PROXYPASSWORD:99999",
])
def test_no_refusal_quotes_the_address_it_refused(settings_client, caplog, typed):
    """The discipline config.web_url keeps, asserted on the new surface: a
    message that quoted the address would quote the login it was refused for.
    The field can still hand back what was typed — that is _typed_back's call,
    and the message is not where it happens."""
    client, _ = settings_client

    with caplog.at_level("INFO"):
        resp = client.post("/settings/sonarr", data={"sonarr_web_url": typed})

    assert resp.status_code == 400
    assert "PROXYPASSWORD" not in _banners(_body(resp), "error")
    assert "PROXYPASSWORD" not in caplog.text


@pytest.mark.parametrize("exc", [
    config_mod.NotYaml("config.yml isn't valid YAML: a key that appears twice, line 4"),
    ValueError("config.yml: sonarr: has to be a block of settings"),
], ids=["not-yaml", "not-a-block"])
def test_a_write_that_fails_hands_back_the_validated_address(settings_client, monkeypatch, exc):
    """Both arms exist for a hand edit that lands between the load and the write,
    so they are reached by making the write raise.

    What goes back into the field is the address config.web_url returned, never the
    raw string: nothing typed was wrong — the file was — and the leading NUL below
    is a reminder that "accepted" and "identical to what was typed" are not the
    same thing. urlsplit strips it, so it never reached what was validated, and it
    has no business reaching a value= on a page with no auth either.
    """
    client, config_path = settings_client
    before = config_path.read_text(encoding="utf-8")
    monkeypatch.setattr(web_module, "update_sonarr_web_url",
                        lambda *args, **kwargs: (_ for _ in ()).throw(exc))

    resp = client.post("/settings/sonarr",
                       data={"sonarr_web_url": "\x00  HTTP://10.0.0.5:8989/ "})
    body = _body(resp)

    assert resp.status_code == 400
    assert "config.yml" in _banners(body, "error")
    assert _field(body) == _ADDRESS, "handed back the raw string rather than the address"
    assert "\x00" not in resp.get_data(as_text=True)
    assert config_path.read_text(encoding="utf-8") == before


def test_a_write_that_fails_on_an_address_with_a_login_hands_back_nothing(settings_client,
                                                                         monkeypatch):
    """The arms above can't leak a credential, and this is the assertion that says
    so rather than leaving it to web_url having refused the @ first. A relaxation
    of that rule — stripping userinfo and taking the rest is a plausible
    convenience request — must not turn a proxy password into a value= here.
    """
    client, _ = settings_client
    monkeypatch.setattr(web_module, "update_sonarr_web_url",
                        lambda *args, **kwargs: (_ for _ in ()).throw(
                            config_mod.NotYaml("config.yml isn't valid YAML: line 4")))
    monkeypatch.setattr(web_module, "web_url",
                        lambda typed: ("http://sonarr.lan:8989", ""))

    resp = client.post("/settings/sonarr",
                       data={"sonarr_web_url": "http://tvg:PROXYPASSWORD@sonarr.lan:8989"})

    assert resp.status_code == 400
    assert "PROXYPASSWORD" not in resp.get_data(as_text=True)


def test_a_config_the_app_refuses_is_said_rather_than_written_over(settings_client):
    """config.yml is loaded before anything is written, the way a provider save
    loads it. A file Config.load won't take is one this form couldn't draw itself
    from either, so the answer is the page that says what is wrong with the file
    — not a write on top of it. A series with no sources is the case that only
    this load catches: the writer's own guard is about the sonarr: block, and
    ruamel would have taken this file quite happily.
    """
    client, config_path = settings_client
    text = "sonarr:\n  url: http://sonarr.invalid\n\nseries:\n  - tvdb_id: 1\n"
    config_path.write_text(text, encoding="utf-8")

    resp = client.post("/settings/sonarr", data={"sonarr_web_url": _ADDRESS})

    assert resp.status_code == 500
    assert _banners(_body(resp), "error").strip(), "the page says what is wrong with the file"
    assert config_path.read_text(encoding="utf-8") == text


def test_an_unknown_value_on_the_way_back_says_nothing_at_all(settings_client):
    """?sonarr= is matched against the two words the save redirects with, so it
    needs no allow-list of its own — anything else renders no banner."""
    client, _ = settings_client

    body = _body(client.get("/settings?sonarr=<script>alert(1)</script>"))

    assert _banners(body, "banner") == ""
    assert "alert(1)" not in body


def test_a_post_with_no_field_at_all_clears_nothing(settings_client, tmp_path):
    """The field submitted empty means clear it; a request that never mentions
    the field is not somebody asking for that. Same distinction the blank
    password draws."""
    client, config_path = settings_client
    _write_config(config_path, tmp_path, web_url=_ADDRESS)
    before = config_path.read_text(encoding="utf-8")

    resp = client.post("/settings/sonarr", data={})

    assert resp.status_code == 400
    assert config_path.read_text(encoding="utf-8") == before


# ── the address the containers use is not on this page ──────────────────────


@pytest.mark.parametrize("post", [False, True], ids=["get", "a-refused-post"])
def test_the_address_the_containers_use_never_reaches_this_page(settings_client, tmp_path,
                                                                post):
    """sonarr.url is a docker DNS name the browser can't resolve and it may carry
    a proxy login, so there is no field for it and it is never passed to the
    template. The new field must not become the way it gets discovered either."""
    client, config_path = settings_client
    _write_config(config_path, tmp_path, url="http://tvg:PROXYPASSWORD@sonarr.lan:8989")

    if post:
        body = _body(client.post("/settings/sonarr", data={"sonarr_web_url": "nope"}))
    else:
        body = _body(client.get("/settings"))

    _field(body)  # asserting absences against a page that rendered
    for secret in ("PROXYPASSWORD", "tvg:", "sonarr.lan", 'name="sonarr_url"'):
        assert secret not in body


# ── the two forms on this page stay out of each other's fields ──────────────


def test_every_form_on_the_page_names_the_route_it_posts_to(settings_client):
    """A form with no action of its own posts to the document it came from, and
    this template is no longer only ever rendered at /settings: a refused address
    re-renders it in place at /settings/sonarr. The provider forms had no action,
    so after one refused address every login and budget on the page posted into
    save_sonarr_address — where `sonarr_web_url` is absent and the answer is
    abort(400): Werkzeug's own unstyled page, no rail, no way back, and the
    credential just typed not saved.

    Asserted on the refusal rather than on /settings, because that is the render
    where the document URL and the route the forms want differ.
    """
    client, _ = settings_client

    resp = client.post("/settings/sonarr", data={"sonarr_web_url": "192.0.2.10:8989"})
    tags = re.findall(r"<form[^>]*>", resp.get_data(as_text=True))
    actions = [re.search(r'action="([^"]*)"', tag) for tag in tags]

    assert resp.status_code == 400
    assert len(tags) > 1, "one form on the page, so this asserts nothing about the other"
    assert all(actions), f"a form posting to whichever route rendered the page: {tags}"
    assert {found.group(1) for found in actions} == {
        "/settings", "/settings/sonarr", "/settings/scanning", "/settings/checks",
        "/settings/queue", "/settings/fallback", "/settings/split", "/settings/verify",
        "/settings/plex/sign-in", "/settings/bazarr",
        "/settings/vision"}


def test_a_provider_save_posted_to_the_sonarr_route_is_not_a_bare_400(settings_client):
    """The belt to the braces above: if a form ever loses its action again, or a
    bookmarked refusal page is submitted, the operator gets this page back rather
    than Werkzeug's. Nothing is saved either way — a request that never mentions
    the address field is not somebody asking for it to be cleared."""
    client, config_path = settings_client
    before = config_path.read_text(encoding="utf-8")

    resp = client.post("/settings/sonarr", data={"provider": "youtube", "max_per_run": "3"})
    body = _body(resp)

    assert resp.status_code == 400
    _field(body)  # this page, with its form, and not Werkzeug's own
    assert config_path.read_text(encoding="utf-8") == before


def test_a_provider_save_leaves_the_sonarr_address_alone(settings_client, tmp_path):
    """Both forms post from /settings. One handler reading the address field off
    a provider save would clear it every time somebody edited a budget, which is
    the whole reason this write has a route of its own."""
    client, config_path = settings_client
    _write_config(config_path, tmp_path, web_url=_ADDRESS)

    resp = client.post("/settings", data={"provider": "youtube", "max_per_run": "3"})

    assert resp.status_code == 302
    assert _stored(config_path) == _ADDRESS


def test_a_sonarr_save_leaves_the_providers_block_alone(settings_client):
    client, config_path = settings_client
    client.post("/settings", data={"provider": "youtube", "max_per_run": "3"})

    resp = client.post("/settings/sonarr", data={"sonarr_web_url": _ADDRESS})

    assert resp.status_code == 302
    doc = ruamel.yaml.YAML(typ="safe").load(config_path.read_text(encoding="utf-8"))
    assert doc["providers"] == {"youtube": {"max_per_run": 3}}
    assert doc["sonarr"]["web_url"] == _ADDRESS


# ── from this form to the pages that link ───────────────────────────────────


def test_a_saved_address_shows_up_on_the_next_page_load(settings_client):
    """Nothing is restarted: config.yml is re-read on every request, because this
    process is the one editing it."""
    client, config_path = settings_client

    resp = client.post("/settings/sonarr", data={"sonarr_web_url": "http://10.0.0.5:8989/"})
    body = _body(client.get(resp.headers["Location"]))

    assert resp.status_code == 302
    assert len(re.findall(r'<p class="banner">', body)) == 1
    # the normalised string, not the one that was typed
    assert _field(body) == _ADDRESS
    assert _stored(config_path) == _ADDRESS


def test_clearing_from_the_form_empties_the_field_and_says_so(settings_client, tmp_path):
    client, config_path = settings_client
    _write_config(config_path, tmp_path, web_url=_ADDRESS)

    saved = _banners(_body(client.get(client.post(
        "/settings/sonarr", data={"sonarr_web_url": _ADDRESS}).headers["Location"])), "banner")

    resp = client.post("/settings/sonarr", data={"sonarr_web_url": ""})
    body = _body(client.get(resp.headers["Location"]))

    assert len(re.findall(r'<p class="banner">', body)) == 1
    assert _banners(body, "banner") != saved, "cleared, which is not saved"
    assert _field(body) == ""
    assert _stored(config_path) is None


def test_a_saved_address_makes_the_manage_shows_link_appear(settings_client, tmp_path):
    """The whole path, from this form to the page that does the linking."""
    client, _ = settings_client
    _tracked_by_sonarr(tmp_path, [_sonarr_row(10, "Zulu")], [(1, 1)])

    client.post("/settings/sonarr", data={"sonarr_web_url": _ADDRESS})
    body = client.get("/manage").get_data(as_text=True)

    assert f'href="{_ADDRESS}/series/series-10"' in body


def test_an_address_that_was_never_set_leaves_manage_shows_with_plain_titles(settings_client,
                                                                            tmp_path):
    client, _ = settings_client
    _tracked_by_sonarr(tmp_path, [_sonarr_row(10, "Zulu")], [(1, 1)])

    body = client.get("/manage").get_data(as_text=True)

    assert "Zulu" in body
    assert "/series/series-10" not in body


# ── tabs ─────────────────────────────────────────────────────────────────────


def _open_tab(page):
    """The tab the page draws as current."""
    (current,) = re.findall(r'href="#panel-([a-z]+)" id="tab-[a-z]+" aria-current', page)
    return current


@pytest.mark.parametrize("address, tab", [
    ("/settings", "general"), ("/settings?block=scanning", "general"),
    ("/settings?block=queue", "downloads"), ("/settings?block=fallback", "fallback"),
    ("/settings?block=split", "split"), ("/settings?block=verify", "verify"),
    ("/settings?saved=youtube", "providers"), ("/settings?block=<script>", "general"),
])
def test_settings_opens_on_the_tab_the_save_was_about(settings_client, address, tab):  # noqa: F811
    client, _ = settings_client
    page = client.get(address).get_data(as_text=True)
    assert _open_tab(page) == tab


def test_a_refused_save_comes_back_on_its_own_tab(settings_client):  # noqa: F811
    client, _ = settings_client
    refused = client.post("/settings/verify", data={"stt_url": "ftp://nowhere"})
    assert refused.status_code == 400
    assert _open_tab(refused.get_data(as_text=True)) == "verify"


def test_every_form_is_under_one_of_the_tabs(settings_client):  # noqa: F811
    client, _ = settings_client
    page = client.get("/settings").get_data(as_text=True)
    keys = re.findall(r'href="#panel-([a-z]+)" id="tab-', page)
    panels = re.split(r'<div class="tabpanel" id="panel-([a-z]+)">', page)
    assert panels[1::2] and sorted(panels[1::2]) == sorted(keys)
    assert "<form" not in panels[0].split("<nav class=\"tabs\"", 1)[1]
    assert all("<form" in body for body in panels[2::2])
