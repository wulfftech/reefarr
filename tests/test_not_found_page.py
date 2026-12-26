"""An address with nothing behind it answers 404 in the app's own page.

It used to be the framework's bare one, with no way back. The page draws the rail and links to two
pages that always work, and never repeats the address: a link can have any words in one
(test_a_link_puts_no_words_on_a_page).
"""

from __future__ import annotations

import re

import pytest

from test_web import web_client  # noqa: F401


def _main(body):
    return body[body.index('id="main"'):]


@pytest.mark.parametrize("path", ["/no-such-page", "/series/999999/edit", "/verify/999999", "/split/999999",
                                  "/static/none.css"])
def test_it_is_the_apps_page_and_still_a_404(web_client, path):  # noqa: F811
    client, _, _ = web_client
    resp = client.get(path)
    body = resp.get_data(as_text=True)

    assert resp.status_code == 404
    assert 'class="rail"' in body
    links = re.findall(r'<a class="btn[^"]*" href="([^"]+)"', _main(body))
    assert links == ["/", "/manage"]
    assert [client.get(link).status_code for link in links] == [200, 200]


def test_a_button_pressed_for_a_series_that_has_gone_lands_on_it_too(web_client):  # noqa: F811
    client, _, _ = web_client
    resp = client.post("/run/999999")
    assert resp.status_code == 404 and 'class="rail"' in resp.get_data(as_text=True)


def test_no_page_is_marked_as_the_one_being_read_for_an_address_no_route_has(web_client):  # noqa: F811
    client, _, _ = web_client
    assert "aria-current" not in client.get("/no-such-page").get_data(as_text=True).split("</nav>")[0].split('class="rail"')[1]


def test_the_address_is_not_repeated(web_client):  # noqa: F811
    client, _, _ = web_client
    body = client.get("/call-0800-this-number?said=pay-here").get_data(as_text=True)
    assert "0800" not in body and "pay-here" not in body


def test_it_draws_over_a_config_that_will_not_load(web_client, monkeypatch):  # noqa: F811
    """The strip and the counts come from config.yml, and this page is where a wrong address lands
    whatever state that is in."""
    from reefarr import web as web_module

    client, _, _ = web_client

    def refused(*a, **k):
        raise web_module.ConfigRefused("config.yml: broken")
    monkeypatch.setattr(web_module, "_read_config", refused)
    resp = client.get("/no-such-page")
    assert resp.status_code == 404 and 'href="/manage"' in _main(resp.get_data(as_text=True))
