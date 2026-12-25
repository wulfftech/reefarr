"""The gate on fetching the whole series: only when a listing states a number one
of the still-unmatched episodes is waiting on.

Runner._plan takes the series' episode list as a function, because a channel
that names its episodes claims no numbers and would pay a Sonarr request per
series per cycle for nothing (see the comment above `whole_series` in
Runner._run_series). The gate is three conditions, and a mutant of any one of
them is invisible to a test that only checks the list arrives when it should:

* the numbers waited on are the episodes *left after* the free matches, not
  every wanted one
* the videos scanned for a claim are the ones the pass can still choose
  from, not everything the listing held: not a known-dead one, not one an
  earlier pass already gave an episode, and (in the playable passes) not a
  premiere
* a caller with no list at all (`episodes=None`) is matched on the wanted
  episodes alone, and the gate must not call None
"""

from __future__ import annotations

import pytest
from helpers import candidate, episode

import reefarr.runner as runner_mod
from test_probecache import make_runner, youtube_spec
from reefarr.probecache import cache_key

SHOW = "Dilly Dale"


def _e(number, title, season=1):
    return episode(season=season, number=number, title=title, air="2010-01-01",
                   ident=season * 100 + number)


def _claimant(title, number, season=1):
    """A video that prints its own number. resolved, so pass 2 has no probe to spend."""
    return candidate(source="youtube", ident=f"c{season}-{number}", duration=600, resolved=True,
                     title=f'{SHOW} "{title}" (S{season} E{number})')


class _Listing:
    """A source that lists exactly what it was handed."""

    def __init__(self, cands):
        self.name = "youtube"
        self._cands = cands
        self.ytdl_opts = {}

    def enumerate(self, limit):
        return self._cands

    def resolve(self, cand):
        return cand


@pytest.fixture
def rig(tmp_path, monkeypatch):
    """(runner, plan) for one listing, and the list of times episodes() was called."""
    calls = []

    def go(listing, wanted, everything, *, dead=()):
        monkeypatch.setattr(runner_mod, "build", lambda *a, **kw: _Listing(listing))
        runner = make_runner(tmp_path)
        for cand in dead:
            runner.cache.record_failure(cache_key(cand.source, cand.id, {}))

        def episodes():
            calls.append(1)
            return everything

        return runner, runner._plan(youtube_spec(), wanted, SHOW, episodes)

    return go, calls


def test_a_number_only_a_matched_episode_was_waiting_on_costs_no_request(rig):
    """E1 takes its video by exact title in pass 1 and a second video states E1's
    number. E1 is no longer waiting on anything, and E2, the only one left, is
    named by no one: nothing to ask Sonarr about."""
    go, calls = rig
    e1, e2 = _e(1, "Booboos"), _e(2, "Farm")
    exact = candidate(source="youtube", ident="exact", title="Booboos", duration=600, resolved=True)

    _runner, plan = go([exact, _claimant("Sleep", 1)], [e1, e2], [e1, e2])

    assert plan.assignments[e1.id][1] == "title-exact"
    assert e2.id not in plan.assignments
    assert calls == []


def test_a_claimant_the_probe_cache_calls_dead_costs_no_request(rig):
    """The one video that states a wanted number is known-dead, so no pass can
    choose it and there is no claim for the list to be checked against."""
    go, calls = rig
    farm = _e(1, "Farm")
    claimant = _claimant("Sleep", 1)

    _runner, plan = go([claimant], [farm], [farm], dead=[claimant])

    assert plan.assignments == {}
    assert calls == []


def test_a_video_whose_title_is_one_episode_and_number_another_goes_to_neither(rig):
    """One video is E1's exact title and states E2's number. The title passes don't
    give it to E1, since its source says it is another episode
    (matcher._numbered_otherwise), and the numbering pass doesn't give it to E2, since
    its own title names another episode of the series. Evidence that contradicts
    itself takes nothing."""
    go, calls = rig
    e1, e2 = _e(1, "Booboos"), _e(2, "Farm")
    both = candidate(source="youtube", ident="both", title="Booboos", duration=600,
                     resolved=True, numbering=(1, 2))

    _runner, plan = go([both], [e1, e2], [e1, e2])

    assert e1.id not in plan.assignments and e2.id not in plan.assignments


def test_a_premiere_is_scanned_by_its_own_pass_and_not_the_playable_one(rig):
    """The only video that states E2's number is an upcoming premiere. Pass 1b
    can't choose it, so it must not open the gate there; pass 1c can, and opens
    it once. Scanned by both, the list would be asked for twice."""
    go, calls = rig
    e1, e2 = _e(1, "Booboos"), _e(2, "Farm")
    exact = candidate(source="youtube", ident="exact", title="Booboos", duration=600, resolved=True)
    soon = candidate(source="youtube", ident="soon", duration=600, upcoming=True,
                     title=f'{SHOW} "Sleep" (S1 E2)')

    _runner, plan = go([exact, soon], [e1, e2], [e1, e2])

    assert plan.assignments[e1.id][0].id == "exact"
    assert calls == [1]


def test_the_list_is_fetched_when_a_free_video_states_a_waiting_number(rig):
    """The other side of both tests above, so neither passes on a gate that is
    simply never open."""
    go, calls = rig
    farm = _e(1, "Farm")

    _runner, plan = go([_claimant("Sleep", 1)], [farm], [farm])

    assert calls == [1]
    assert plan.assignments[farm.id][1] == "numbering"


def test_a_plan_with_no_episode_list_matches_on_the_wanted_episodes_alone(tmp_path, monkeypatch):
    """`episodes` defaults to None (tests, one-off callers), and the docstring
    says that means matching on the wanted episodes alone: not a crash."""
    farm = _e(1, "Farm")
    monkeypatch.setattr(runner_mod, "build", lambda *a, **kw: _Listing([_claimant("Sleep", 1)]))
    runner = make_runner(tmp_path)

    plan = runner._plan(youtube_spec(), [farm], SHOW)

    cand, strategy = plan.assignments[farm.id]
    assert strategy == "numbering"
    assert cand.id == "c1-1"
