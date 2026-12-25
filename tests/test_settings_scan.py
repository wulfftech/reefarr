"""The scan's settings, and the two extras, on /settings.

These were reachable only by hand-editing a root-owned config.yml through the
container, and Manage shows carried a paragraph at the foot of the page
explaining that — a page explaining a setting instead of offering it. The
operator's instruction was to remove the explanation and add the setting, so
what follows is mostly about writes: which ones happen, which ones deliberately
don't, and that the file keeps its own comments either way.

The real Config.load reads the real file on every request here (see
test_settings_sonarr.settings_client), because the claim under test is that a
tick shows up on the next page load with nothing restarted.
"""

from __future__ import annotations

import re

import pytest
import ruamel.yaml

from reefarr.manage import MAX_AUTO_SOURCES
from reefarr.playability import PER_SAVE
from test_settings_sonarr import settings_client  # noqa: F401
from test_web import _FakeSonarr, web_client  # noqa: F401


def _stored(config_path) -> dict:
    """config.yml as the fetch loop's own parser reads it back."""
    return ruamel.yaml.YAML(typ="safe").load(config_path.read_text(encoding="utf-8"))


def _boxes(body: str) -> dict:
    """{checkbox name: whether it is ticked} for every box on the page."""
    return {name: " checked" in tag or "checked>" in tag
            for tag, name in ((m.group(0), m.group(1)) for m in
                              re.finditer(r'<input type="checkbox" name="([^"]+)"[^>]*>', body))}


def _hint_after(body: str, name: str) -> str:
    """The hint that follows the checkbox called `name`."""
    rest = body.split(f'name="{name}"', 1)[1]
    return rest.split('<span class="hint">', 1)[1].split("</span>", 1)[0]


def _numbers(markup: str) -> list[str]:
    return re.findall(r"\d+(?:\.\d+)?", re.sub(r"<[^>]+>", " ", markup))


def _boxed(body: str, kind: str) -> list[str]:
    """What each <p class="banner|error"> on the page holds."""
    return re.findall(rf'<p class="{kind}">(.*?)</p>', body, re.S)


def _empty(body: str) -> str:
    """Manage shows' empty state, drawn while no scan is stored."""
    return body.split('<div class="empty">', 1)[1].split("</div>", 1)[0]


def _scanning(client, **fields):
    """Submit the scanning form. Unticked boxes are absent, the way a browser
    posts them, which is why the form carries all of its own."""
    data = {name: "1" for name, on in fields.items() if on is True}
    if "interval_days" in fields:
        data["interval_days"] = fields["interval_days"]
    return client.post("/settings/scanning", data=data)


# ── what the page shows ─────────────────────────────────────────────────────


def test_the_scan_settings_are_on_the_page_reading_the_file(settings_client):
    """Ticked because config.yml says so, not because a form was submitted.
    The fixture's file names only `state_file`, so every one of these is at its
    default — and `enabled` defaults to on."""
    client, _ = settings_client

    boxes = _boxes(client.get("/settings").get_data(as_text=True))

    assert boxes["enabled"] is True
    assert boxes["auto_source"] is False
    assert boxes["read_seasons"] is False
    assert boxes["validate_playability"] is False
    assert boxes["notify_enabled"] is False


def test_the_page_says_what_each_setting_costs_when_it_is_on(settings_client):
    """The numbers the old paragraph on Manage shows carried: the scan's own
    ceiling, and how many extra look-ups a save makes."""
    client, _ = settings_client

    body = client.get("/settings").get_data(as_text=True)

    assert _numbers(_hint_after(body, "auto_source")) == [str(MAX_AUTO_SOURCES)]
    assert _numbers(_hint_after(body, "validate_playability")) == [str(PER_SAVE)]


def test_the_webhook_hint_names_the_variable_and_the_page_never_the_address(settings_client):
    """Only the fetch loop is given NOTIFY_WEBHOOK_URL (docker-compose.yml), so
    asked here the answer is always "not set" — which would read as the webhook
    being broken. The page names the variable instead, and never the address:
    the form has the two ticks and nothing to type one into."""
    client, _ = settings_client

    body = client.get("/settings").get_data(as_text=True)

    assert "<code>NOTIFY_WEBHOOK_URL</code>" in _hint_after(body, "notify_enabled")
    form = body.split('action="/settings/checks"', 1)[1].split("</form>", 1)[0]
    assert re.findall(r'<input[^>]*name="([^"]+)"', form) == ["validate_playability", "notify_enabled"]


# ── what a save writes ──────────────────────────────────────────────────────


def test_ticking_the_two_scan_extras_writes_them_and_the_page_comes_back_ticked(settings_client):
    client, config_path = settings_client

    resp = _scanning(client, enabled=True, auto_source=True, read_seasons=True)

    assert resp.status_code == 302
    manage = _stored(config_path)["manage"]
    assert manage["auto_source"] is True and manage["read_seasons"] is True
    boxes = _boxes(client.get("/settings").get_data(as_text=True))
    assert boxes["auto_source"] is True and boxes["read_seasons"] is True


def test_turning_scanning_off_writes_the_false_and_manage_shows_says_so(settings_client):
    """`enabled` defaults to on, so off is only ever a line in the file — and
    Manage shows' empty state is the thing that reads it."""
    client, config_path = settings_client
    scanning = _empty(client.get("/manage").get_data(as_text=True))

    _scanning(client, enabled=False)

    assert _stored(config_path)["manage"]["enabled"] is False
    off = _empty(client.get("/manage").get_data(as_text=True))
    assert off != scanning
    # ...and it sends the reader back here rather than to a text editor
    assert 'href="/settings"' in off and 'href="/settings"' not in scanning


def test_the_scan_interval_is_written_and_shown_back(settings_client):
    client, config_path = settings_client

    _scanning(client, enabled=True, interval_days="14")

    assert _stored(config_path)["manage"]["interval_days"] == 14
    assert 'value="14"' in client.get("/settings").get_data(as_text=True)


def test_a_save_that_changes_nothing_leaves_the_file_alone(settings_client):
    """config.yml is live shared state the other container reads, and it is
    annotated by hand. Submitting a form nobody changed is not an edit."""
    client, config_path = settings_client
    before = config_path.read_text(encoding="utf-8")

    _scanning(client, enabled=True, interval_days="7")

    assert config_path.read_text(encoding="utf-8") == before


def test_the_comment_in_the_block_survives_a_save(settings_client):
    """The block being written into has a hand-written comment in it, and
    ruamel hangs the lines following a key off that key — which is how the
    first version of the Sonarr-address writer ate a paragraph."""
    client, config_path = settings_client

    _scanning(client, enabled=True, auto_source=True)

    text = config_path.read_text(encoding="utf-8")
    assert "# api_key comes from the SONARR_API_KEY environment variable" in text
    assert "state_file:" in text


@pytest.mark.parametrize("typed", ["lots", "-1", "0", ""])
def test_an_interval_that_is_not_days_is_refused_and_writes_nothing(settings_client, typed):
    """Zero would ask the scan's own clock every cycle, which is an hourly walk
    of a whole catalogue off a setting that reads like "always"."""
    client, config_path = settings_client
    before = config_path.read_text(encoding="utf-8")

    resp = client.post("/settings/scanning", data={"enabled": "1", "interval_days": typed})
    body = resp.get_data(as_text=True)

    if typed == "":
        # a blank field is the default, not an error: the number has a default
        # and a form that refused an empty box would refuse its own placeholder
        assert resp.status_code == 302
    else:
        assert resp.status_code == 400
        assert len(_boxed(body, "error")) == 1
    assert config_path.read_text(encoding="utf-8") == before


def test_the_two_extras_are_written_where_they_live(settings_client):
    """One is a root-level flag and the other is the one settable key under
    `notify:` — the address comes from the environment and never from the yaml.
    Two writes behind one button, because they are one thing to the person
    ticking them."""
    client, config_path = settings_client

    resp = client.post("/settings/checks",
                       data={"validate_playability": "1", "notify_enabled": "1"})

    assert resp.status_code == 302
    stored = _stored(config_path)
    assert stored["validate_playability"] is True
    assert stored["notify"] == {"enabled": True}
    assert "url" not in stored["notify"], "the address never goes in the yaml"


def test_unticking_the_extras_writes_nothing_when_they_were_never_on(settings_client):
    """Both default to off, so a form submitted with both boxes clear says
    exactly what the file already says by not mentioning them."""
    client, config_path = settings_client
    before = config_path.read_text(encoding="utf-8")

    client.post("/settings/checks", data={})

    assert config_path.read_text(encoding="utf-8") == before


def test_unticking_an_extra_that_was_on_turns_it_off(settings_client):
    client, config_path = settings_client
    client.post("/settings/checks", data={"validate_playability": "1"})

    client.post("/settings/checks", data={})

    assert _stored(config_path)["validate_playability"] is False


# ── the forms stay out of each other's fields ───────────────────────────────


def test_a_provider_save_does_not_turn_the_scan_off(settings_client):
    """The trap the blank-password rule on this page reasons about, in its
    checkbox form: a browser posts nothing at all for an unticked box, so a
    handler reading `enabled` off a save that never mentioned it would read
    every budget edit as "and stop scanning". Separate forms, separate routes.
    """
    client, config_path = settings_client
    _scanning(client, enabled=True, auto_source=True)

    client.post("/settings", data={"provider": "youtube", "max_per_run": "3"})

    manage = _stored(config_path)["manage"]
    assert manage.get("enabled", True) is True
    assert manage["auto_source"] is True


def test_a_scan_save_does_not_clear_the_sonarr_address(settings_client):
    """Same argument the other way round. The address is on its own form, and
    absent from this one is not somebody asking for it to be cleared."""
    client, config_path = settings_client
    client.post("/settings/sonarr", data={"sonarr_web_url": "http://10.0.0.5:8989"})

    _scanning(client, enabled=True, auto_source=True)

    assert _stored(config_path)["sonarr"]["web_url"] == "http://10.0.0.5:8989"


def test_each_save_leaves_a_banner_and_a_plain_load_none(settings_client):
    client, _ = settings_client

    scanning = client.get(_scanning(client, enabled=True, auto_source=True)
                          .headers["Location"]).get_data(as_text=True)
    checks = client.get(client.post("/settings/checks", data={"validate_playability": "1"})
                        .headers["Location"]).get_data(as_text=True)

    assert len(_boxed(scanning, "banner")) == 1 and len(_boxed(checks, "banner")) == 1
    assert not _boxed(client.get("/settings").get_data(as_text=True), "banner")


def test_a_config_the_loader_refuses_is_not_written_over(settings_client):
    """Loaded before anything is written, the way a provider save loads it: a
    config.yml Config.load won't take is one the settings page can't draw the
    form from either, so the answer is the page saying what is wrong with the
    file rather than a write on top of it."""
    client, config_path = settings_client
    config_path.write_text("manage:\n  enabled: true\n  enabled: false\n", encoding="utf-8")
    before = config_path.read_text(encoding="utf-8")

    resp = _scanning(client, enabled=False)

    assert resp.status_code == 500  # config_refused.html, not a bare traceback
    assert config_path.read_text(encoding="utf-8") == before


def test_a_half_daily_interval_is_shown_as_it_is_stored(settings_client, tmp_path):
    """A field rendered through int() shows 0 for half a day, and the next save
    of anything else on that form writes the 0 back — which the route then
    refuses, leaving somebody unable to save a budget because of a number they
    never typed."""
    client, config_path = settings_client
    config_path.write_text(
        config_path.read_text(encoding="utf-8").replace(
            "manage:\n", "manage:\n  interval_days: 0.5\n"), encoding="utf-8")

    body = client.get("/settings").get_data(as_text=True)

    assert 'name="interval_days"' in body and 'value="0.5"' in body


def test_a_whole_number_of_days_is_written_without_a_decimal_point(settings_client):
    """config.yml is read by people. `interval_days: 7.0` is a form's
    arithmetic showing through."""
    client, config_path = settings_client

    _scanning(client, enabled=True, interval_days="10")

    assert "interval_days: 10" in config_path.read_text(encoding="utf-8")
    assert "10.0" not in config_path.read_text(encoding="utf-8")


@pytest.mark.parametrize("typed", ["nan", "NaN", "inf", "-inf", "1e400"])
def test_an_interval_that_is_not_a_finite_number_is_refused(settings_client, typed):
    """float() takes all of these and no comparison refuses them: `nan <= 0` is
    False, so nan and inf both cleared the floor and were written. A stored
    `.nan` then made manage.due()'s "has it been N days" False for every
    timestamp there will ever be — the weekly scan silently never ran again,
    with this page still showing it ticked and nothing logged anywhere.

    This page has no auth by design, so the only thing between that and any
    client on the LAN is the check."""
    client, config_path = settings_client
    before = config_path.read_text(encoding="utf-8")

    resp = client.post("/settings/scanning", data={"enabled": "1", "interval_days": typed})

    assert resp.status_code == 400
    assert len(_boxed(resp.get_data(as_text=True), "error")) == 1
    assert config_path.read_text(encoding="utf-8") == before


@pytest.mark.parametrize("typed", ["0.001", "0.004", "1e-9"])
def test_an_interval_that_rounds_to_zero_is_refused(settings_client, typed):
    """The floor was checked against the typed value and the rounding happened
    after it, so 0.001 passed "more than zero days" and was written as 0.0 —
    which makes manage.due() true on every cycle. An hourly walk of a whole
    catalogue, which is the exact outcome that guard exists to stop."""
    client, config_path = settings_client
    before = config_path.read_text(encoding="utf-8")

    resp = client.post("/settings/scanning", data={"enabled": "1", "interval_days": typed})

    assert resp.status_code == 400
    assert config_path.read_text(encoding="utf-8") == before


def test_the_interval_field_does_not_refuse_a_value_somebody_else_stored(settings_client,
                                                                        tmp_path):
    """The field had step=0.5, which a browser enforces against the value it is
    rendered with — so a config.yml saying 3.3 made the whole scanning form
    unsubmittable, with the browser's own validation bubble as the only
    explanation. The route is what refuses a bad interval, and it can say
    why."""
    client, config_path = settings_client
    config_path.write_text(
        config_path.read_text(encoding="utf-8").replace(
            "manage:\n", "manage:\n  interval_days: 3.3\n"), encoding="utf-8")

    body = client.get("/settings").get_data(as_text=True)
    field = re.search(r'<input type="number" id="interval_days"[^>]*>', body).group(0)

    assert 'value="3.3"' in field
    # neither bound is the browser's: a step it enforces refused 3.3, and a min
    # it enforces would refuse the 0.005 somebody else's hand edit can leave
    # here just as silently. The route owns every bound on this value, where a
    # refusal can say which value and why.
    assert 'step="any"' in field
    assert "min=" not in field


def test_a_notify_block_that_is_not_a_block_refuses_the_whole_save(settings_client):
    """config.py reads a scalar `notify:` as off rather than refusing it, and
    says so out loud — so `notify: false` is a config.yml every page renders
    happily, and configwriter refuses. Written in order, the playability flag
    landed and then the notify write raised, so the page said the save was
    refused while half of it had already happened."""
    client, config_path = settings_client
    config_path.write_text(config_path.read_text(encoding="utf-8") + "\nnotify: false\n",
                           encoding="utf-8")
    before = config_path.read_text(encoding="utf-8")

    resp = client.post("/settings/checks", data={"validate_playability": "1"})

    assert resp.status_code == 400
    assert "notify" in resp.get_data(as_text=True)
    assert config_path.read_text(encoding="utf-8") == before, "half of the save landed"


def test_the_no_scan_empty_state_says_the_interval_the_file_says(settings_client, tmp_path):
    """Manage shows' empty state says "runs every N days", and N through int()
    is 0 for the half-day this form now lets somebody set."""
    client, config_path = settings_client
    config_path.write_text(
        config_path.read_text(encoding="utf-8").replace(
            "manage:\n", "manage:\n  interval_days: 0.5\n"), encoding="utf-8")

    body = client.get("/manage").get_data(as_text=True)

    assert _numbers(_empty(body)) == ["0.5"]
