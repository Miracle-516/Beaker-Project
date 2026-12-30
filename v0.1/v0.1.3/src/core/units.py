"""Unit conversions and amount calculations.

Conventions:
- volume of liquid: L internally; UI may input mL (1 L = 1000 mL)
- mass: g internally; converted to mol via n = m / M
- solution amount: n = c * V (V in L, c in mol/L)
"""

from __future__ import annotations

EPS = 1e-10
MAX_LIQUID_VOLUME_L = 1.0
ML_PER_L = 1000.0
# Density of water taken as 1.000 g/mL; M(H2O) = 18.015 g/mol
WATER_MOL_PER_L = 55.508


def ml_to_l(ml: float) -> float:
    return ml / ML_PER_L


def l_to_ml(litres: float) -> float:
    return litres * ML_PER_L


def mass_to_moles(mass_g: float, molar_mass_g_per_mol: float) -> float:
    if molar_mass_g_per_mol <= 0:
        raise ValueError("摩尔质量必须为正数")
    return mass_g / molar_mass_g_per_mol


def moles_to_mass(mol: float, molar_mass_g_per_mol: float) -> float:
    return mol * molar_mass_g_per_mol


def solution_moles(concentration_mol_per_l: float, volume_l: float) -> float:
    if concentration_mol_per_l < 0 or volume_l < 0:
        raise ValueError("浓度与体积不得为负数")
    return concentration_mol_per_l * volume_l


def concentration(mol: float, volume_l: float) -> float | None:
    """Return mol/L, or None when there is no liquid phase."""
    if volume_l <= EPS:
        return None
    return mol / volume_l


def amount_from_input(
    value: float,
    unit: str,
    molar_mass: float,
    concentration_mol_per_l: float | None = None,
    default_unit: str = "mol",
) -> float:
    """Convert a player-specified input to moles.

    - 'mol': amount of substance of the card formula.
    - 'g': solid mass -> n = m / M (only for solids).
    - 'mL': volume of a solution card -> n = c * (mL / 1000).
    """
    if value <= 0:
        raise ValueError("投入量必须大于 0")
    unit = unit.strip().lower()
    if unit == "mol":
        return value
    if unit == "g":
        return mass_to_moles(value, molar_mass)
    if unit in ("ml", "l"):
        if concentration_mol_per_l is None:
            raise ValueError("该卡不是溶液卡，不能使用体积单位")
        volume_l = ml_to_l(value) if unit == "ml" else value
        return solution_moles(concentration_mol_per_l, volume_l)
    raise ValueError(f"不支持的单位: {unit}（允许 mol / g / mL）")


def format_amount(mol: float) -> str:
    return f"{mol:.5f}".rstrip("0").rstrip(".") if mol >= 0.00001 else f"{mol:.2e}"
