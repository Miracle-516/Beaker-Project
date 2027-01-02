"""Chemical species parsing, canonical keys, element composition and molar mass.

All chemical amounts in the engine are expressed in mol.
Electron mass is ignored when computing molar mass (standard chemistry practice).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Dict

ATOMIC_MASSES: Dict[str, float] = {
    "H": 1.008, "He": 4.0026, "Li": 6.94, "Be": 9.0122, "B": 10.81,
    "C": 12.011, "N": 14.007, "O": 15.999, "F": 18.998, "Ne": 20.180,
    "Na": 22.990, "Mg": 24.305, "Al": 26.982, "Si": 28.085, "P": 30.974,
    "S": 32.06, "Cl": 35.45, "Ar": 39.948, "K": 39.098, "Ca": 40.078,
    "Sc": 44.956, "Ti": 47.867, "V": 50.942, "Cr": 51.996, "Mn": 54.938,
    "Fe": 55.845, "Co": 58.933, "Ni": 58.693, "Cu": 63.546, "Zn": 65.38,
    "Ga": 69.723, "Ge": 72.630, "As": 74.922, "Se": 78.971, "Br": 79.904,
    "Rb": 85.468, "Sr": 87.62, "Ag": 107.868, "Cd": 112.414, "Sn": 118.710,
    "I": 126.904, "Ba": 137.327, "Pt": 195.084, "Au": 196.967,
    "Hg": 200.592, "Pb": 207.2,
}

# Matches an optional charge suffix: "Na+", "Cl^-", "SO4^2-", "CO3 2-", "Ca2+"
_CHARGE_RE = re.compile(r"^(.*?)(?:\^|\s)?(\d*)([+-])$")
_ELEMENT_RE = re.compile(r"([A-Z][a-z]?)(\d*)")


class SpeciesParseError(ValueError):
    """Raised when a chemical formula cannot be parsed."""


@dataclass(frozen=True)
class Species:
    """A chemical species with formula, charge, element counts and molar mass."""

    formula: str       # neutral formula part, e.g. "Cu(OH)2"
    charge: int        # 0 for neutral molecules/solids, +1/-1/+2/-2 for ions
    elements: Dict[str, int]

    @property
    def key(self) -> str:
        """Canonical species identifier used throughout the engine."""
        if self.charge == 0:
            return self.formula
        magnitude = abs(self.charge)
        sign = "+" if self.charge > 0 else "-"
        num = str(magnitude) if magnitude > 1 else ""
        return f"{self.formula}^{num}{sign}"

    @property
    def display(self) -> str:
        """Unicode superscript display string for UI."""
        if self.charge == 0:
            return self.formula
        superscripts = str.maketrans("0123456789+-", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻")
        magnitude = abs(self.charge)
        sign = "+" if self.charge > 0 else "-"
        num = str(magnitude) if magnitude > 1 else ""
        return f"{self.formula}{(num + sign).translate(superscripts)}"

    @property
    def is_ion(self) -> bool:
        return self.charge != 0

    @property
    def molar_mass(self) -> float:
        total = 0.0
        for element, count in self.elements.items():
            if element not in ATOMIC_MASSES:
                raise SpeciesParseError(f"未知元素: {element}")
            total += ATOMIC_MASSES[element] * count
        return total

    @property
    def total_atoms(self) -> int:
        return sum(self.elements.values())


def _parse_formula_counts(formula: str) -> Dict[str, int]:
    """Parse element counts from a neutral formula supporting (...) and [...] groups."""

    def parse_expr(start: int, closing: str | None):
        counts: Dict[str, int] = {}
        i = start
        while i < len(formula) and (closing is None or formula[i] != closing):
            ch = formula[i]
            if ch in "([":
                close_ch = ")" if ch == "(" else "]"
                sub_counts, i = parse_expr(i + 1, close_ch)
                if i >= len(formula) or formula[i] != close_ch:
                    raise SpeciesParseError(f"括号不匹配: {formula}")
                i += 1
                m = re.match(r"(\d+)", formula[i:])
                mult = int(m.group(1)) if m else 1
                if m:
                    i += len(m.group(1))
                for element, count in sub_counts.items():
                    counts[element] = counts.get(element, 0) + count * mult
            else:
                m = _ELEMENT_RE.match(formula, i)
                if not m:
                    raise SpeciesParseError(f"无法解析化学式: {formula!r} (位置 {i})")
                element, digits = m.group(1), m.group(2)
                count = int(digits) if digits else 1
                counts[element] = counts.get(element, 0) + count
                i = m.end()
        return counts, i

    counts, end = parse_expr(0, None)
    if end != len(formula) or not counts:
        raise SpeciesParseError(f"无法解析化学式: {formula!r}")
    return counts


@lru_cache(maxsize=512)
def parse_species(raw: str) -> Species:
    """Parse a formula string such as 'NaCl', 'Na+', 'Ca^2+', 'Cu(OH)2'."""
    text = raw.strip()
    if not text:
        raise SpeciesParseError("空化学式")
    m = _CHARGE_RE.match(text)
    if m:
        formula_part, digits, sign = m.group(1), m.group(2), m.group(3)
        magnitude = int(digits) if digits else 1
        charge = magnitude if sign == "+" else -magnitude
    else:
        formula_part, charge = text, 0
    if not formula_part:
        raise SpeciesParseError(f"缺少化学式主体: {raw!r}")
    counts = _parse_formula_counts(formula_part)
    for element in counts:
        if element not in ATOMIC_MASSES:
            raise SpeciesParseError(f"未知元素: {element}")
    return Species(formula=formula_part, charge=charge, elements=counts)


def species_key(raw: str) -> str:
    return parse_species(raw).key


def display_formula(key: str) -> str:
    return parse_species(key).display
