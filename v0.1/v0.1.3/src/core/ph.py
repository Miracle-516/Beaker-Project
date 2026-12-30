"""Independent pH / equilibrium solver interface.

V0.1 deliberately supports only a small set of exactly solvable systems:
pure water, strong monoprotic HCl, strong monoprotic NaOH/KOH, and their
exact neutralisation products (Na+/K+ with Cl-) at 25 °C.

All other systems return status="unsupported" and display
"暂不支持精确计算" instead of a pseudo-precise number.

Future extension hooks (Ka / Kb / Kw / hydrolysis / Ksp / charge & mass
balance / non-negativity / iteration limits / non-convergence handling)
are defined on EquilibriumSolver; full numerical equilibrium is NOT
faked in V0.1.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .beaker import BeakerState, PhResult
from .units import EPS

KW_25C = 1.0e-14
PH_NEUTRAL_25C = 7.0


class UnsupportedEquilibriumError(RuntimeError):
    """Raised when a chemical system is outside the supported equilibrium model."""


class NonConvergenceError(RuntimeError):
    """Reserved for future numerical equilibrium solvers."""


@dataclass
class EquilibriumSpec:
    """Parameters reserved for future joint numerical equilibrium solving."""

    ka: dict[str, float] | None = None
    kb: dict[str, float] | None = None
    kw: float = KW_25C
    ksp: dict[str, float] | None = None
    tolerance: float = 1e-9
    max_iterations: int = 200
    enforce_non_negative: bool = True
    check_charge_balance: bool = True
    check_mass_balance: bool = True


class EquilibriumSolver:
    """pH interface with explicit support boundaries and future solver hooks."""

    def __init__(self, spec: EquilibriumSpec | None = None):
        self.spec = spec or EquilibriumSpec()
        self._pool: dict[str, float] = {}

    def solve(self, beaker: BeakerState) -> PhResult:
        """Compute pH for supported systems; otherwise return an explicit unsupported result."""
        beaker.ph = self._compute(beaker)
        return beaker.ph

    def _compute(self, beaker: BeakerState) -> PhResult:
        if beaker.liquid_volume <= EPS:
            return PhResult("unsupported", None, "no_liquid", "无液相，无法定义 pH")
        if abs(beaker.temperature - 25.0) > 0.1:
            return PhResult("unsupported", None, "temperature_unsupported", "暂不支持精确计算（非 25 °C 体系）")

        ions = {
            key: entry.amount / beaker.liquid_volume
            for key, entry in beaker.dissolved_species.items()
            if key != "H2O" and entry.amount > EPS
        }
        keys = set(ions)
        neutral_solutes = {
            key for key, entry in beaker.dissolved_species.items()
            if entry.phase == "aq" and key != "H2O" and entry.amount > EPS
        } - keys

        if neutral_solutes:
            return PhResult("unsupported", None, "molecular_solute", "暂不支持精确计算（含未电离分子）")
        if beaker.precipitates or beaker.unreacted_solids:
            # Ksp is not solved in V0.1; do not report a pH influenced by undissolved solids.
            return PhResult("unsupported", None, "solid_equilibrium", "暂不支持精确计算（存在固液平衡）")

        supported_spectators = {"Cl^-", "Na^+", "K^+", "H^+", "OH^-"}
        if not keys.issubset(supported_spectators):
            return PhResult("unsupported", None, "complex_system", "暂不支持精确计算（含弱电解质、多元酸或水解离子）")

        h = ions.get("H^+", 0.0)
        oh = ions.get("OH^-", 0.0)
        cl = ions.get("Cl^-", 0.0)
        na_k = ions.get("Na^+", 0.0) + ions.get("K^+", 0.0)

        if not keys:
            return PhResult("supported", PH_NEUTRAL_25C, "pure_water", "25 °C 纯水（Kw = 1.0e-14）")

        # Only allow strong acid HCl, strong base NaOH/KOH, or their neutral salt.
        if h > EPS and cl > EPS and na_k <= EPS and oh <= EPS:
            # Charge balance: [H+] = c_Cl + [OH-], [H+][OH-] = Kw
            h_plus = 0.5 * (cl + math.sqrt(cl * cl + 4.0 * self.spec.kw))
            value = -math.log10(h_plus)
            return PhResult("supported", value, "strong_acid_quadratic", "强一元酸精确解（电荷守恒 + Kw）",
                            {"H+": h_plus, "OH-": self.spec.kw / h_plus})

        if oh > EPS and na_k > EPS and cl <= EPS and h <= EPS:
            # Charge balance: [OH-] = c_M + [H+], [H+][OH-] = Kw
            oh_minus = 0.5 * (na_k + math.sqrt(na_k * na_k + 4.0 * self.spec.kw))
            value = 14.0 + math.log10(oh_minus)
            return PhResult("supported", value, "strong_base_quadratic", "强一元碱精确解（电荷守恒 + Kw）",
                            {"H+": self.spec.kw / oh_minus, "OH-": oh_minus})

        if na_k > EPS and cl > EPS and h <= EPS and oh <= EPS and abs(na_k - cl) <= self.spec.tolerance:
            return PhResult("supported", PH_NEUTRAL_25C, "neutral_strong_salt", "强酸强碱中和体系（25 °C）")

        return PhResult("unsupported", None, "unsupported_combination", "暂不支持精确计算（体系不在 V0.1 支持范围内）")

    def solve_full_equilibrium(self, beaker: BeakerState):
        """Reserved extension point: joint numerical equilibrium solver.

        Must enforce tolerance, max_iterations, non-negative concentrations,
        mass balance, charge balance and raise NonConvergenceError on failure.
        V0.1 intentionally does not implement this and never returns fake values.
        """
        raise UnsupportedEquilibriumError(
            "联合数值平衡求解（Ka/Kb/Kw/盐类水解/Ksp）尚未在 V0.1 实现；"
            "当前体系显示「暂不支持精确计算」"
        )
