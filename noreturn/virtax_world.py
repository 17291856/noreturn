"""Timelines on a virtax cluster.

The whole system under test lives in one machine, so one point is one instant of all of it: every node's memory, the
sockets between them with what is in flight, and the disks. A fork is a machine from the point with a copy of its boot
disk. What a fork is to do is in its name: virtax's init gives a machine from a point its new name as its host name, the
agent inside sees that within milliseconds of the fork's first instruction, and starts. No call from here is part of
the experiment, so how slow this side is does not blur when the faults were taken back."""

from __future__ import annotations

import asyncio
import json
import secrets
import statistics
import time
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from functools import wraps
from pathlib import Path
from typing import Any

import virtax

from .scenario import Scenario
from .world import Evidence, Film, Line, Look, Moment, Verdict

AGENT = "/nr/nr-agent"
SOCKET = "/run/nr-agent.sock"
LABEL = "noreturn"


class Trouble(Exception):
    """The machine or the cluster did not do what the experiment needs: not a finding about the system under test."""


def _again[**P, T](ask: Callable[P, Coroutine[Any, Any, T]]) -> Callable[P, Coroutine[Any, Any, T]]:
    """A fork that was lost to the machine or the cluster says nothing of the system, so another is made in its place,
    and how many were lost is kept for the report."""

    @wraps(ask)
    async def asked(*args: P.args, **kwargs: P.kwargs) -> T:
        world: Any = args[0]
        for left in reversed(range(3)):
            try:
                return await ask(*args, **kwargs)
            except (Trouble, TimeoutError, virtax.VirtaxError) as error:
                world.lost.append(f"{ask.__name__}: {error}")
                world.say(f"      a fork was lost, and says nothing: {error}")
                if left == 0:
                    raise
        raise AssertionError

    return asked


class VirtaxWorld:
    def __init__(
        self,
        client: virtax.AsyncClient,
        scenario: Scenario,
        agent: Path,
        *,
        run: str | None = None,
        say: Callable[[str], None] = lambda _: None,
    ) -> None:
        self.client = client
        self.scenario = scenario
        self.agent = agent
        self.run_id = run or secrets.token_hex(3)
        self.say = say
        self.journals: Path | None = None
        """Where to keep what was written in each fork that was judged."""
        self._room = asyncio.Semaphore(scenario.forks)
        self._count = 0
        self.costs: dict[str, list[float]] = {"capture": [], "ready": [], "fork": []}
        """Seconds each took, as seen from here."""
        self.lag: list[int] = []
        """Milliseconds of the system's own life between a point and its fork taking the faults back."""
        self.lost: list[str] = []

    # What the experiment asks of a world.

    @property
    def blind(self) -> int:
        return round(statistics.median(self.lag)) if self.lag else 0

    @_again
    async def begin(self) -> Moment:
        disk = await self._disk()
        self.say(f"starting {self.scenario.image} with {len(self.scenario.nodes)} nodes inside one machine")
        arrival = await self.client.machine.create(
            disk,
            cpus=self.scenario.cpus,
            memory=self.scenario.memory_mib * virtax.MiB,
            # An empty list of arguments counts as none said, and the image's own would follow; a shell drops them.
            command=["/bin/sh", "-c", "exec sleep 2147483647"],
            name=f"nr-{self.run_id}-first",
            labels=self._labels("machine"),
            wait=True,
        )
        machine = self._arrived(arrival)
        try:
            await self.client.fs.write(machine, AGENT, self.agent.read_bytes(), mode=0o755)
            for inside, here in self.scenario.files.items():
                await self.client.fs.write(machine, inside, here.read_bytes(), mode=0o755)
            await self.client.fs.write(machine, "/nr/system.json", self.scenario.system().encode())
            await self._serve(machine)
            self.say("waiting until the system says it is whole")
            whole = await self._ctl(machine, op="ready", wait_ms=self.scenario.ready_ms + 60_000)
            if whole["outcome"] != "held":
                raise Trouble(f"the system did not come up whole: {whole['why']}")
            await asyncio.sleep(self.scenario.warm_ms / 1000)
            moment = await self._capture(machine, "root", ready=True)
        finally:
            await self._remove(machine)
        return moment

    @_again
    async def judge(self, moment: Moment) -> Verdict:
        async with self._fork(moment, "judge") as machine:
            verdict = await self._verdict(machine)
            self.lag.append(verdict.t - moment.t)
            verdict.lines = await self._journal(machine, moment.t)
            self._file(f"{moment.id}-{verdict.t}-{verdict.outcome}", verdict.lines)
            return verdict

    @_again
    async def run(
        self, moment: Moment, act: str | None, dwell: int, keep: int, between: tuple[int, int] | None = None
    ) -> Film:
        async with self._fork(moment, "play") as machine:
            came = await self._ctl(machine, op="status")
            began = max(came["woke"], moment.t)
            if act is not None:
                steps = [{"at": 0, "act": act}]
                begun = await self._ctl(machine, op="play", id=secrets.token_hex(4), steps=steps, for_ms=dwell)
                began = begun["began"]
            since, until = between or (0, dwell)
            kept: list[asyncio.Task[Moment]] = []
            for number in range(1, keep + 1):
                due = began + since + (until - since) * number // (keep + 1)
                now = (await self._ctl(machine, op="at", until=due, wait_ms=dwell))["now"]
                if now >= began + dwell:
                    break  # This side is slower than the moments are close: fewer are kept, none is made up.
                kept.append(await self._capture_soon(machine, f"at {due}"))
            if act is not None:
                script = await self._ctl(machine, op="played", wait_ms=dwell + 60_000)
                if not script["done"]:
                    raise Trouble("the script did not end")
                acts = [(one["at"], one["act"]) for one in script["acts"]]
            else:
                await self._ctl(machine, op="at", until=began + dwell, wait_ms=dwell)
                acts = []
            failed = [text for _, text in acts if "(failed: " in text]
            if failed:
                raise Trouble(failed[0])
            last = await self._capture_soon(machine, "end")
            nodes = await self._ctl(machine, op="probe")
            state = await self._ctl(machine, op="status")
            look = Look(t=state["now"], faults=state["faults"], nodes=nodes)
            await self._ctl(machine, op="judge")
            verdict = await self._verdict(machine)
            self._file(f"{moment.id}-{verdict.t}-{verdict.outcome}-film", await self._journal(machine, moment.t))
            # A point is lost if its machine goes before the point is in the pool.
            moments = [*await asyncio.gather(*kept), await last]
            return Film(moments=moments, acts=acts, verdict=verdict, look=look, end=moments[-1].t)

    @_again
    async def look(self, moment: Moment, since: int) -> Evidence:
        async with self._fork(moment, "look") as machine:
            for _ in range(200):
                state = await self._ctl(machine, op="status")
                if state["seen"] is not None:
                    break
                await asyncio.sleep(0.05)
            else:
                raise Trouble("the nodes were not heard as the fork came up")
            return Evidence(
                look=Look(t=state["saw"], faults=state["faults"], nodes=state["seen"]),
                lines=await self._journal(machine, since, state["saw"]),
            )

    async def _journal(self, machine: str, after: int, until: int = 0) -> list[Line]:
        """What the system's own processes wrote."""
        lines = await self._ctl(machine, op="journal", after=after, until=until)
        return [Line(**one) for one in lines if one["proc"] != "noreturn"]

    def _file(self, name: str, lines: list[Line]) -> None:
        """A fork is gone in a second, so what was written in it is kept on this side."""
        if self.journals:
            self.journals.mkdir(parents=True, exist_ok=True)
            told = "".join(f"{one.t}\t{one.node}/{one.proc}\t{one.text}\n" for one in lines)
            (self.journals / f"{name}.txt").write_text(told)

    async def forget(self, moment: Moment) -> None:
        await self.client.point.remove(moment.id)

    # A machine to walk around in.

    async def enter(self, moment: Moment) -> str:
        """A fork of the moment that is left running, and its id."""
        started = await self.client.image.point(moment.id)
        arrival = await self.client.machine.create(
            started, name=f"nr-{self.run_id}-visit", labels=self._labels("visit"), wait=True
        )
        found: str = self._arrived(arrival).id
        return found

    async def clean(self) -> tuple[int, int]:
        """Everything this run left on the cluster, removed: how many machines and how many points."""
        machines = await self.client.machine.list(labels=self._run_labels())
        for machine in machines:
            await self._remove(machine)
        points = await self.client.point.list(labels=self._run_labels())
        for point in points:
            await self.client.point.remove(point)
        return (len(machines), len(points))

    # How it is done.

    def _run_labels(self) -> dict[str, str]:
        return {LABEL: self.run_id}

    def _labels(self, what: str) -> dict[str, str]:
        return {**self._run_labels(), "noreturn-is": what}

    async def _disk(self) -> virtax.FromOci:
        """The image's disk, made once a cluster and copied for each run."""
        for disk in await self.client.disk.list(labels={"noreturn-image": _label(self.scenario.image)}):
            if disk.ready and disk.failed is None:
                copy = await self.client.disk.copy(disk, labels=self._labels("disk"), wait=True)
                return virtax.FromOci(disk=copy.id)
        self.say(f"making a disk of {self.scenario.image}")
        made = await self.client.image.oci(
            self.scenario.image, labels={"noreturn-image": _label(self.scenario.image)}, name="noreturn image"
        )
        copy = await self.client.disk.copy(made.disk, labels=self._labels("disk"), wait=True)
        return virtax.FromOci(disk=copy.id)

    async def _serve(self, machine: str) -> None:
        command = await self.client.inside.exec(machine, [AGENT, "serve", "/nr/system.json"], as_="nr-agent", keep=True)
        for _ in range(100):
            try:
                await self._ctl(machine, op="status")
                break
            except (Trouble, virtax.VirtaxError):
                await asyncio.sleep(0.2)
        else:
            raise Trouble("the agent does not answer in the machine")
        await command.aclose()

    @staticmethod
    def _arrived(arrival: Any) -> Any:
        if not isinstance(arrival, virtax.Arrived):
            raise Trouble(f"the machine did not come up: {arrival}")
        return arrival.machine

    @asynccontextmanager
    async def _fork(self, moment: Moment, purpose: str) -> AsyncIterator[str]:
        async with self._room:
            self._count += 1
            name = f"nr-{self.run_id}-{self._count}-{purpose}"  # The agent in the fork reads its purpose from this.
            started = await self.client.image.point(moment.id)
            began = time.monotonic()
            arrival = await self.client.machine.create(started, name=name, labels=self._labels("machine"), wait=True)
            machine = self._arrived(arrival).id
            self.costs["fork"].append(time.monotonic() - began)
            try:
                yield machine
            finally:
                await self._remove(machine)

    async def _remove(self, machine: Any) -> None:
        await self.client.machine.stop(machine, force=True, wait=True)
        await self.client.machine.remove(machine, disks="boot")

    async def _capture(self, machine: Any, name: str, *, ready: bool) -> Moment:
        before = (await self._ctl(machine, op="status"))["now"]
        began = time.monotonic()
        point = await self.client.machine.capture(
            machine, name=f"nr {self.run_id} {name}", labels=self._labels("point")
        )
        self.costs["capture"].append(time.monotonic() - began)
        if ready:
            await self._kept(point.id, began)
        return Moment(id=point.id, t=before)

    async def _capture_soon(self, machine: Any, name: str) -> asyncio.Task[Moment]:
        """The point is taken when this answers; the task ends when it can outlive its machine."""
        began = time.monotonic()
        moment = await self._capture(machine, name, ready=False)

        async def kept() -> Moment:
            await self._kept(moment.id, began)
            return moment

        return asyncio.create_task(kept())

    async def _kept(self, point: str, began: float) -> None:
        ready = await self.client.point.ready(point)
        if ready.failed is not None:
            raise Trouble(f"a point could not be kept: {ready.failed}")
        self.costs["ready"].append(time.monotonic() - began)

    async def _verdict(self, machine: str) -> Verdict:
        limit = time.monotonic() + (self.scenario.settle_ms + self.scenario.patience_ms) / 1000 * 3 + 60
        while time.monotonic() < limit:
            said = await self._ctl(machine, op="verdict", wait_ms=5000)
            if said["outcome"] == "none":  # The fork has not seen its new name yet.
                await asyncio.sleep(0.02)
            elif said["outcome"] != "waiting":
                return Verdict(
                    outcome=said["outcome"],
                    why=said["why"],
                    facts=said.get("facts"),
                    t=said["from"],
                )
        raise Trouble("the check never ended")

    async def _ctl(self, machine: Any, **request: Any) -> Any:
        for left in reversed(range(4)):
            try:
                return await self._ask(machine, request)
            except virtax.Missing as error:
                raise Trouble(f"the agent is gone: {await self._last_words(machine)}") from error
            except virtax.Unavailable:
                # The machine or the way to it was busy. Asking twice is safe: the agent takes one script at a time
                # and judges once, and the other questions change nothing.
                if left == 0:
                    raise
                await asyncio.sleep(1)
        raise AssertionError

    async def _last_words(self, machine: Any) -> str:
        said = bytearray()
        try:
            async with asyncio.timeout(20):
                async with await self.client.inside.join(machine, "nr-agent") as agent:
                    async for part in agent:
                        match part:
                            case virtax.Output(bytes=data) | virtax.Errors(bytes=data):
                                said += data
                            case _:
                                said += str(part).encode()
        except (TimeoutError, virtax.VirtaxError) as error:
            said += str(error).encode()
        return said.decode(errors="replace").strip()[:1500]

    async def _ask(self, machine: Any, request: dict[str, Any]) -> Any:
        """One question to the agent, over the machine's own channel to its socket: no process is started for it in the
        machine, and the machine's network, which the faults are about, is not used."""
        wrote = bytearray()
        async with asyncio.timeout(request.get("wait_ms", 0) / 1000 + 60):
            async with await self.client.inside.tunnel(machine, socket=SOCKET) as tunnel:
                await tunnel.send(virtax.Chunk(bytes=json.dumps(request).encode() + b"\n"))
                async for chunk in tunnel:
                    wrote += chunk.bytes
        if not wrote:
            raise Trouble(f"the agent did not answer {request['op']}")
        said = json.loads(wrote)
        if isinstance(said, dict) and "error" in said:
            raise Trouble(f"{request['op']}: {said['error']}")
        return said


def _label(text: str) -> str:
    return "".join(c if c.isalnum() or c in "-._" else "-" for c in text)[-60:].strip("-._")
