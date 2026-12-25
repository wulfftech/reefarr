"""The rail's counts: what waits on Manage shows, Quality fallback and Episode
verification, on the link to each, on every page (web._rail_counts).

Each count comes from the state file its page reads, by the rule that page
draws its own table by, so a link and its page say the same thing. None of
them asks Sonarr. A count that can't be worked out is no count, and the page
draws as before. What each reader does with a hostile file is the matrix's:
the fallback and verification families and the stored scan's consumers run
these counts over every variant.
"""

from __future__ import annotations

import datetime as dt
import json
import re

import pytest

from test_web import _FakeSonarr, _rendered, web_client  # noqa: F401
from reefarr import web as web_module
from reefarr.verify import verdict as v

NOW = dt.datetime.now(dt.timezone.utc)


def _stamp(**delta) -> str:
    return (NOW + dt.timedelta(**delta)).isoformat(timespec="seconds")


def _link(body: str, page: str) -> str:
    """One rail link's inside, by where it goes."""
    rail = re.search(r'<nav class="rail".*?</nav>', _rendered(body), re.S).group(0)
    return next(inner for href, inner in re.findall(r'<a class="nav" href="([^"]*)"[^>]*>(.*?)</a>', rail, re.S)
                if href == page)


def _count(body: str, page: str) -> str | None:
    """What a link's count says, or None for none."""
    found = re.search(r'<span class="n[^"]*"[^>]*>(?:<svg.*?</svg>)?([^<]+)<span class="vh">',
                      _link(body, page), re.S)
    return found.group(1) if found else None


def _title(link: str) -> str:
    """The hover title on a link's count."""
    return re.search(r'<span class="n[^"]*" title="([^"]*)"', link).group(1)


# ── Manage shows: shows new since the last scan ──────────────────────────────


def _row(key, title, tvdb_id, **extra):
    return {"platform": "iview", "key": key, "title": title, "title_exact": True,
            "url": f"https://example.invalid/iview/{key}", "real_title": title, "kind": "series",
            "tvdb_id": tvdb_id, "tvdb_title": title, "year": 2020, "network": "ABC", "why": "",
            "season": None, "looked_up": None, **extra}


def _scan(tmp_path, added=()):
    """A stored scan with three shows new at it: two Sonarr could take, and a film."""
    new = [_row("one", "One", 9001), _row("two", "Two", 9002),
           _row("film", "A Film", None, kind="feature", why="a film")]
    report = {"last_scan": _stamp(hours=-2), "first_ever": False,
              "arrivals": new, "absent": new + [_row("old", "Old", 9003)],
              "known": {"iview": ["one", "two", "film", "old"]},
              "added": [{"platform": "iview", "key": key, "at": at, "ok": True} for key, at in added]}
    (tmp_path / "manage.json").write_text(json.dumps(report), encoding="utf-8")


def test_new_shows_are_the_ones_the_worklist_marks_new(web_client, tmp_path):  # noqa: F811
    client, _, _ = web_client
    _scan(tmp_path)

    body = client.get("/settings").get_data(as_text=True)

    assert _count(body, "/manage") == "2", "the film is no Add, so not on the list"
    link = _link(body, "/manage")
    assert _title(link).startswith("2 ") and '<span class="vh">' in link, \
        "the count is said in its title and to a screen reader"
    assert "due" not in link and "i-alert" not in link, "new shows want nobody: no warning"


def test_a_show_added_from_the_page_since_the_scan_is_not_counted(web_client, tmp_path):  # noqa: F811
    client, _, _ = web_client
    _scan(tmp_path, added=[("one", _stamp(minutes=-5)), ("two", _stamp(days=-3))])

    body = client.get("/settings").get_data(as_text=True)

    assert _count(body, "/manage") == "1", "an add older than the scan was the scan's to judge"


def test_the_count_is_the_pages_own(web_client, tmp_path):  # noqa: F811
    """/manage marks the same rows New, with Sonarr's library to hand."""
    client, _, _ = web_client
    _scan(tmp_path, added=[("one", _stamp(minutes=-5))])

    body = _rendered(client.get("/manage").get_data(as_text=True))

    assert body.count('<span class="pill pill-new">') == int(_count(body, "/manage")) == 1


def test_the_count_asks_sonarr_nothing(web_client, tmp_path, monkeypatch):  # noqa: F811
    client, _, _ = web_client
    _scan(tmp_path)

    def asked(*a, **kw):
        raise AssertionError("the rail asked Sonarr")

    monkeypatch.setattr(_FakeSonarr, "all_series", asked)
    monkeypatch.setattr(_FakeSonarr, "series_by_tvdb", asked)

    assert _count(client.get("/settings").get_data(as_text=True), "/manage") == "2"


# ── Quality fallback: past the grace period ──────────────────────────────────


def _fallback(tmp_path, *outcomes):
    (tmp_path / "fallback.json").write_text(json.dumps({
        "updated": _stamp(), "state": "idle",
        "episodes": [{"episode_id": n + 1, "outcome": o, "series": "S", "code": f"1x{n + 1:02d}"}
                     for n, o in enumerate(outcomes)]}), encoding="utf-8")


def test_past_grace_is_the_pages_still_missing_table(web_client, tmp_path):  # noqa: F811
    client, _, _ = web_client
    _fallback(tmp_path, "grace", "grace", "nothing", "queued", "deferred", "error", "grabbed",
              "would-grab")

    body = client.get("/").get_data(as_text=True)

    assert _count(body, "/fallback") == "4", "grace and grabbed rows aren't waiting on anybody"
    link = _link(body, "/fallback")
    assert 'class="n due"' in link and "#i-alert" in link, "a count that wants somebody has its mark"
    assert _title(link).startswith("4 ") and '<span class="vh">' in link


# ── Episode verification: files that aren't what they're named ──────────────


def _verify(tmp_path, *counts):
    series = {str(n + 1): {"title": f"S{n}", "checked": _stamp(), "seasons": [1], "counts": c}
              for n, c in enumerate(counts)}
    (tmp_path / "verify.json").write_text(json.dumps({"updated": _stamp(), "series": series}),
                                          encoding="utf-8")


def test_mismatches_are_another_episode_or_anothers_subtitles(web_client, tmp_path):  # noqa: F811
    client, _, _ = web_client
    _verify(tmp_path, {v.MATCHES: 19, v.LOOKS_LIKE: 2, v.SUBTITLES_ARE: 1, v.CANT_TELL: 5},
            {v.MATCHES: 3, v.LOOKS_LIKE: 1, v.SUBTITLES_ARE: 0, v.CANT_TELL: 0})

    body = client.get("/").get_data(as_text=True)

    assert _count(body, "/verify") == "4", "can't tell is not a mismatch"
    assert 'class="n due"' in _link(body, "/verify")


# ── what every count does ────────────────────────────────────────────────────


def test_nothing_waiting_is_no_count(web_client, tmp_path):  # noqa: F811
    client, _, _ = web_client
    _fallback(tmp_path, "grace")
    _verify(tmp_path, {v.MATCHES: 4, v.LOOKS_LIKE: 0, v.SUBTITLES_ARE: 0, v.CANT_TELL: 0})

    body = client.get("/").get_data(as_text=True)

    for page in ("/manage", "/fallback", "/verify"):
        assert 'class="n' not in _link(body, page), page


def test_a_count_past_99_says_so_without_the_digits(web_client, tmp_path):  # noqa: F811
    """The rail is measured to hold the widest label beside the alert mark and "99+"."""
    client, _, _ = web_client
    _verify(tmp_path, {v.MATCHES: 0, v.LOOKS_LIKE: 10 ** 6, v.SUBTITLES_ARE: 0, v.CANT_TELL: 0})

    link = _link(client.get("/").get_data(as_text=True), "/verify")

    assert ">99+<" in link and 'title="1000000 ' in link
    _verify(tmp_path, {v.MATCHES: 0, v.LOOKS_LIKE: 99, v.SUBTITLES_ARE: 0, v.CANT_TELL: 0})
    assert _count(client.get("/").get_data(as_text=True), "/verify") == "99"


def test_a_count_that_cant_be_worked_out_costs_only_itself(web_client, tmp_path, monkeypatch):  # noqa: F811
    client, _, _ = web_client
    _verify(tmp_path, {v.MATCHES: 0, v.LOOKS_LIKE: 3, v.SUBTITLES_ARE: 0, v.CANT_TELL: 0})

    def broken(cfg):
        raise RuntimeError("a bug, not a file")

    monkeypatch.setattr(web_module, "_past_grace", broken)

    resp = client.get("/settings")

    assert resp.status_code == 200
    assert _count(resp.get_data(as_text=True), "/verify") == "3"


def test_a_config_that_cant_be_read_draws_the_rail_without_counts(web_client, tmp_path, monkeypatch):  # noqa: F811
    """The files the counts come from are named in config.yml."""
    client, _, _ = web_client
    _fallback(tmp_path, "nothing")

    def refuse(path):
        raise SystemExit("config.yml: series 1 has no sources")

    monkeypatch.setattr(web_module, "Config", type("C", (), {"load": staticmethod(refuse)}))

    resp = client.get("/settings")

    assert resp.status_code == 500 and "has no sources" in resp.get_data(as_text=True)
    assert _count(resp.get_data(as_text=True), "/fallback") is None


def test_the_current_link_keeps_its_label_with_a_count(web_client, tmp_path):  # noqa: F811
    """The phone bar hides the label of every link and has to leave the count."""
    client, _, _ = web_client
    _fallback(tmp_path, "nothing")

    body = client.get("/fallback").get_data(as_text=True)

    assert '<a class="nav" href="/fallback" aria-current="page">' in body
    assert ".rail a.nav > span:not(.n) {" in body, "below 560px the label goes and the count stays"
    phone = body.split("@media (max-width: 560px) {")[1].split("\n}")[0]
    assert ".rail a.nav .n { position: absolute;" in phone, "...on the icon's corner, not beside it"
    assert ".rail a.nav .n .i { display: none; }" in phone


@pytest.mark.parametrize("page", ["/", "/manage", "/discover", "/grab", "/fallback", "/split", "/verify",
                                  "/activity", "/settings"])
def test_every_page_draws_the_counts(web_client, tmp_path, page):  # noqa: F811
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True,
                           "titleSlug": "already-configured"}]
    _fallback(tmp_path, "nothing", "error")

    assert _count(client.get(page).get_data(as_text=True), "/fallback") == "2", page


def test_a_fragment_with_no_rail_works_out_no_counts(web_client, tmp_path, monkeypatch):  # noqa: F811
    """Manage shows' rows behind the live filter are rendered on each pause in
    typing, and the stored scan is the count that costs anything."""
    client, _, _ = web_client
    _scan(tmp_path)

    calls = []
    monkeypatch.setattr(web_module, "_rail_counts", lambda cfg: calls.append(1) or {})

    assert client.get("/manage/rows?q=one").status_code == 200
    assert calls == [], "the counts were worked out for a fragment with no rail"


def test_a_page_works_the_counts_out_once(web_client, tmp_path, monkeypatch):  # noqa: F811
    client, _, _ = web_client
    _scan(tmp_path)
    calls = []
    real = web_module._rail_counts

    def counted(cfg):
        calls.append(1)
        return real(cfg)

    monkeypatch.setattr(web_module, "_rail_counts", counted)

    body = client.get("/settings").get_data(as_text=True)

    assert calls == [1] and _count(body, "/manage") == "2"
