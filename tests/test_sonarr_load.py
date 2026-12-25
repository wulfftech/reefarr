"""What one page's worth of questions costs Sonarr.

Both pages that list series used to ask for the whole library once per row.
The index page asked twice per row — the library, then that series' episodes —
so forty tracked series meant eighty requests, forty of them the biggest
response Sonarr sends this project, to answer forty questions about the one
copy of it. It took 5.8 seconds on a real instance.

So the library is cached per client and the episode reads overlap. Both are
easy to lose to a well-meaning refactor and neither shows up in a test that
only checks the numbers on the page, which is what this file is for.
"""

from __future__ import annotations

import threading

import pytest

from reefarr.sonarr import Sonarr


def _client(answers=None, delay: float = 0.0) -> Sonarr:
    """A client whose _get answers in-process and counts what it was asked.

    `answers` is {path: payload}; anything else comes back as []. The calls are
    on `.asked`, in order, and appending to a list is atomic enough to do from
    the pool's threads.
    """
    sonarr = Sonarr("http://sonarr.invalid", "key")
    sonarr.asked = []

    def _get(path, **params):
        sonarr.asked.append((path, params))
        if delay:
            # long enough that eight in a row could not finish inside the
            # window the overlapping test allows
            threading.Event().wait(delay)
        return (answers or {}).get(path, [])

    sonarr._get = _get
    return sonarr


def _episode(series_id, season=1, number=1, has_file=False, monitored=True):
    return {"id": series_id * 100 + number, "seriesId": series_id,
            "seasonNumber": season, "episodeNumber": number, "title": "ep",
            "airDate": "2020-01-01", "monitored": monitored, "hasFile": has_file}


# ── the library, fetched once ───────────────────────────────────────────────


def test_forty_lookups_cost_one_library_fetch():
    """series_by_tvdb walks the library, and every caller that does that does
    it in a loop — the index page's rows, and the fetch loop's pass over
    config.yml."""
    sonarr = _client({"series": [{"tvdbId": n, "id": n, "title": f"S{n}"} for n in range(40)]})

    for n in range(40):
        assert sonarr.series_by_tvdb(n)["title"] == f"S{n}"

    assert sonarr.asked == [("series", {})]


def test_the_library_is_fetched_again_once_the_window_has_passed(monkeypatch):
    """Short on purpose. The cache is there to stop one render asking forty
    times, not to keep a library anybody has to reason about: a person who
    adds a series in Sonarr and reloads the page has to see it."""
    sonarr = _client({"series": [{"tvdbId": 1, "id": 1}]})
    clock = [1000.0]
    monkeypatch.setattr("reefarr.sonarr.time.monotonic", lambda: clock[0])

    sonarr.all_series()
    clock[0] += Sonarr.LIBRARY_TTL - 0.1
    sonarr.all_series()
    assert len(sonarr.asked) == 1

    clock[0] += 0.2
    sonarr.all_series()
    assert len(sonarr.asked) == 2


def test_adding_a_series_drops_the_cached_library():
    """The one call here that changes the answer. /manage's worklist is
    filtered against exactly this list, so a stale copy would offer the Add
    button again on the row that was just pressed."""
    sonarr = _client({"series": [{"tvdbId": 1, "id": 1}]})
    sonarr._post = lambda path, payload: {"id": 9}
    sonarr.all_series()

    sonarr.add_series({"tvdbId": 2})
    sonarr.all_series()

    assert len(sonarr.asked) == 2


def test_another_client_for_the_same_sonarr_is_handed_the_same_library():
    """The web builds a client per request, so a library kept per client did
    nothing between requests. It is the process's,
    for LIBRARY_TTL, which still bounds how stale any of it can get."""
    first = _client({"series": [{"tvdbId": 1, "id": 1}]})
    second = _client({"series": [{"tvdbId": 1, "id": 1}]})

    first.all_series()
    assert second.all_series() == [{"tvdbId": 1, "id": 1}]

    assert len(first.asked) == 1 and len(second.asked) == 0


def test_a_client_with_another_key_or_address_asks_for_its_own():
    first = _client({"series": [{"tvdbId": 1, "id": 1}]})
    other_key = _client({"series": [{"tvdbId": 2, "id": 2}]})
    other_key.api_key = "another"
    elsewhere = _client({"series": [{"tvdbId": 3, "id": 3}]})
    elsewhere.url = "http://other-sonarr.invalid"

    first.all_series()

    assert other_key.all_series() == [{"tvdbId": 2, "id": 2}]
    assert elsewhere.all_series() == [{"tvdbId": 3, "id": 3}]


def test_forgetting_the_library_forgets_it_for_every_client():
    first = _client({"series": [{"tvdbId": 1, "id": 1}]})
    second = _client({"series": [{"tvdbId": 1, "id": 1}]})
    first.all_series()

    first.forget_library()
    second.all_series()

    assert len(second.asked) == 1


def test_a_library_older_than_its_ttl_is_asked_for_again(monkeypatch):
    first = _client({"series": [{"tvdbId": 1, "id": 1}]})
    second = _client({"series": [{"tvdbId": 1, "id": 1}]})
    now = [1000.0]
    monkeypatch.setattr("reefarr.sonarr.time.monotonic", lambda: now[0])
    first.all_series()

    now[0] += Sonarr.LIBRARY_TTL
    second.all_series()

    assert len(second.asked) == 1


# ── the episode reads, overlapped ──────────────────────────────────────────


def test_progress_many_answers_every_series_it_was_given():
    sonarr = _client({"episode": [_episode(1, has_file=True), _episode(1, number=2)]})

    counts = sonarr.progress_many([(11, None, None), (12, None, None), (13, None, None)])

    assert set(counts) == {11, 12, 13}
    assert counts[11] == {"present": 1, "missing": 1, "total": 2}
    assert len(sonarr.asked) == 3


def test_progress_many_passes_each_series_its_own_season_window():
    """The window belongs to the series, not to the batch: the index page's
    rows each have their own `seasons`/`seasons_from` out of config.yml, and a
    batch that dropped them would count episodes this tool never looks at.

    The two windows are chosen to give two different totals. With one episode
    each side, both answers were 1 and this passed just as happily when every
    job was handed the first job's window — a library whose first tracked
    series has `seasons: [1]` would then have reported season 1 only, for all
    forty rows, with the suite green."""
    sonarr = _client({"episode": [_episode(1, season=1), _episode(1, season=2, number=2),
                                  _episode(1, season=3, number=3)]})

    counts = sonarr.progress_many([(11, [1, 2], None), (12, None, 3)])

    assert counts[11]["total"] == 2  # seasons 1 and 2, by `seasons`
    assert counts[12]["total"] == 1  # season 3 alone, by the `seasons_from` floor


def test_nothing_to_ask_asks_nothing():
    """An empty worklist is the ordinary state of the section this feeds, and a
    pool started for no jobs is two threads and a wait for nothing."""
    sonarr = _client()

    assert sonarr.progress_many([]) == {}
    assert sonarr.asked == []


def test_one_series_is_asked_on_this_thread():
    """No pool for a single job. Most pages that use this have one row, and a
    thread pool for one request is pure overhead — this also keeps a
    single-row page's traceback on the caller's stack."""
    sonarr = _client({"episode": [_episode(1)]})
    here = threading.current_thread().name
    seen = []
    real = sonarr._get
    sonarr._get = lambda path, **params: seen.append(threading.current_thread().name) or real(path, **params)

    sonarr.progress_many([(11, None, None)])

    assert seen == [here]


def test_the_reads_overlap():
    """The wait is the requests, not the counting. Eight reads of a tenth of a
    second each take a tenth of a second, not eight."""
    import time

    sonarr = _client({"episode": [_episode(1)]}, delay=0.1)

    started = time.monotonic()
    sonarr.progress_many([(sid, None, None) for sid in range(100, 108)])
    took = time.monotonic() - started

    assert len(sonarr.asked) == 8
    assert took < 0.5, f"eight overlapping 0.1s reads took {took:.2f}s"


def test_a_failure_in_one_read_comes_back_out_of_the_pool():
    """Every caller treats a Sonarr that failed as one failure for the whole
    set — half a set of counts in a sortable column is worse than none — so a
    raise must not be swallowed into a missing key."""
    sonarr = _client({"episode": [_episode(1)]})

    def boom(path, **params):
        raise ConnectionError("refused")

    sonarr._get = boom

    with pytest.raises(ConnectionError):
        sonarr.progress_many([(sid, None, None) for sid in range(100, 104)])


def test_more_jobs_than_workers_still_only_run_workers_at_a_time():
    """The bound is a statement about Sonarr: eight overlapping reads is less
    than its own UI makes of it, and four hundred would be an outage this page
    caused."""
    sonarr = _client({"episode": [_episode(1)]})
    live, peak, lock = [0], [0], threading.Lock()
    real = sonarr._get

    def _get(path, **params):
        with lock:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
        try:
            threading.Event().wait(0.02)
            return real(path, **params)
        finally:
            with lock:
                live[0] -= 1

    sonarr._get = _get
    sonarr.progress_many([(sid, None, None) for sid in range(100, 140)], workers=4)

    assert peak[0] <= 4


# ── the sessions those threads use ─────────────────────────────────────────


def test_each_thread_gets_its_own_session():
    """requests.Session is not documented as thread-safe, and the answer to
    that here is a session per thread rather than a lock — a lock would
    serialise the very requests the pool exists to overlap."""
    sonarr = Sonarr("http://sonarr.invalid", "key")
    mine = sonarr.session
    theirs = []

    thread = threading.Thread(target=lambda: theirs.append(sonarr.session))
    thread.start()
    thread.join()

    assert mine is sonarr.session       # ...and the same one every time, on one thread
    assert theirs[0] is not mine


def test_every_session_carries_the_key_and_the_login():
    """A pool worker's session is built on the worker, so a key or a proxy
    login bolted on in __init__ alone would only ever reach the first
    thread — and every request past the first would come back 401."""
    sonarr = Sonarr("http://tvg:S3cret@sonarr.invalid", "key")
    theirs = []

    thread = threading.Thread(target=lambda: theirs.append(sonarr.session))
    thread.start()
    thread.join()

    assert theirs[0].headers["X-Api-Key"] == "key"
    assert theirs[0].auth == ("tvg", "S3cret")
    # ...and the address it asks is the one without the login in it
    assert sonarr.url == "http://sonarr.invalid"


def test_a_failure_stops_the_batch_rather_than_draining_it():
    """The pool used to be left through `with`, which shuts it down *waiting* —
    so the first failure was followed by every queued job running to completion
    before the exception left the method.

    Against a Sonarr that answers /series and then hangs on /episode (a
    restart, a locked database, a proxy black-holing requests) that turned one
    30-second timeout into one per wave: forty rows at eight workers meant the
    page saying "Sonarr didn't answer" took two and a half minutes to say it,
    and forty doomed requests were aimed at the sick Sonarr on the way.

    Nothing can interrupt a read already in flight, so what cancelling buys is
    the queue: the waves that had not started. The reads here take long enough
    (0.1s) for that to be the same shape as the real thing — with the failure
    instantaneous, several waves finish before the main thread is even woken,
    which measures the scheduler rather than the fix. Drained, this is 40
    requests and a full second; the bounds below leave a wide margin either
    side of that, because a test that fails on a busy machine is worse than no
    test."""
    import time

    sonarr = _client({"episode": [_episode(1)]}, delay=0.1)
    real = sonarr._get

    def boom(path, **params):
        real(path, **params)          # records the call, and waits like a read
        raise ConnectionError("refused")

    sonarr._get = boom

    started = time.monotonic()
    with pytest.raises(ConnectionError):
        sonarr.progress_many([(sid, None, None) for sid in range(100, 140)], workers=4)
    took = time.monotonic() - started

    assert len(sonarr.asked) <= 12, f"{len(sonarr.asked)} of 40 doomed requests were made"
    # the count above is the assertion that matters; this one is a second
    # reading of the same fact, and its bound is loose on purpose — drained,
    # this is ten waves and a full second, and a test that fails on a busy
    # machine is worse than no test
    assert took < 0.8, f"the batch took {took:.2f}s to give up on a failure it saw at 0.1s"
