"""Finding, in a timeline that broke, the moment after which healing no longer helped."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .hunt import Step
from .stats import Turn, cutoff
from .world import Evidence, InALife, Line, Moment, Verdict, World


@dataclass
class Stop:
    """A moment of the timeline, and what its healed forks came to."""

    moment: Moment
    act: str | None
    """What is still to be done to go on from here; none when the fork carries on by itself."""
    left: int
    """How long the timeline went on from here."""
    round: int
    broken: int = 0
    held: int = 0
    low: float = 0.0
    high: float = 1.0
    began: int | None = None
    """When the act was begun, where there is one: the time in the life that follows is counted from here."""
    zero: int = 0
    """When the way's first fault was made, on that clock: a stretch lived again has its own."""
    healed: list[tuple[int, bool]] = field(default_factory=list)
    """Each of its forks: how long after the first fault its faults were really taken back, and whether the promise was
    broken all the same."""

    def places(self, one: InALife) -> None:
        """Says of something that came from this moment where on the way it was; before the first fault, nowhere."""
        one.first = None if self.moment.t < self.zero else self.zero

    @property
    def share(self) -> float:
        of = self.broken + self.held
        return self.broken / of if of else 0.5


@dataclass
class Pinned:
    stops: list[Stop]
    """Every moment that was sampled, in the order of each round."""
    last: Stop
    """The last moment from which healing still saved the promise."""
    first: Stop
    """The first from which it did not."""
    sure: float
    forks: int
    before: Evidence | None = None
    after: Evidence | None = None
    changed: list[tuple[str, Any, Any]] = field(default_factory=list)
    lines: list[Line] = field(default_factory=list)
    lost: Verdict | None = None
    saved: Verdict | None = None

    @property
    def window(self) -> tuple[int, int]:
        return (self.last.moment.since, self.first.moment.since)


class NotPinned(Exception):
    """The failure cannot be placed between two moments with what there is."""


@dataclass
class Search:
    """How far the search has come. It is written down after every few forks, so a search whose computer or cluster went
    away goes on from there: the points it needs are still kept."""

    stops: list[Stop]
    rounds: list[list[int]]
    """The moments of each round, in order, as places in STOPS: a round's first may be from an earlier one."""
    best: tuple[int, int, float] | None = None
    """The narrowest turn found: its round, its place among that round's moments, and how sure it was."""
    forks: int = 0
    wasted: int = 0
    """Rounds since the turn last became narrower."""
    told: list[Verdict] = field(default_factory=list)
    """What each fork came to, with what it wrote."""

    def learn(self, stop: Stop, verdict: Verdict) -> None:
        broke = verdict.outcome == "broken"
        stop.places(verdict)
        stop.healed.append((verdict.since, broke))
        self.told.append(verdict)

    def pair(self) -> tuple[Verdict | None, Verdict | None]:
        """The two forks on either side of the line that parts the healings best: the last that held before it and the
        first that broke after it. A fork that came out otherwise, far from the line, is luck and tells less."""
        line = cutoff([(one.since, one.outcome == "broken") for one in self.told])
        if line is None:
            return None, None
        low, high = line
        held = [one for one in self.told if one.outcome == "held" and one.since <= low]
        broke = [one for one in self.told if one.outcome == "broken" and one.since >= high]
        return max(held, key=lambda one: one.since, default=None), min(broke, key=lambda one: one.since, default=None)

    def add(self, stops: list[Stop]) -> None:
        for stop in stops:
            if not any(stop is one for one in self.stops):
                stop.round = len(self.rounds)
                self.stops.append(stop)
        self.rounds.append([next(at for at, one in enumerate(self.stops) if one is stop) for stop in stops])

    def round(self, number: int) -> list[Stop]:
        return [self.stops[at] for at in self.rounds[number]]

    def turn(self) -> _Between:
        assert self.best is not None
        number, at, sure = self.best
        return _Between(self.round(number), at, sure)


async def pin(
    world: World,
    path: list[Step],
    *,
    resolution: int = 100,
    enough: float = 0.99,
    most: int = 40,
    rounds: int = 6,
    keep: int = 6,
    workers: int = 1,
    noise: float = 0.1,
    search: Search | None = None,
    note: Callable[[Search], None] = lambda _: None,
    say: Callable[[str], None] = lambda _: None,
) -> Pinned:
    """PATH is the hunt's way to the step that broke. MOST is how many forks one round may take. SEARCH is an earlier
    search along that way, to go on with."""
    if search is None:
        search = Search([], [])
        search.add(_along(path))
    search.wasted = 0
    for left in reversed(range(rounds)):
        number = len(search.rounds) - 1
        stops = search.round(number)
        turn = await _where(world, search, stops, enough, most, workers, noise, note, say)
        at = turn.turn()
        if search.best is None and at == 0:
            raise NotPinned("the timeline was lost before the first moment that was kept")
        if search.best is None and at == len(stops):
            raise NotPinned("healing saved every moment: the failure does not come back often enough to be placed")
        search.wasted += 1
        if 0 < at < len(stops):
            found = _Between(stops, at, turn.belief[at])
            say(
                f"round {number + 1}: healed {found.last.moment.since} ms after the first fault it held, "
                f"after {found.first.moment.since} ms it broke ({found.width} ms)"
            )
            if search.best is None or found.width < search.turn().width:
                search.best, search.wasted = (number, at, found.sure), 0
        note(search)
        if search.turn().width <= resolution or left == 0 or search.wasted == 2:
            break
        closer = await _closer(world, search, keep, note, say)
        if closer is None:
            say("no finer replay of that stretch broke again, so it stays this wide")
            break
        search.add(closer)
        note(search)
    best = search.turn()
    saved, lost = search.pair()
    pinned = Pinned(search.stops, best.last, best.first, best.sure, search.forks, lost=lost, saved=saved)
    await _explain(world, pinned)
    return pinned


@dataclass
class _Between:
    """The turn, between two neighbours among the moments of one round."""

    stops: list[Stop]
    at: int
    sure: float

    @property
    def last(self) -> Stop:
        return self.stops[self.at - 1]

    @property
    def first(self) -> Stop:
        return self.stops[self.at]

    @property
    def width(self) -> int:
        return self.first.moment.t - self.last.moment.t


def _along(path: list[Step]) -> list[Stop]:
    """The moments of the way that broke, from the start of its last step back to the first."""
    stops: list[Stop] = []
    acts = [one for step in path[1:] for one in step.film.acts]
    zero = next((at for at, act in acts if act != "nop"), acts[0][0])
    for step in path[1:]:
        assert step.start is not None
        end = step.end.t
        stops.append(Stop(step.start, step.act, step.dwell, 0, began=step.end.t - step.dwell))
        # The last moment kept is where the next step starts, and is added with that step's act.
        inner = step.film.moments if step is path[-1] else step.film.moments[:-1]
        stops += [Stop(moment, None, max(0, end - moment.t), 0) for moment in inner]
    for stop in stops:
        _placed(stop, zero)
    return stops


def _placed(stop: Stop, zero: int) -> Stop:
    stop.zero = zero
    stop.places(stop.moment)
    return stop


async def _where(
    world: World,
    search: Search,
    stops: list[Stop],
    enough: float,
    most: int,
    workers: int,
    noise: float,
    note: Callable[[Search], None],
    say: Callable[[str], None],
) -> Turn:
    turn = Turn(len(stops), noise=noise, broken=[one.broken for one in stops], held=[one.held for one in stops])
    for index, stop in enumerate(stops):  # What was learned of a moment before still counts.
        for broke, times in ((True, stop.broken), (False, stop.held)):
            for _ in range(times):
                turn.sample(index, broke)
                (turn.broken if broke else turn.held)[index] -= 1
    took = 0
    while took < most and not turn.sure(enough):
        asked = turn.ask(min(workers, most - took))
        said = await asyncio.gather(*(world.judge(stops[index].moment) for index in asked))
        took += len(said)
        search.forks += len(said)
        for index, verdict in zip(asked, said, strict=True):
            if verdict.outcome == "unclear":
                continue
            stop = stops[index]
            turn.sample(index, verdict.outcome == "broken")
            search.learn(stop, verdict)
            stop.broken, of, stop.low, stop.high = turn.share(index)
            stop.held = of - stop.broken
        note(search)
        say(f"      {took:>3} forks, the turn is moment {turn.turn()} of {len(stops)} ({turn.belief[turn.turn()]:.0%})")
    return turn


async def _closer(
    world: World,
    search: Search,
    keep: int,
    note: Callable[[Search], None],
    say: Callable[[str], None],
    tries: int = 4,
) -> list[Stop] | None:
    """The stretch of the turn lived again, with moments kept closer together."""
    start, between, dwell = _again_from(search.turn(), world.blind)
    for number in range(1, tries + 1):
        film = await world.run(start.moment, start.act, dwell, keep, between)
        search.forks += 1
        note(search)
        if film.verdict.outcome == "broken":
            end = film.moments[-1].t
            # If the way's first fault was made again, it was at another time of this life's clock.
            zero = film.acts[0][0] if film.acts and start.moment.t < start.zero else start.zero
            return [start, *(_placed(Stop(moment, None, max(0, end - moment.t), 0), zero) for moment in film.moments)]
        say(f"      replay {number} of the stretch {film.verdict.outcome}")
    return None


def _again_from(turn: _Between, blind: int) -> tuple[Stop, tuple[int, int], int]:
    """Where to live the stretch again from, between which times of that life to keep moments, and how long to live.

    A fork's first BLIND milliseconds pass before anything can be done in it. When the stretch is not much longer than
    that, a replay from the start of the stretch would sleep through it, so the replay starts at an earlier moment. And
    a judged fork is healed that much after its moment, so the replay has to live that much past the last one it keeps.
    """
    last, width = turn.last, turn.width
    # A second life is not the first one's twin: it is given half as long again to come to the same end.
    start, since, until = last, 0, max(1, min(last.left, width + width // 2))
    if last.act is None and width <= 4 * blind:
        for stop in reversed(turn.stops[: turn.at - 1]):
            begins = stop.moment.t + blind if stop.began is None else stop.began
            if begins <= last.moment.t - width // 4:
                start = stop
                since, until = last.moment.t - width // 4 - begins, turn.first.moment.t + width // 2 - begins
                break
            if stop.act is not None:
                break  # Before this one the system had other faults.
    return start, (since, until), until + blind


async def _explain(world: World, pinned: Pinned) -> None:
    """What the system believed on either side, and what it wrote in between."""
    since = pinned.last.moment.t
    pinned.before = await world.look(pinned.last.moment, since)
    pinned.after = await world.look(pinned.first.moment, since)
    pinned.last.places(pinned.before.look)
    pinned.first.places(pinned.after.look)
    pinned.changed = differences(pinned.before.look.nodes, pinned.after.look.nodes)
    pinned.lines = pinned.after.lines


def differences(before: Any, after: Any, where: str = "") -> list[tuple[str, Any, Any]]:
    """Each thing that is not the same in the two, by its path."""
    if isinstance(before, dict) and isinstance(after, dict):
        found = []
        for key in sorted({*before, *after}):
            found += differences(before.get(key), after.get(key), f"{where}.{key}" if where else str(key))
        return found
    return [] if before == after else [(where, before, after)]
