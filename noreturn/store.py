"""What a run found, on disk, so that it can be gone on from: its points stay on the cluster until it is cleaned."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .hunt import Step
from .pin import Pinned, Search, Stop
from .world import Evidence, Film, Line, Look, Moment, Verdict


@dataclass
class Run:
    id: str
    scenario: str
    """The scenario file's path."""
    name: str
    promise: str
    image: str
    nodes: list[str]
    began: str
    env: list[str] = field(default_factory=list)
    seed: int = 1
    note: str = ""
    """Where it ran, as the one who ran it put it; shown in the report."""
    steps: list[Step] = field(default_factory=list)
    found: int | None = None
    path: list[Step] = field(default_factory=list)
    shrink_forks: int = 0
    search: Search | None = None
    """How far the pinning has come."""
    pinned: Pinned | None = None
    lives: list[Verdict] = field(default_factory=list)
    """What the same way came to when it was lived again."""
    costs: dict[str, list[float]] = field(default_factory=dict)
    lag: list[int] = field(default_factory=list)
    lost: list[str] = field(default_factory=list)
    took: dict[str, float] = field(default_factory=dict)
    """Seconds each part of the work took."""

    def save(self, folder: Path) -> Path:
        home = folder / self.id
        home.mkdir(parents=True, exist_ok=True)
        new = home / "run.json.new"
        new.write_text(json.dumps(asdict(self), default=_plain, indent=1))
        os.replace(new, home / "run.json")
        return home


def _plain(value: Any) -> Any:
    if isinstance(value, set):
        return sorted(value)
    raise TypeError(f"{type(value).__name__} cannot be written down")


def read(home: Path) -> Run:
    told = json.loads((home / "run.json").read_text())
    told["steps"] = [_step(one) for one in told["steps"]]
    told["path"] = [_step(one) for one in told["path"]]
    told["lives"] = [_verdict(one) for one in told["lives"]]
    told["pinned"] = _pinned(told["pinned"]) if told["pinned"] else None
    told["search"] = _search(told["search"]) if told.get("search") else None
    return Run(**told)


def _film(told: dict[str, Any]) -> Film:
    return Film(
        moments=[Moment(**one) for one in told["moments"]],
        acts=[(at, act) for at, act in told["acts"]],
        verdict=_verdict(told["verdict"]),
        look=Look(**told["look"]) if told["look"] else None,
        end=told["end"],
    )


def _verdict(told: dict[str, Any]) -> Verdict:
    return Verdict(**{**told, "lines": [Line(**one) for one in told["lines"]]})


def _step(told: dict[str, Any]) -> Step:
    start = Moment(**told["start"]) if told["start"] else None
    return Step(**{**told, "start": start, "film": _film(told["film"]), "tried": set(told["tried"])})


def _stop(told: dict[str, Any]) -> Stop:
    healed = [(at, broke) for at, broke in told["healed"]]
    return Stop(**{**told, "moment": Moment(**told["moment"]), "healed": healed})


def _search(told: dict[str, Any]) -> Search:
    return Search(
        **{
            **told,
            "stops": [_stop(one) for one in told["stops"]],
            "best": tuple(told["best"]) if told["best"] else None,
            "told": [_verdict(one) for one in told["told"]],
        }
    )


def _evidence(told: dict[str, Any] | None) -> Evidence | None:
    if told is None:
        return None
    return Evidence(look=Look(**told["look"]), lines=[Line(**one) for one in told["lines"]])


def _pinned(told: dict[str, Any]) -> Pinned:
    return Pinned(
        **{
            **told,
            "stops": [_stop(one) for one in told["stops"]],
            "last": _stop(told["last"]),
            "first": _stop(told["first"]),
            "before": _evidence(told["before"]),
            "after": _evidence(told["after"]),
            "changed": [tuple(one) for one in told["changed"]],
            "lines": [Line(**one) for one in told["lines"]],
            "lost": _verdict(told["lost"]) if told["lost"] else None,
            "saved": _verdict(told["saved"]) if told["saved"] else None,
        }
    )
