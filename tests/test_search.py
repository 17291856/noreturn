"""The search and the walk back, on a world whose answer is known."""

import asyncio

import pytest

from noreturn.hunt import NotHealthy, hunt, makes_sense, shrink
from noreturn.pin import NotPinned, Search, differences, pin
from noreturn.sim_world import SimWorld
from noreturn.stats import Turn, cutoff, wilson
from noreturn.world import Verdict

ACTS = ("split a|b,c", "join", "slow b 200", "nop")
DWELLS = (500, 1500, 4000)


async def _both(world, **given):
    found = await hunt(world, acts=ACTS, dwells=DWELLS, depth=4, budget=200, workers=1, **given)
    assert found.found is not None
    return found, await pin(world, found.path(found.found), resolution=100, noise=0.1)


def _truth(world):
    """How long after its first fault b took over, in each life the pinned window could belong to."""
    return {line.t - state.first for state in world.kept.values() for line in state.lines}


@pytest.mark.parametrize("seed", range(20))
def test_the_window_holds_a_takeover_and_is_narrow(seed):
    world = SimWorld(seed=seed)
    _, pinned = asyncio.run(_both(world, seed=seed))
    low, high = pinned.window
    assert any(low < t <= high for t in _truth(world))
    assert high - low <= 100
    assert [line.text for line in pinned.lines] == ["I am the leader now"]
    assert ("b.state.role", "follower", "leader") in pinned.changed


@pytest.mark.parametrize("blind", [60, 400, 900])
def test_a_place_that_is_slow_to_wake_a_fork_does_not_widen_the_window(blind):
    right = 0
    for seed in range(20):
        world = SimWorld(seed=seed, blind=blind)
        _, pinned = asyncio.run(_both(world, seed=seed))
        low, high = pinned.window
        # Nothing can be kept while a fork of the start of a step still wakes: only there the window stays that wide.
        assert high - low <= 100 or pinned.last.act is not None
        # A judged fork is healed BLIND after the moment it was made of, and loses its patience at its own time.
        right += any(low - world.jitter <= t - blind <= high + world.jitter for t in _truth(world))
    assert right >= 18, right


@pytest.mark.parametrize("blind", [400, 900])
def test_lives_whose_first_fault_came_at_another_time_are_compared_from_it(blind):
    again = 0
    for seed in range(20):
        world = SimWorld(seed=seed, blind=blind, late=5000)
        _, pinned = asyncio.run(_both(world, seed=seed, keep=2))
        again += len({stop.zero for stop in pinned.stops}) > 1  # The stretch was lived again from before the fault.
        held = [at for stop in pinned.stops for at, broke in stop.healed if not broke]
        lost = [at for stop in pinned.stops for at, broke in stop.healed if broke]
        # The fault came up to five seconds late, but b loses its patience as long after it, give or take the jitter.
        assert max(held) <= min(lost) + world.jitter
    assert again


@pytest.mark.parametrize("seed", range(20))
def test_a_failure_of_two_faults_is_found_and_pinned(seed):
    world = SimWorld(seed=seed, needs_slow=True)
    found, pinned = asyncio.run(_both(world, seed=seed))
    acts = {step.act for step in found.path(found.found)}
    assert {"split a|b,c", "slow b 200"} <= acts
    low, high = pinned.window
    assert any(low < t <= high for t in _truth(world))


def test_most_noisy_timelines_are_still_placed_right():
    right = 0
    for seed in range(100):
        world = SimWorld(seed=seed, flake=0.05, miss=0.05)
        try:
            _, pinned = asyncio.run(_both(world, seed=seed))
        except NotPinned:
            continue
        low, high = pinned.window
        right += any(low < t <= high for t in _truth(world))
    assert right >= 85, right


def test_a_system_that_breaks_by_itself_is_not_hunted():
    with pytest.raises(NotHealthy):
        asyncio.run(hunt(SimWorld(flake=1.0), acts=ACTS, dwells=DWELLS, depth=2, budget=5))


def test_a_system_that_never_breaks_is_said_so():
    world = SimWorld(patience=10**9)
    assert asyncio.run(hunt(world, acts=ACTS, dwells=DWELLS, depth=3, budget=60)).found is None


def test_the_walk_back_asks_few_forks():
    turn, asked = Turn(64, noise=0.1), 0
    while not turn.sure():
        (index,) = turn.ask(1)
        turn.sample(index, index >= 41)
        asked += 1
    assert turn.turn() == 41
    assert asked < 30, asked


def test_wilson():
    assert wilson(0, 0) == (0.0, 1.0)
    low, high = wilson(0, 10)
    assert low == 0 and 0.27 < high < 0.29
    low, high = wilson(5, 10)
    assert 0.23 < low < 0.24 and 0.76 < high < 0.77


def test_differences():
    assert differences({"a": {"x": 1, "y": 2}}, {"a": {"x": 1, "y": 3}, "b": 4}) == [("a.y", 2, 3), ("b", None, 4)]


@pytest.mark.parametrize("seed", range(20))
def test_only_the_faults_that_matter_are_left(seed):
    async def both():
        world = SimWorld(seed=seed, needs_slow=True)
        acts = (*ACTS, "slow c 200", "kill c")
        found = await hunt(world, acts=acts, dwells=DWELLS, depth=6, budget=2000, seed=seed)
        path, _ = await shrink(world, found.path(found.found))
        return [step.act for step in path[1:]]

    acts = asyncio.run(both())
    assert sorted(set(acts) - {"nop"}) == ["slow b 200", "split a|b,c"], acts


def test_acts_that_change_nothing_are_not_tried():
    faults = ["dead n1/redis", "split n1|n2", "slow n2"]
    assert not makes_sense("kill n1", faults)
    assert makes_sense("start n1", faults)
    assert not makes_sense("start n2", faults)
    assert makes_sense("join", faults)
    assert not makes_sense("join", [])
    assert not makes_sense("split n1|n2", faults)
    assert makes_sense("split n2|n1", faults)
    assert not makes_sense("slow n2 200", faults)
    assert not makes_sense("resume n2", faults)
    assert makes_sense("nop", faults)


class _Gone(Exception):
    pass


@pytest.mark.parametrize("dies", [1, 3, 8, 15])
def test_a_search_that_was_stopped_goes_on_where_it_was(dies):
    world = SimWorld(seed=3, blind=60)
    found = asyncio.run(hunt(world, acts=ACTS, dwells=DWELLS, depth=4, budget=200, workers=1, seed=3))
    path, kept, told = found.path(found.found), [], 0

    def note(search):
        nonlocal told
        kept[:] = [search]
        told += 1
        if told == dies:
            raise _Gone

    try:
        pinned = asyncio.run(pin(world, path, resolution=100, note=note))
    except _Gone:
        before = kept[0].forks
        world.forks = 0
        pinned = asyncio.run(pin(world, path, resolution=100, search=kept[0]))
        assert pinned.forks == before + world.forks
    low, high = pinned.window
    assert high - low <= 100
    assert any(low - world.jitter <= t - 60 <= high + world.jitter for t in _truth(world))


def test_the_line_between_held_and_broken_misplaces_the_fewest():
    forks = [(1, False), (2, False), (3, True), (5, False), (9, True), (10, True)]
    assert cutoff(forks) == (5, 9)
    assert cutoff([(1, False), (2, False)]) is None
    assert cutoff([(4, True), (4, False)]) is None


def test_the_two_forks_shown_side_by_side_are_those_beside_the_line_and_not_the_lucky_ones():
    search = Search(stops=[], rounds=[])
    assert search.pair() == (None, None)
    healed = [
        (100, False),
        (200, False),
        (250, True),
        (290, False),
        (300, False),
        (310, True),
        (400, True),
        (500, True),
        (900, False),
    ]
    search.told = [Verdict(t=at, first=0, outcome="broken" if broke else "held") for at, broke in healed]
    held, broke = search.pair()
    assert held and broke
    assert (held.since, broke.since) == (300, 310)
