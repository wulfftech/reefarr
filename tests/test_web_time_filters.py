"""The time filters over a hand-edited timestamp that parses and cannot be shown.

`local`, `ago` and `until` treat anything unparseable as "" so a corrupt
timestamp draws as nothing rather than as a wrong number. That covered strings
fromisoformat refuses, and missed the ones it accepts: "9999-12-31T23:59:59-23:00"
is a valid date whose UTC instant is past year 9999, so astimezone() raises
OverflowError, and "0001-01-01T00:00:00+05:00" is before year 1 in UTC. Those
reached every page that draws a stored time, and the stored scan's `sourced` log
put one on /manage as a bare 500.

A naive time ("9999-12-31T23:59:59", "0001-01-01T00:00:00") is different: whether
it converts depends on the host's zone and platform (Windows raises for year 1;
a Linux container on UTC converts both without complaint). Those are pinned only
as "the page survives them", which holds everywhere, never as "local() is empty".
"""
from __future__ import annotations

import datetime as dt
import re

import pytest

from reefarr import web
from test_manage_sourced_log import logged
from test_web import _manage_state, web_client  # noqa: F401

# valid ISO dates whose UTC instant is outside year 1..9999, so no host zone or
# platform can convert them: local() must be empty for these, on any machine
UNREPRESENTABLE = [
    "9999-12-31T23:59:59-23:00",
    "0001-01-01T00:00:00+05:00",
]

# naive edge dates: whether the conversion into the host's zone overflows depends
# on that zone and the platform, so only "nothing raises" can be asserted of them
ZONE_DEPENDENT = [
    "9999-12-31T23:59:59",
    "0001-01-01T00:00:00",
]

NOW = dt.datetime(2026, 9, 1, 12, 0, tzinfo=dt.timezone.utc)


@pytest.mark.parametrize("iso", UNREPRESENTABLE)
def test_local_shows_nothing_for_a_time_it_cannot_convert(iso):
    assert web.local(iso) == ""


@pytest.mark.parametrize("iso", ZONE_DEPENDENT)
def test_local_does_not_raise_over_a_naive_edge_date(iso):
    assert isinstance(web.local(iso), str)


@pytest.mark.parametrize("iso", UNREPRESENTABLE + ZONE_DEPENDENT)
def test_ago_and_until_do_not_raise_over_them(iso):
    # what they say is not the point (ten thousand years ago is at least true);
    # that a page survives them is
    assert isinstance(web.ago(iso, now=NOW), str)
    assert isinstance(web.until(iso, now=NOW), str)


def test_a_sane_time_still_converts():
    assert web.local("2026-09-01T10:00:00+00:00") != ""
    assert web.ago("2026-09-01T10:00:00+00:00", now=NOW) == "2h ago"


@pytest.mark.parametrize("iso", UNREPRESENTABLE + ZONE_DEPENDENT)
def test_manage_renders_a_logged_entry_whose_time_cannot_be_shown(web_client, tmp_path, iso):
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", sourced=[logged("Gruen", at=iso)])

    resp = client.get("/manage")

    assert resp.status_code == 200
    # the logged entry is drawn, its time and all, which is where the page fell over
    drawn = re.findall(r'<div class="problem">(.*?)</div>', resp.get_data(as_text=True), re.S)
    assert [entry for entry in drawn if f'<time class="rel" datetime="{iso}"' in entry and "Gruen" in entry]
