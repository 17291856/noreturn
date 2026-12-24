"""What noreturn needs of the place its timelines live in. virtax is one such place; the tests bring another."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

Outcome = Literal["held", "broken", "unclear"]


@dataclass(kw_only=True)
class InALife:
    """Something that happened in one life of the system. A stretch that is lived again has its fault at another time of
    its clock, so two lives are only compared by how long after its own first fault each was."""

    t: int = 0
    """When it was, in milliseconds of the system's own life."""
    first: int | None = None
    """When the way's first fault was made, on that life's clock; nothing before there was one. The pin knows it."""

    @property
    def since(self) -> int:
        return 0 if self.first is None else self.t - self.first


@dataclass
class Moment(InALife):
    """A whole system at one instant, kept: a point of the machine it lives in."""

    id: str


@dataclass
class Line:
    t: int
    node: str
    proc: str
    text: str


@dataclass
class Verdict(InALife):
    """T is when the faults were taken back."""

    outcome: Outcome
    why: str = ""
    facts: Any = None
    lines: list[Line] = field(default_factory=list)
    """What a judged fork wrote, from its moment to the end of the check."""


@dataclass
class Look(InALife):
    faults: list[str]
    nodes: dict[str, Any]
    """What each node believes: its `state`, which tells situations apart, and its `facts`, which are only shown."""

    def signature(self) -> str:
        parts = [f"{name}:{_state(said)}" for name, said in sorted(self.nodes.items())]
        return " ".join([*sorted(self.faults), "/", *parts])


def _state(said: Any) -> str:
    if not isinstance(said, dict):
        return str(said)
    state = said.get("state", {})
    return ",".join(f"{key}={state[key]}" for key in sorted(state))


@dataclass
class Film:
    """One run of a fork, with the moments kept along it."""

    moments: list[Moment]
    acts: list[tuple[int, str]]
    verdict: Verdict
    look: Look | None = None
    end: int = 0


@dataclass
class Evidence:
    """What the system was at a moment, and what it wrote up to it."""

    look: Look
    lines: list[Line] = field(default_factory=list)


class World(Protocol):
    @property
    def blind(self) -> int:
        """The milliseconds of a fork's life that pass before anything can be done in it, as far as is known yet."""
        ...

    async def begin(self) -> Moment:
        """The system started, healthy and kept."""
        ...

    async def judge(self, moment: Moment) -> Verdict:
        """A fork of the moment, healed as it comes up, and checked."""
        ...

    async def run(
        self, moment: Moment, act: str | None, dwell: int, keep: int, between: tuple[int, int] | None = None
    ) -> Film:
        """A fork of the moment that does ACT and lives for DWELL milliseconds, with KEEP moments kept on the way, all
        of them BETWEEN two times of it where that is given, and one at its end; then the same fork healed and checked.
        With no act it carries on with what it was doing."""
        ...

    async def look(self, moment: Moment, since: int) -> Evidence:
        """What each node believed at the moment, and what was written after SINCE."""
        ...

    async def forget(self, moment: Moment) -> None: ...
