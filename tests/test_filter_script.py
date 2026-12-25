"""Manage shows' live filter, as the state machine it is.

The only JavaScript in this project that owns any state, and three rounds of
review found four real defects in it: a failed fetch wedging the control so
that the Filter button — the documented way out — did nothing at all; the
swapped-in rows dropping the Sonarr table's sort, so a press after typing
reverted a sort the reader had set; a query the reader backed out of drawing
itself over the list and putting its own query in the address bar; and then,
in the first version of this very file, a harness that could not produce an
out-of-order answer, so the test named for the sequence guard did not exercise
it and deleting that guard killed nothing.

None of that is visible in rendered HTML, which is all the rest of this suite
can see. All of it is visible in a state machine, so the script is lifted out
of base.html — lifted, not copied, because a copy drifts — and run against a
stub of exactly as much browser as it touches, with real timers and real
promises. See filter_harness.mjs.

Every test here was checked by mutation: the line it is written for was
deleted from base.html, and the test had to fail. A test in this file that
survives its own mutant is a test that pins nothing, which is the failure mode
this whole file exists to answer.

Skipped where node isn't installed, the way test_staging skips what needs the
real `requests`: this app needs no JavaScript runtime and this suite must not
start needing one to pass. The cost is real — on a machine without node these
guarantees are unchecked — and it is why the harness is kept small enough to
be worth reading on the machine that can't run it.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from reefarr import web as web_module

HARNESS = Path(__file__).resolve().parent / "filter_harness.mjs"
PAGE = Path(web_module.__file__).resolve().parent / "templates" / "base.html"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="node isn't installed here")

# The script's own debounce, which every scenario's timings are written
# against: a step's wait has to clear it for that keystroke to become a
# request, and has to be under it for two keystrokes to collapse into one.
DEBOUNCE = 250


def run(steps, **scenario) -> dict:
    """Drive the real script through `steps` and report what the page holds.

    A step is {"type": "what is in the field now"} and/or {"submit": true},
    with an optional "wait" in ms after it. `fail` lists the indexes of fetches
    that reject (a dropped connection) and `status` those that answer non-2xx
    (what a 500 from the app looks like). `latency` is how long every answer
    takes; `latencies` gives one per request, which is how an older query is
    made to answer after a newer one.
    """
    scenario["steps"] = steps
    scenario["html"] = PAGE.read_text(encoding="utf-8")
    done = subprocess.run([NODE, str(HARNESS)], input=json.dumps(scenario),
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-3000:]
    out = json.loads(done.stdout)
    assert "error" not in out, out["error"]
    return out


# ── the ordinary path ───────────────────────────────────────────────────────


def test_typing_a_word_is_one_request_and_draws_its_answer():
    """The debounce is the whole reason this is affordable: a word typed at
    speed is one request, not one per letter.

    Asserted as "fewer than the letters" rather than "exactly one", because
    exactly-one is a claim about the machine's event loop and not about this
    script — a stall between two keystrokes is a second request and a red test
    that means nothing."""
    got = run([{"type": "b", "wait": 30}, {"type": "bl", "wait": 30},
               {"type": "blu", "wait": 30}, {"type": "blue", "wait": 30},
               {"type": "bluey"}], latency=60)

    assert got["requests"][-1] == "/manage/rows?q=bluey"
    assert len(got["requests"]) < 5, "every keystroke became a request"
    assert got["list"] == 'rows for "bluey"'
    assert got["search"] == "?q=bluey"
    assert got["busy"] is None


def test_the_swap_carries_the_other_tables_sort():
    """Every link and every button in what comes back carries the page's state
    onward, so a fragment fetched without these answered a press with a
    redirect that had silently dropped the sort the reader set on the table
    above — while the identical press before typing preserved it."""
    got = run([{"type": "bluey"}], search="?sort=series&dir=desc", latency=60)

    assert got["requests"] == ["/manage/rows?q=bluey&sort=series&dir=desc"]
    # ...and the address bar keeps them too, so a reload is the same page
    assert "sort=series" in got["search"] and "dir=desc" in got["search"]
    assert "q=bluey" in got["search"]


def test_a_new_search_is_a_new_list_and_drops_the_page_number():
    """Page 4 of the old list means nothing about the new one, and the number
    would otherwise ride along in the address bar into a reload."""
    got = run([{"type": "bluey"}], search="?page=4", latency=60)

    assert got["search"] == "?q=bluey"


def test_the_query_reaches_the_server_as_the_reader_typed_it():
    """An unescaped & would split the query string, and the half after it
    would arrive as a parameter of its own."""
    got = run([{"type": "a & b"}], latency=60)

    assert got["requests"] == ["/manage/rows?q=a%20%26%20b"]
    assert got["list"] == 'rows for "a & b"'


def test_clearing_the_field_asks_for_the_whole_list_again():
    got = run([{"type": "bluey"}, {"type": ""}], latency=60)

    assert got["requests"] == ["/manage/rows?q=bluey", "/manage/rows?q="]
    assert got["list"] == 'rows for ""'
    assert got["search"] == ""


def test_the_button_never_submits_the_form():
    """Everything else here is beside the point if it does: a submit is a
    whole-page navigation, and this control exists to avoid one."""
    got = run([{"type": "bluey"}, {"submit": True}], latency=60)

    assert got["prevented"] == 1


def test_pressing_filter_on_what_is_already_shown_asks_nothing():
    """A press that would re-fetch the list already on screen is a hundred rows
    of work for no change."""
    got = run([{"type": "bluey"}, {"submit": True}, {"submit": True}], latency=60)

    assert got["requests"] == ["/manage/rows?q=bluey"]
    assert got["prevented"] == 2, "...and it still stopped both navigations"


def test_a_page_without_a_filter_is_left_alone():
    """The script is in base.html, so it runs on every page in the app. On the
    ones with no filter it must find nothing and do nothing — not throw, which
    would take the rest of the page's scripts with it."""
    got = run([{"type": "bluey"}], missing=["addable"], latency=60)

    assert got["requests"] == []


# ── the paths the reviews found ────────────────────────────────────────────


def test_a_failed_fetch_leaves_the_last_answer_up_and_the_button_retries():
    """`showing` used to be advanced on the way out, so one failure left the
    field saying "bluey" over rows for something else, and swap() then saw the
    query it thought it was already showing: the button did nothing, every
    press, and only editing the text escaped it.

    The first query is drawn before the failing one, so "the last true answer
    is still on screen" is a claim about something that was actually drawn."""
    # the press has to land after the failure, not while that request is still
    # out — a press during one is a different case, and the test below it
    got = run([{"type": "bluey"}, {"type": "blueyx", "wait": 500}, {"submit": True}],
              latency=60, fail=[1])

    assert got["failed"] == 1
    assert got["requests"] == ["/manage/rows?q=bluey", "/manage/rows?q=blueyx",
                               "/manage/rows?q=blueyx"]
    assert got["list"] == 'rows for "blueyx"', "the retry's answer never drew"
    assert got["busy"] is None, "the dim outlived the request"


def test_a_failed_fetch_changes_nothing_on_the_page():
    """What is on screen is still the last true answer and the URL still
    describes it. Rewriting either on a failure would leave the page claiming
    to show a query it had not been able to ask."""
    got = run([{"type": "bluey"}, {"type": "blueyx"}], latency=60, fail=[1])

    assert got["list"] == 'rows for "bluey"'
    assert got["search"] == "?q=bluey"
    assert got["busy"] is None


def test_a_500_is_treated_as_a_failure_and_not_drawn():
    """The app answers 500 when config.yml can't be read — an error page, with
    a body. Drawn into the list it would be a page inside a page; the script
    has to refuse it on the status, not on the connection."""
    got = run([{"type": "bluey"}, {"type": "blueyx"}], latency=60, status=[1])

    assert got["list"] == 'rows for "bluey"'
    assert got["busy"] is None


def test_backing_out_of_a_query_while_it_is_in_flight_corrects_itself():
    """The regression the second review found. `showing` was doing two jobs —
    what is drawn, and what has been asked for — so a reader who backspaced a
    typo while the request was out got no corrective request at all: the
    abandoned answer drew itself over the list and put its own query in the
    address bar, under a field that said something else.

    Backspacing a typo is the ordinary way in, and the field is type=search, so
    the browser's own clear button is another.

    The first query has to be fully drawn before the excursion — that is what
    puts it in `showing`, and the bug is the guard testing against a value that
    lags the request in flight. A version of this that types straight past it
    never reproduces, and passed against the broken code."""
    got = run([{"type": "bluey", "wait": 600}, {"type": "blueyx", "wait": 400},
               {"type": "bluey"}], latencies=[60, 1500, 60], settle=800)

    assert got["field"] == "bluey"
    assert got["list"] == 'rows for "bluey"', "the abandoned query is on screen"
    assert got["search"] == "?q=bluey"


def test_backing_out_to_nothing_while_in_flight_corrects_itself_too():
    """The worse half of the same bug: the field reads empty while the list is
    still a filtered subset, so a reader concludes a show isn't addable when it
    is — and the address bar carries the filter into a reload or a link."""
    # The field starts empty, so the empty list is what `showing` holds without
    # anything being fetched for it — which is the state a reader is in when
    # they type one letter and think better of it. The settle outlasts the
    # abandoned answer, so "it did not draw" is asserted rather than assumed.
    got = run([{"type": "b", "wait": 400}, {"type": ""}],
              latencies=[1500, 60], settle=1800)

    assert got["field"] == ""
    assert got["list"] == 'rows for ""'
    assert got["search"] == ""


def test_an_answer_that_lands_after_a_newer_one_does_not_draw():
    """Answers come back out of order — a broader query is a bigger answer and
    often a slower one — and the older one landing last leaves the list
    disagreeing with the field until the next keystroke.

    Which needs the older request to actually be the slower one. The first
    version of this test gave every answer the same latency, so they could only
    land in the order they were fired: it passed with the guard deleted from
    the page, and the one behaviour this file had no coverage for was the one
    it was named after."""
    got = run([{"type": "bl", "wait": 400}, {"type": "blue"}],
              latencies=[1500, 60], settle=1800)

    assert got["requests"] == ["/manage/rows?q=bl", "/manage/rows?q=blue"]
    assert got["list"] == 'rows for "blue"', "the stale answer drew over the newer one"
    assert got["search"] == "?q=blue"


def test_two_presses_during_one_flight_do_not_ask_twice():
    """`asking` is what stops the second: the first request is still out, and
    it is for this exact query."""
    got = run([{"type": "bluey", "wait": 400}, {"submit": True, "wait": 20},
               {"submit": True}], latency=900, settle=1200)

    assert got["requests"] == ["/manage/rows?q=bluey"]
    assert got["list"] == 'rows for "bluey"'
