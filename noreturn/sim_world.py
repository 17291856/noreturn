"""A world in this process, whose turn is known: what the search is tested against."""

from __future__ import annotations

import random
from dataclasses import dataclass, field, replace

from .world import Evidence, Film, Line, Look, Moment, Verdict


@dataclass
class _State:
    t: int
    cut_since: int | None = None
    promoted: bool = False
    slow: bool = False
    faults: tuple[str, ...] = ()
    lines: tuple[Line, ...] = ()
    first: int | None = None


@dataclass
class SimWorld:
    """Three nodes with a leader a. Cut off for `patience` ms (and up to `jitter` more), a loses its place to b, and
    what a acknowledged while it was alone is lost once the cut heals. With `needs_slow` this happens only if b was
    also slow. `flake` is how often a healed fork breaks for no reason."""

    seed: int = 1
    patience: int = 3000
    jitter: int = 60
    flake: float = 0.0
    needs_slow: bool = False
    miss: float = 0.0
    """How often a fork that is lost holds all the same."""
    blind: int = 0
    """The milliseconds that pass in a fork before anything can be done in it."""
    late: int = 0
    """The most milliseconds that pass before the first fault, so two lives have it at other times."""
    kept: dict[str, _State] = field(default_factory=dict)
    forks: int = 0
    count: int = 0

    def __post_init__(self) -> None:
        self.rng = random.Random(self.seed)

    def _limit(self) -> int:
        return self.patience + self.rng.randint(0, self.jitter)

    def _wake(self, moment: Moment, limit: int) -> _State:
        state = self.kept[moment.id]
        return self._live(state, self.blind, limit) if self.blind else state

    def _keep(self, state: _State) -> Moment:
        self.count += 1
        name = f"point-{self.count}"
        self.kept[name] = state
        return Moment(name, t=state.t)

    def _live(self, state: _State, ms: int, limit: int) -> _State:
        """MS more milliseconds; LIMIT is when this life's b loses patience, counted from the cut."""
        t, promoted, lines = state.t + ms, state.promoted, state.lines
        tempted = state.cut_since is not None and not promoted and (state.slow or not self.needs_slow)
        if tempted and state.cut_since is not None and t - state.cut_since >= limit:
            promoted = True
            # A fork whose patience is shorter than the time already gone loses it at once, not in the past.
            when = max(state.t + 1, state.cut_since + limit)
            lines = (*lines, Line(when, "b", "server", "I am the leader now"))
        return _State(t, state.cut_since, promoted, state.slow, state.faults, lines, state.first)

    def _act(self, state: _State, act: str) -> _State:
        cut, slow, faults = state.cut_since, state.slow, state.faults
        if act == "split a|b,c":
            cut, faults = state.t if cut is None else cut, tuple({*faults, act})
        elif act == "join":
            cut, faults = None, tuple(one for one in faults if not one.startswith("split"))
        elif act.startswith("slow"):
            slow, faults = slow or act.startswith("slow b"), tuple({*faults, " ".join(act.split()[:2])})
        elif act.startswith("kill"):
            faults = tuple({*faults, "dead" + act.removeprefix("kill")})
        first = state.t if state.first is None and act != "nop" else state.first
        return _State(state.t, cut, state.promoted, slow, faults, state.lines, first)

    def _heal(self, state: _State) -> Verdict:
        lost = self.rng.random() >= self.miss if state.promoted else self.rng.random() < self.flake
        return Verdict(
            "broken" if lost else "held", "3 acknowledged writes are gone" if lost else "", t=state.t, first=state.first
        )

    async def begin(self) -> Moment:
        return self._keep(_State(1000))

    async def judge(self, moment: Moment) -> Verdict:
        self.forks += 1
        return self._heal(self._wake(moment, self._limit() if self.blind else 0))

    async def run(
        self, moment: Moment, act: str | None, dwell: int, keep: int, between: tuple[int, int] | None = None
    ) -> Film:
        self.forks += 1
        limit = self._limit()
        state = self._wake(moment, limit)
        begun = state.t
        if act is not None:
            if self.late and state.first is None:
                state = replace(state, t=state.t + self.rng.randint(0, self.late))
            begun, state = state.t, self._act(state, act)
        since, until = between or (0, dwell)
        moments, done = [], 0
        for number in range(1, keep + 2):
            due = since + (until - since) * number // (keep + 1) if number <= keep else dwell
            state = self._live(state, due - done, limit)
            done = due
            moments.append(self._keep(state))
        look = Look(sorted(state.faults), self._nodes(state), t=state.t)
        return Film(moments, [(begun, act)] if act else [], self._heal(state), look, state.t)

    @staticmethod
    def _nodes(state: _State) -> dict[str, dict[str, dict[str, str]]]:
        return {
            "a": {"state": {"role": "leader"}},
            "b": {"state": {"role": "leader" if state.promoted else "follower"}},
            "c": {"state": {"role": "follower"}},
        }

    async def look(self, moment: Moment, since: int) -> Evidence:
        state = self.kept[moment.id]
        look = Look(sorted(state.faults), self._nodes(state), t=state.t)
        return Evidence(look, [line for line in state.lines if since < line.t <= state.t])

    async def forget(self, moment: Moment) -> None:
        del self.kept[moment.id]
