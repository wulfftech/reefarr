"""Run now on a series Sonarr has no record of queues nothing, and says so.

POST /run/<tvdb_id> leaves a note for the fetch loop (runrequest.py). A series
config.yml lists and Sonarr doesn't have is one the loop only skips, as not in
Sonarr, and tvdb_id 0, config.example.yml's placeholder, isn't even a key the
request file keeps (statefile.id_key). A note for either is a request nothing
will run, and a page that says "Queued" over it is wrong. So the route writes
nothing for them, and the page says Sonarr has no such series and what fixes
that.

What the page says comes from a query argument, and this page has no auth in
front of it, so the argument is hostile. It is read as a number and drawn only
while a row of the page says the same thing; the second half of the file is
what that promise looks like when somebody breaks it.
"""

from __future__ import annotations

import html
import re

import pytest

from reefarr import runrequest
from reefarr import web as web_module
from reefarr.config import SeriesSpec, SourceSpec

from test_web import _FakeSonarr, _rendered, sonarr_down, web_client  # noqa: F401

IN_SONARR = {"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}

# The note over a press of Run now on a series Sonarr lacks, by its shape: a
# caution (the alert mark, not a check: nothing was done), the numbers it draws,
# and how many config keys it names. For id 1 it names the id once, and both
# tvdb_id and config.yml as what to fix; for the placeholder 0 it names the id
# twice (it is a placeholder) and only config.yml, where the real id goes.
ABSENT_1 = ("note", "alert", ["1"], 2)
ABSENT_0 = ("note", "alert", ["0", "0"], 1)


def _banners(body: str) -> list[tuple[str, str, str]]:
    """The banners and notes over the page: each one's kind ("banner" for done,
    "note" for not), its mark, and the text a reader sees."""
    found = re.findall(r'<p class="(banner|note)"><svg class="i"><use href="#i-([\w-]+)"></use></svg>(.*?)</p>',
                       _rendered(body), re.S)
    return [(kind, mark, html.unescape(" ".join(re.sub(r"<[^>]+>", "", one).split())))
            for kind, mark, one in found]


def _notes(body: str) -> list[tuple]:
    """The banners and notes over the page, by shape: kind, mark, the numbers
    drawn (each as spelled on the page) and how many <code> spans it has."""
    found = re.findall(r'<p class="(?:banner|note)">(.*?)</p>', _rendered(body), re.S)
    return [(kind, mark, [t.rstrip(",.:;") for t in text.split() if re.search(r"\d", t)],
             inner.count("<code>"))
            for (kind, mark, text), inner in zip(_banners(body), found)]


def _with_placeholder(config_path) -> None:
    """config.yml with config.example.yml's tvdb_id: 0 entry beside series 1."""
    cfg = web_module.Config.load(config_path)
    placeholder = SeriesSpec(tvdb_id=0, sources=[
        SourceSpec(type="curiositystream", options={"series": "https://curiositystream.com/series/2"})])
    cfg.series = [placeholder, *cfg.series]


# ── what Run now writes ──────────────────────────────────────────────────


def test_a_series_sonarr_lacks_is_not_queued_and_the_page_says_why(web_client, tmp_path):
    client, _, _ = web_client
    _FakeSonarr.series = []

    resp = client.post("/run/1")

    assert resp.status_code == 302
    assert "queued" not in resp.headers["Location"]
    assert not (tmp_path / "requests.json").exists(), "a request the loop would only skip"
    body = client.get(resp.headers["Location"]).get_data(as_text=True)
    # a caution with its mark, like "already tracked": nothing was done, and a
    # check mark over it would say something was
    assert _notes(body) == [ABSENT_1]


def test_the_placeholder_id_is_not_queued_and_the_page_says_to_replace_it(web_client,
                                                                          tmp_path):
    """0 is never a series, so the way out is the real id, not Sonarr. A request
    already waiting for another series is left exactly as it was."""
    client, config_path, _ = web_client
    _with_placeholder(config_path)
    _FakeSonarr.series = [IN_SONARR]
    requests_file = tmp_path / "requests.json"
    runrequest.request(requests_file, 1, "Already Configured")
    before = requests_file.read_bytes()

    resp = client.post("/run/0")

    assert resp.status_code == 302
    assert requests_file.read_bytes() == before
    assert _notes(client.get(resp.headers["Location"]).get_data(as_text=True)) == [ABSENT_0]


def test_a_series_sonarr_has_is_still_queued(web_client, tmp_path):
    client, _, _ = web_client
    _FakeSonarr.series = [IN_SONARR]

    resp = client.post("/run/1")

    assert resp.status_code == 302
    assert [(r["tvdb_id"], r["title"]) for r in runrequest.pending(tmp_path / "requests.json")] \
        == [(1, "Already Configured")]
    banners = _banners(client.get(resp.headers["Location"]).get_data(as_text=True))
    assert [(kind, mark) for kind, mark, _ in banners] == [("banner", "check")]
    assert "Already Configured" in banners[0][2], "naming the series queued"


# ── the note is drawn only while it is true ──────────────────────────────


def test_the_note_goes_once_sonarr_has_the_series(web_client):
    """A reload of the same address after adding the series in Sonarr: the row
    has its Run now button back, and nothing above it says otherwise."""
    client, _, _ = web_client
    _FakeSonarr.series = [IN_SONARR]

    body = client.get("/?absent=1").get_data(as_text=True)

    assert _notes(body) == []
    assert 'action="/run/1"' in body


def test_the_placeholder_note_goes_once_its_entry_has_a_real_id(web_client):
    client, _, _ = web_client
    _FakeSonarr.series = []

    assert _notes(client.get("/?absent=0").get_data(as_text=True)) == []


def test_no_note_when_nothing_was_pressed(web_client):
    """An install that kept config.example.yml's entry has a row Sonarr lacks on
    every visit. The note answers a press of Run now, read from the address the
    press sends the page to, so a plain load says nothing, even here, where
    every row is one Sonarr lacks."""
    client, config_path, _ = web_client
    _with_placeholder(config_path)
    _FakeSonarr.series = []

    body = client.get("/").get_data(as_text=True)

    assert 'href="/series/0/edit"' in body, "the placeholder's row is on the page"
    assert _notes(body) == []


def test_no_note_for_a_series_config_yml_does_not_list(web_client):
    """Run now 404s for one, so an address naming it was made by hand."""
    client, _, _ = web_client
    _FakeSonarr.series = []

    assert _notes(client.get("/?absent=2").get_data(as_text=True)) == []


def test_no_note_while_sonarr_is_down(web_client, sonarr_down):  # noqa: F811
    """With no answer from Sonarr, no row can say whether it has the series."""
    client, _, _ = web_client

    resp = client.get("/?absent=1")
    notes = _banners(resp.get_data(as_text=True))

    assert resp.status_code == 200
    assert len(notes) == 1 and "ConnectionError" in notes[0][2], "Sonarr's failure, not the absent note"


# ── the address is hostile ───────────────────────────────────────────────


@pytest.mark.parametrize("value", ['"><b id="hostile">1</b>', "<script>hostile</script>",
                                   "1<i>hostile</i>"])
def test_markup_in_the_argument_never_reaches_the_page(web_client, value):
    client, _, _ = web_client
    _FakeSonarr.series = []

    body = client.get("/", query_string={"absent": value}).get_data(as_text=True)

    assert "hostile" not in body, "neither as markup nor escaped"
    assert _notes(body) == []


@pytest.mark.parametrize("value", ["one", "", "1.0", "1e0", "0x1", "1 1", "9" * 5000])
def test_an_argument_that_is_not_a_number_draws_nothing(web_client, value):
    """The last is digits, but more of them than int() will read. Every row is
    one Sonarr lacks, the placeholder's 0 among them, so a reading that put
    some number in place of none would find a row to agree with it."""
    client, config_path, _ = web_client
    _with_placeholder(config_path)
    _FakeSonarr.series = []

    resp = client.get("/", query_string={"absent": value})

    assert resp.status_code == 200
    assert _notes(resp.get_data(as_text=True)) == []


@pytest.mark.parametrize("spelling", ["01", "+1", " 1", "\u0661"])
def test_the_id_is_drawn_as_a_number_never_as_it_was_spelled(web_client, spelling):
    """int() reads every one of these as 1 (U+0661 is ARABIC-INDIC DIGIT ONE),
    and the number is what the page draws: the spelling in the address isn't."""
    client, _, _ = web_client
    _FakeSonarr.series = []

    body = client.get("/", query_string={"absent": spelling}).get_data(as_text=True)

    assert _notes(body) == [ABSENT_1], "the id as the number 1"
