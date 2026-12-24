"""The `noreturn` command."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime
import json
import os
import secrets
import sys
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import virtax

from . import __version__
from .hunt import NotHealthy, Step, hunt, shrink
from .pin import NotPinned, Search, pin
from .report import write
from .scenario import BadScenario, Scenario, load
from .store import Run, read
from .virtax_world import AGENT, Trouble, VirtaxWorld
from .world import Film, Moment

BUILT = Path(__file__).resolve().parent.parent / "build" / "nr-agent"


def main(argv: list[str] | None = None) -> int:
    given = _parser().parse_args(argv)
    try:
        done: int = asyncio.run(given.do(given))
        return done
    except (BadScenario, NotHealthy, NotPinned, Trouble, _Wrong) as error:
        print(f"noreturn: {error}", file=sys.stderr)
        return 1
    except virtax.VirtaxError as error:
        print(f"noreturn: virtax says {type(error).__name__}: {error}", file=sys.stderr)
        return 1


class _Wrong(Exception):
    """The command line asks for something that is not there."""


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="noreturn",
        description="Finds a failure in a distributed system, then the moment after which it could not be prevented.",
        epilog="VIRTAX_API and VIRTAX_API_KEY say which cluster, as for vx.",
    )
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--runs", type=Path, default=Path("runs"), help="where runs are kept (default: %(default)s)")
    orders = parser.add_subparsers(required=True, metavar="COMMAND")

    find = orders.add_parser("hunt", help="look for a broken promise, shorten the way to it, and pin its moment")
    find.set_defaults(do=_hunt)
    find.add_argument("scenario", type=Path)
    find.add_argument("--budget", type=int, default=60, help="how many forks the hunt may take (default: %(default)s)")
    find.add_argument("--seed", type=int, default=1)
    find.add_argument("--workers", type=int, help="forks at once (default: what the scenario allows)")
    find.add_argument("--env", action="append", default=[], metavar="NAME=VALUE", help="for every process inside")
    find.add_argument(
        "--steps", metavar="'ACT @MS; ...'", help="no search: these steps, as 'split n1|n2,n3 @8000; join @500'"
    )
    find.add_argument("--no-pin", action="store_true", help="stop once the way is short")
    _how_fine(find)
    find.add_argument("--note", default="", help="a line on where this ran, for the report")

    again = orders.add_parser("pin", help="pin the moment of a run that was found, again or more finely")
    again.set_defaults(do=_pin)
    again.add_argument("run")
    _how_fine(again)

    more = orders.add_parser(
        "again", help="live the run's way again, from its healthy start, to see how often it breaks"
    )
    more.set_defaults(do=_again)
    more.add_argument("run")
    more.add_argument("--times", type=int, default=4, help="how many lives (default: %(default)s)")

    visit = orders.add_parser("enter", help="a machine from a moment of the run, to walk around in")
    visit.set_defaults(do=_enter)
    visit.add_argument("run")
    visit.add_argument(
        "--at", default="last", help="last (savable), first (lost), root, or a point's id (default: %(default)s)"
    )

    page = orders.add_parser("report", help="write the run's page again")
    page.set_defaults(do=_report)
    page.add_argument("run")

    away = orders.add_parser("clean", help="remove everything the run left on the cluster")
    away.set_defaults(do=_clean)
    away.add_argument("run")
    return parser


def _how_fine(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--resolution", type=int, default=100, metavar="MS", help="how narrow (default: %(default)s)")
    parser.add_argument("--sure", type=float, default=0.99, help="how sure of each round (default: %(default)s)")
    parser.add_argument("--forks", type=int, default=40, help="the most one round may take (default: %(default)s)")
    parser.add_argument("--rounds", type=int, default=6)
    parser.add_argument("--keep", type=int, default=6, help="moments kept along a fork (default: %(default)s)")


def _steps(told: str) -> list[tuple[str, int]]:
    steps = []
    for one in told.split(";"):
        act, at, dwell = one.strip().rpartition("@")
        if not at or not act.strip() or not dwell.strip().isdigit():
            raise _Wrong(f"a step is 'ACT @MILLISECONDS', not {one.strip()!r}")
        steps.append((act.strip(), int(dwell)))
    return steps


def _say() -> Callable[[str], None]:
    began = time.monotonic()

    def say(text: str) -> None:
        print(f"{time.monotonic() - began:8.1f}  {text}", flush=True)

    return say


@contextlib.asynccontextmanager
async def _cluster() -> AsyncIterator[virtax.AsyncClient]:
    where = os.environ.get("VIRTAX_API", "127.0.0.1")
    async with virtax.AsyncClient(where, proof=os.environ.get("VIRTAX_API_KEY", "")) as client:
        yield client


def _world(
    runs: Path, client: virtax.AsyncClient, scenario: Scenario, run: Run, say: Callable[[str], None]
) -> VirtaxWorld:
    if not BUILT.is_file():
        raise _Wrong(f"{BUILT} is not there; `make` builds it")
    world = VirtaxWorld(client, scenario, BUILT, run=run.id, say=say)
    world.costs = run.costs or world.costs
    world.journals = runs / run.id / "forks"
    world.lag, world.lost = run.lag, run.lost
    run.costs = world.costs
    return world


async def _hunt(given: argparse.Namespace) -> int:
    scenario = load(given.scenario, tuple(given.env))
    run = Run(
        id=secrets.token_hex(3),
        scenario=str(given.scenario),
        name=scenario.name,
        promise=scenario.promise,
        image=scenario.image,
        nodes=[node["name"] for node in scenario.nodes],
        began=datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
        seed=given.seed,
        note=given.note,
        env=list(scenario.env),
    )
    say, workers = _say(), given.workers or scenario.forks
    say(f"run {run.id}: {scenario.promise}")
    run.save(given.runs)  # So that `clean` finds what a hunt that is cut short leaves behind.
    async with _cluster() as client:
        world = _world(given.runs, client, scenario, run, say)
        began = time.monotonic()
        if given.steps:
            run.steps = await _walk(world, _steps(given.steps), given.keep, say)
            run.found = len(run.steps) - 1 if run.steps[-1].film.verdict.outcome == "broken" else None
            run.path = run.steps if run.found is not None else []
        else:
            seen = await hunt(
                world,
                acts=scenario.acts,
                dwells=scenario.dwell_ms,
                depth=scenario.depth,
                budget=given.budget,
                workers=workers,
                keep=given.keep,
                seed=given.seed,
                say=say,
            )
            run.steps = seen.steps
            if seen.found is not None:
                run.found, run.path = seen.found.id, seen.path(seen.found)
        run.took["hunt"] = time.monotonic() - began
        run.save(given.runs)
        if run.found is None:
            say(f"the promise held in all {len(run.steps) - 1} forks")
            _written(given.runs, run)
            return 0
        if len(run.path) > 2:
            began = time.monotonic()
            say("leaving out what the failure does not need")
            run.path, run.shrink_forks = await shrink(world, run.path, keep=given.keep, say=say)
            run.took["shrink"] = time.monotonic() - began
        say("the way to it: " + ", then ".join(f"{one.act} for {one.dwell} ms" for one in run.path[1:]))
        run.save(given.runs)
        if not given.no_pin:
            await _narrow(world, run, given, workers, say)
        _written(given.runs, run)
    return 0


async def _walk(world: VirtaxWorld, plan: list[tuple[str, int]], keep: int, say: Callable[[str], None]) -> list[Step]:
    """The steps the caller gave, in place of a hunt."""
    root = await world.begin()
    healthy = await world.judge(root)
    if healthy.outcome != "held":
        raise NotHealthy(f"with no fault at all the check says {healthy.outcome}: {healthy.why}")
    first = await world.look(root, root.t)
    steps = [Step(0, None, None, 0, None, Film([root], [], healthy, first.look, root.t), 0, first.look.signature())]
    for act, dwell in plan:
        before = steps[-1]
        film = await world.run(before.end, act, dwell, keep)
        signature = film.look.signature() if film.look else ""
        steps.append(Step(before.id + 1, before.id, act, dwell, before.end, film, before.depth + 1, signature))
        say(f"{act} for {dwell} ms: {film.verdict.outcome}  {film.verdict.why}")
        if film.verdict.outcome == "broken":
            break
    return steps


async def _narrow(
    world: VirtaxWorld, run: Run, given: argparse.Namespace, workers: int, say: Callable[[str], None]
) -> None:
    began, before = time.monotonic(), run.took.get("pin", 0)

    def note(search: Search) -> None:
        run.search = search
        run.took["pin"] = before + time.monotonic() - began
        run.save(given.runs)

    if run.search is not None:
        say(f"going on from the {run.search.forks} forks this run has taken")
    run.pinned = await pin(
        world,
        run.path,
        resolution=given.resolution,
        enough=given.sure,
        most=given.forks,
        rounds=given.rounds,
        keep=given.keep,
        workers=workers,
        search=run.search,
        note=note,
        say=say,
    )
    run.took["pin"] = before + time.monotonic() - began
    low, high = run.pinned.window
    sure = min(run.pinned.sure, 0.999)
    say(f"the point of no return is between {low} and {high} ms, by {run.pinned.forks} forks, {sure:.1%} sure")


def _written(runs: Path, run: Run) -> None:
    home = run.save(runs)
    write(run, home / "report.html")
    print(f"\nreport     {home / 'report.html'}")
    if run.pinned:
        print(f"walk in    noreturn enter {run.id}")
    print(f"tidy up    noreturn clean {run.id}")


def _found(given: argparse.Namespace) -> Run:
    home = given.runs / given.run
    if not (home / "run.json").is_file():
        there = ", ".join(sorted(one.parent.name for one in given.runs.glob("*/run.json"))) or "none"
        raise _Wrong(f"there is no run {given.run} under {given.runs}; there are: {there}")
    return read(home)


async def _pin(given: argparse.Namespace) -> int:
    run, say = _found(given), _say()
    if not run.path:
        raise _Wrong(f"run {run.id} found nothing to pin")
    scenario = load(Path(run.scenario), tuple(run.env))
    async with _cluster() as client:
        await _narrow(_world(given.runs, client, scenario, run, say), run, given, scenario.forks, say)
    _written(given.runs, run)
    return 0


async def _again(given: argparse.Namespace) -> int:
    run, say = _found(given), _say()
    way = (run.path or run.steps)[1:]
    if not way:
        raise _Wrong(f"run {run.id} did nothing that could be done again")
    scenario = load(Path(run.scenario), tuple(run.env))
    async with _cluster() as client:
        world = _world(given.runs, client, scenario, run, say)

        async def live() -> None:
            moment = run.steps[0].end
            for step in way:
                film = await world.run(moment, step.act, step.dwell, 0)
                moment = film.moments[-1]
                if film.verdict.outcome == "broken":
                    break
            run.lives.append(film.verdict)
            run.save(given.runs)
            say(f"{film.verdict.outcome}  {film.verdict.why}  {json.dumps(film.verdict.facts)}")

        await asyncio.gather(*(live() for _ in range(given.times)))
    broke = sum(one.outcome == "broken" for one in run.lives)
    say(f"the promise was broken in {broke} of {len(run.lives)} lives")
    _written(given.runs, run)
    return 0


async def _enter(given: argparse.Namespace) -> int:
    run = _found(given)
    if given.at in ("last", "first"):
        if run.pinned is None:
            raise _Wrong(f"run {run.id} has no pinned moment; --at root or a point's id still works")
        moment = (run.pinned.last if given.at == "last" else run.pinned.first).moment
    elif given.at == "root":
        moment = run.steps[0].end
    else:
        moment = Moment(id=given.at, t=0)
    scenario = load(Path(run.scenario), tuple(run.env))
    async with _cluster() as client:
        machine = await _world(given.runs, client, scenario, run, print).enter(moment)
    print(f"the system as it was at {moment.t} ms, and going on from there: {machine}\n")
    print(f"  vx machine exec {machine} -- {AGENT} ctl probe          what each node believes now")
    for node in run.nodes:
        print(f"  vx machine exec {machine} -it -- {AGENT} in {node} sh    a shell on {node}")
    print(f"  vx machine exec {machine} -- {AGENT} ctl journal        what every process wrote")
    print(f"\nnoreturn clean {run.id} removes it with the rest")
    return 0


async def _report(given: argparse.Namespace) -> int:
    run = _found(given)
    page = given.runs / run.id / "report.html"
    write(run, page)
    print(page)
    return 0


async def _clean(given: argparse.Namespace) -> int:
    run = _found(given)
    scenario = load(Path(run.scenario), tuple(run.env))
    async with _cluster() as client:
        machines, points = await _world(given.runs, client, scenario, run, print).clean()
    print(f"removed {machines} machines and {points} points")
    return 0
