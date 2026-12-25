"""Manage shows' Clear link follows the filtered list, typed or loaded.

The link was drawn only when the page was loaded with a query, so after filtering by
typing (which swaps the list without a page load) there was nothing to press. It is always on the page now, hidden with nothing to clear,
and the filter script shows it once what it draws is filtered and hides it again when
it isn't. Its href never holds the query.
"""

from __future__ import annotations

from test_filter_script import DEBOUNCE, pytestmark, run  # noqa: F401


def test_typing_a_query_shows_clear():
    out = run([{"type": "bluey", "wait": DEBOUNCE + 200}])
    assert out["list"] == 'rows for "bluey"'
    assert out["clearHidden"] is False


def test_erasing_it_hides_clear_again():
    out = run([{"type": "bluey", "wait": DEBOUNCE + 200}, {"type": "", "wait": DEBOUNCE + 200}])
    assert out["clearHidden"] is True


def test_a_failed_request_leaves_clear_as_the_list_on_screen_has_it():
    out = run([{"type": "bluey", "wait": DEBOUNCE + 200}], fail=[0])
    assert out["clearHidden"] is True


def test_a_page_with_no_clear_still_filters():
    out = run([{"type": "bluey", "wait": DEBOUNCE + 200}], noClear=True)
    assert out["list"] == 'rows for "bluey"' and out["clearHidden"] is None
    # ...all the way: the address bar follows, which is the step after the Clear's
    assert out["search"] == "?q=bluey"
