"""The scenario file: the system, what may go wrong in it, and the promise it makes."""

from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class BadScenario(Exception):
    pass


_NODE = re.compile(r"[a-z][a-z0-9]{0,14}\Z")


@dataclass(frozen=True)
class Scenario:
    name: str
    promise: str
    image: str
    cpus: int
    memory_mib: int
    files: dict[str, Path]
    """Where in the machine each file goes, and where it is here."""
    env: tuple[str, ...]
    nodes: tuple[dict[str, Any], ...]
    ready: tuple[str, ...]
    ready_ms: int
    probe: tuple[str, ...]
    probe_ms: int
    check: tuple[str, ...]
    warm_ms: int
    settle_ms: int
    patience_ms: int
    acts: tuple[str, ...]
    dwell_ms: tuple[int, ...]
    depth: int
    forks: int
    """How many machines may live at once."""
    known: tuple[str, ...] = field(default=())
    """Files looked for next to the scenario, kept for error messages."""

    def system(self) -> str:
        """What the agent in the machine is given."""
        nodes = [
            {
                "name": node["name"],
                "procs": [dict(one) for one in node["procs"]],
            }
            for node in self.nodes
        ]
        return json.dumps(
            {
                "nodes": nodes,
                "env": list(self.env),
                "ready": list(self.ready),
                "ready_ms": self.ready_ms,
                "probe": list(self.probe),
                "probe_ms": self.probe_ms,
                "check": list(self.check),
                "settle_ms": self.settle_ms,
                "patience_ms": self.patience_ms,
            }
        )


def _need(table: dict[str, Any], key: str, kind: type, where: str) -> Any:
    value = table.get(key)
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise BadScenario(f"{where} needs {key}, a {kind.__name__}")
    return value


def _read(path: Path) -> dict[str, Any]:
    """What the file says; over what the file it `extends` says, if it does."""
    try:
        told = tomllib.loads(path.read_text())
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise BadScenario(f"{path}: {error}") from error
    base = told.pop("extends", None)
    return told if base is None else _over(_read(path.parent / base), told)


def _over(below: dict[str, Any], above: dict[str, Any]) -> dict[str, Any]:
    both = {**below, **above}
    for key in below.keys() & above.keys():
        if isinstance(below[key], dict) and isinstance(above[key], dict):
            both[key] = _over(below[key], above[key])
    return both


def load(path: Path, env: tuple[str, ...] = ()) -> Scenario:
    """The scenario at PATH; ENV ("NAME=value") is given to every process over what the file says."""
    told = _read(path)
    machine, system, faults = (_need(told, one, dict, str(path)) for one in ("machine", "system", "faults"))
    procs = _need(system, "proc", list, "[system]")
    names = _need(system, "nodes", list, "[system]")
    for name in names:
        if not isinstance(name, str) or not _NODE.match(name):
            raise BadScenario(f"a node's name is lower-case letters and digits, not {name!r}")
    nodes = tuple({"name": name, "procs": [dict(one) for one in procs]} for name in names)
    files = {}
    for inside, here in machine.get("files", {}).items():
        found = (path.parent / here).resolve()
        if not found.is_file():
            raise BadScenario(f"{path}: the file {here} is not there; `make` builds the demos' programs")
        files[inside] = found
    dwell = tuple(_need(faults, "dwell_ms", list, "[faults]"))
    if not dwell or any(not isinstance(one, int) or one <= 0 for one in dwell):
        raise BadScenario("[faults] dwell_ms is a list of milliseconds")
    return Scenario(
        name=_need(told, "name", str, str(path)),
        promise=_need(told, "promise", str, str(path)),
        image=_need(machine, "image", str, "[machine]"),
        cpus=machine.get("cpus", 2),
        memory_mib=machine.get("memory_mib", 512),
        files=files,
        env=(*[f"{key}={value}" for key, value in system.get("env", {}).items()], *env),
        nodes=nodes,
        ready=tuple(system.get("ready", [])),
        ready_ms=system.get("ready_ms", 60000),
        probe=tuple(system.get("probe", [])),
        probe_ms=system.get("probe_ms", 2000),
        check=tuple(_need(system, "check", list, "[system]")),
        warm_ms=system.get("warm_ms", 5000),
        settle_ms=system.get("settle_ms", 1000),
        patience_ms=system.get("patience_ms", 30000),
        acts=tuple(_need(faults, "acts", list, "[faults]")),
        dwell_ms=dwell,
        depth=faults.get("depth", 5),
        forks=machine.get("forks", 4),
    )
