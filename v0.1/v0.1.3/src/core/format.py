"""Display-only numeric formatting helpers.

Internal chemical calculations always keep full floating-point precision.
These helpers are used only when building human-readable strings for the
UI / API messages, never to round state values used in computations.
"""

from __future__ import annotations

MASS_DECIMALS = 2
VOLUME_DECIMALS = 2
AMOUNT_DECIMALS = 4
CONCENTRATION_DECIMALS = 4


def format_number(value: float | None, decimals: int, unit: str = "") -> str:
    """Format a number with at most `decimals` decimal places, trimming zeros."""
    if value is None:
        return "—"
    text = f"{value:.{decimals}f}".rstrip("0").rstrip(".")
    if text in ("", "-0"):
        text = "0"
    return f"{text} {unit}".strip() if unit else text


def format_mass(grams: float | None) -> str:
    """Mass: at most 2 decimal places."""
    return format_number(grams, MASS_DECIMALS, "g")


def format_volume_ml(ml: float | None) -> str:
    """Volume in mL: at most 2 decimal places."""
    return format_number(ml, VOLUME_DECIMALS, "mL")


def format_volume_l(litres: float | None) -> str:
    """Volume in L: at most 2 decimal places."""
    return format_number(litres, VOLUME_DECIMALS, "L")


def format_amount(mol: float | None) -> str:
    """Amount of substance in mol: at most 4 decimal places."""
    return format_number(mol, AMOUNT_DECIMALS, "mol")


def format_concentration(mol_per_l: float | None) -> str:
    """Concentration in mol/L: at most 4 decimal places."""
    return format_number(mol_per_l, CONCENTRATION_DECIMALS, "mol/L")


def format_inventory_amount(value: float | None, unit: str) -> str:
    """Format an inventory quantity according to its canonical unit."""
    key = (unit or "").strip().lower()
    if key == "g":
        return format_number(value, MASS_DECIMALS, unit)
    if key in ("ml", "l"):
        return format_number(value, VOLUME_DECIMALS, unit)
    if key == "mol":
        return format_number(value, AMOUNT_DECIMALS, unit)
    return format_number(value, 0, unit)
