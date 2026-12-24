"""Looking for a timeline that breaks the promise.

Every step forks a moment that was already reached, does one more thing wrong to it and lets it live a while. So a
failure that needs four faults costs one short fork for each of them, not a run from the start for each guess. The end
of a step is kept before it is healed and checked, so checking, which may wreck the system, never costs the timeline."""

from __future__ import annotations

import asyncio
import math
import random
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field

from .world import Film, Moment, World


@dataclass
class Step:
    """One fork the hunt made."""

    id: int
    parent: int | None
    act: str | None
    dwell: int
    start: Moment | None
    film: Film
    depth: int
    signature: str
    tried: set[str] = field(default_factory=set)
    children: int = 0

    @property
    def end(self) -> Moment:
        return self.film.moments[-1]


@dataclass
class Hunt:
    steps: list[Step]
    found: Step | None
    seen: Counter[str]

    def path(self, step: Step) -> list[Step]:
        """The steps that led to this one, the root first."""
        way = [step]
        while way[-1].parent is not None:
            way.append(self.steps[way[-1].parent])
        return way[::-1]


class NotHealthy(Exception):
    """The system breaks its promise with nothing wrong done to it: there is nothing to hunt yet."""


def makes_sense(act: str, faults: list[str]) -> bool:
    """Whether ACT would change anything where FAULTS stand: nothing to join, start or resume is a fork for nothing."""
    verb, _, what = act.partition(" ")
    stands = [(one.partition(" ")[0], one.partition(" ")[2]) for one in faults]

    def about(kind: str) -> list[str]:
        return [name for said, name in stands if said == kind and (name == what or name.startswith(what + "/"))]

    match verb:
        case "join":
            return any(said == "split" for said, _ in stands)
        case "split":
            return ("split", what) not in stands
        case "start":
            return bool(about("dead"))
        case "resume":
            return bool(about("paused"))
        case "kill":
            return not about("dead")
        case "pause":
            return not about("dead") and not about("paused")
        case "slow":
            return ("slow", what.partition(" ")[0]) not in stands
    return True


async def hunt(
    world: World,
    *,
    acts: tuple[str, ...],
    dwells: tuple[int, ...],
    depth: int,
    budget: int,
    workers: int = 1,
    keep: int = 6,
    seed: int = 1,
    say: Callable[[str], None] = lambda _: None,
) -> Hunt:
    rng = random.Random(seed)
    root = await world.begin()
    for _ in range(3):  # One bad fork is chance, and what chance does, the walk back allows for.
        healthy = await world.judge(root)
        if healthy.outcome == "held":
            break
    else:
        raise NotHealthy(f"with no fault at all the check says {healthy.outcome}: {healthy.why}")
    first = await world.look(root, root.t)
    steps = [Step(0, None, None, 0, None, Film([root], [], healthy, first.look, root.t), 0, first.look.signature())]
    seen: Counter[str] = Counter({steps[0].signature: 1})
    result = Hunt(steps, None, seen)
    left = budget

    def choose() -> tuple[Step, str, int] | None:
        """A moment to go on from: rare situations first, then those gone on from least."""
        open_ = [
            (step, [act for act in acts if act not in step.tried and makes_sense(act, step.film.look.faults)])
            for step in steps
            if step.depth < depth and step.film.verdict.outcome == "held" and step.film.look is not None
        ]
        open_ = [(step, untried) for step, untried in open_ if untried]
        if not open_:
            return None
        weights = [1 / math.sqrt(seen[step.signature]) / (1 + step.children) for step, _ in open_]
        step, untried = rng.choices(open_, weights)[0]
        act = rng.choice(untried)
        step.tried.add(act)
        step.children += 1
        return step, act, rng.choice(dwells)

    async def work() -> None:
        nonlocal left
        while left > 0 and result.found is None:
            left -= 1
            chosen = choose()
            if chosen is None:
                return
            parent, act, dwell = chosen
            film = await world.run(parent.end, act, dwell, keep)
            signature = film.look.signature() if film.look else ""
            step = Step(len(steps), parent.id, act, dwell, parent.end, film, parent.depth + 1, signature)
            steps.append(step)
            seen[signature] += 1
            say(
                f"{step.id:>4}  from {parent.id:<4} {act:<16} {dwell:>6} ms  {film.verdict.outcome}  {film.verdict.why}"
            )
            if film.verdict.outcome == "broken" and result.found is None:
                again = await asyncio.gather(world.judge(step.end), world.judge(step.end))
                broke = sum(one.outcome == "broken" for one in again)
                say(f"      healed and checked twice more from its end: broken {broke} of 2")
                if broke and result.found is None:
                    result.found = step

    async with asyncio.TaskGroup() as group:
        for _ in range(workers):
            group.create_task(work())
    return result


async def shrink(
    world: World, path: list[Step], *, keep: int = 6, say: Callable[[str], None] = lambda _: None
) -> tuple[list[Step], int]:
    """The way with every step left out that the failure does not need, and how many forks that took. A step's faults
    are tried without first; where only its time was needed, the step stays and does nothing."""
    forks = 0
    index = len(path) - 1
    while index >= 1:
        step = path[index]
        rest = [(one.act or "nop", one.dwell) for one in path[index + 1 :]]
        plans = [rest] if rest else []
        if step.act != "nop":
            plans.append([("nop", step.dwell), *rest])
        for plan in plans:
            again, took = await _follow(world, path[:index], plan, keep)
            forks += took
            if again is not None:
                say(f"      not needed: {step.act} ({len(path) - 1} steps to {len(again) - 1})")
                path = again
                break
        index = min(index - 1, len(path) - 1)
    return path, forks


async def _follow(
    world: World, start: list[Step], plan: list[tuple[str, int]], keep: int
) -> tuple[list[Step] | None, int]:
    path = list(start)
    for took, (act, dwell) in enumerate(plan, 1):
        before = path[-1]
        film = await world.run(before.end, act, dwell, keep)
        signature = film.look.signature() if film.look else ""
        path.append(Step(before.id + 1, before.id, act, dwell, before.end, film, before.depth + 1, signature))
        if film.verdict.outcome == "broken":
            return path, took  # Broken before the plan ended: what is left of it is not needed either.
    return None, len(plan)
