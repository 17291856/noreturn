"""Finding where a timeline turns, from samples that can be wrong."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from itertools import pairwise


def wilson(broken: int, of: int, z: float = 1.96) -> tuple[float, float]:
    """The 95% interval of a share, by Wilson's score: sound for the few samples there are here."""
    if of == 0:
        return (0.0, 1.0)
    share = broken / of
    low = share + z * z / (2 * of)
    spread = z * math.sqrt(share * (1 - share) / of + z * z / (4 * of * of))
    under = 1 + z * z / of
    return (max(0.0, (low - spread) / under), min(1.0, (low + spread) / under))


@dataclass
class Turn:
    """Where, among COUNT moments in order, healing stops helping.

    Each sample is one fork of one moment, healed at once: it held or it broke. Before the turn a healed fork mostly
    holds, from the turn on it mostly breaks, and either can go the other way with probability `noise`, because two
    forks of one moment do not live the same life. `belief[c]` is the probability that moment c is the first that is
    lost; c == count says that none is. Every sample moves the belief by Bayes' rule, and the next sample is taken where
    it splits the belief in half (Burnashev and Zigangirov's search), so moments far from the turn cost few forks."""

    count: int
    noise: float = 0.1
    broken: list[int] = field(default_factory=list)
    held: list[int] = field(default_factory=list)
    belief: list[float] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.broken = self.broken or [0] * self.count
        self.held = self.held or [0] * self.count
        self.belief = self.belief or [1 / (self.count + 1)] * (self.count + 1)

    def sample(self, moment: int, broke: bool) -> None:
        (self.broken if broke else self.held)[moment] += 1
        for first_lost in range(self.count + 1):
            lost = moment >= first_lost
            self.belief[first_lost] *= 1 - self.noise if lost == broke else self.noise
        total = sum(self.belief)
        self.belief = [one / total for one in self.belief]

    def turn(self) -> int:
        """The likeliest first lost moment."""
        return max(range(self.count + 1), key=self.belief.__getitem__)

    def sure(self, enough: float = 0.99) -> bool:
        return self.belief[self.turn()] >= enough

    def ask(self, many: int) -> list[int]:
        """The moments the next MANY forks tell most about: those that cut the belief in equal parts."""
        asked = []
        for part in range(1, many + 1):
            wanted, passed = part / (many + 1), 0.0
            for first_lost in range(self.count + 1):
                passed += self.belief[first_lost]
                if passed >= wanted:
                    # A cut inside c's own share is asked of the moment before it and of itself, in turn.
                    before = passed - self.belief[first_lost]
                    left = wanted - before < self.belief[first_lost] / 2
                    asked.append(min(self.count - 1, max(0, first_lost - 1 if left else first_lost)))
                    break
        return asked

    def share(self, moment: int) -> tuple[int, int, float, float]:
        """How many of a moment's forks broke, of how many, and the interval of the chance."""
        broken, of = self.broken[moment], self.broken[moment] + self.held[moment]
        return (broken, of, *wilson(broken, of))


def cutoff(healed: list[tuple[int, bool]]) -> tuple[int, int] | None:
    """The two neighbours among the times of HEALED between which a line misplaces the fewest forks: held before it,
    broken after it. The one that leaves the widest gap, where several do as well."""
    times = sorted({at for at, _ in healed})
    if len({broke for _, broke in healed}) < 2 or len(times) < 2:
        return None

    def cost(pair: tuple[int, int]) -> tuple[int, int]:
        low, high = pair
        return sum(broke == (at <= low) for at, broke in healed), low - high

    return min(pairwise(times), key=cost)
