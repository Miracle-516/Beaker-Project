"""Local deterministic random number generator with optional fixed seed."""

from __future__ import annotations

import random


class SeededRNG:
    """Wrapper around random.Random so tests can reproduce exact card sequences."""

    def __init__(self, seed: int | None = None):
        self.seed = seed
        self._random = random.Random(seed)

    def random(self) -> float:
        return self._random.random()

    def randint(self, a: int, b: int) -> int:
        return self._random.randint(a, b)

    def choice(self, seq):
        return self._random.choice(seq)

    def choices(self, population, weights=None, k: int = 1):
        return self._random.choices(population, weights=weights, k=k)

    def shuffle(self, seq) -> None:
        self._random.shuffle(seq)

    def clone(self) -> "SeededRNG":
        """Return an independent RNG with the same internal state."""
        copy = SeededRNG(self.seed)
        copy._random.setstate(self._random.getstate())
        return copy

    def state(self):
        return self._random.getstate()

    def setstate(self, state) -> None:
        self._random.setstate(state)
