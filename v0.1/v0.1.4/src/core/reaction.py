"""Reaction conditions and hand-verified reaction definitions."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List

from .beaker import BeakerState
from .species import display_formula, parse_species
from .units import EPS
from .validator import MassBalanceValidator, StoichEntry

VALID_RISKS = {"normal", "warning", "high_risk", "forbidden"}
VALID_RATE_CLASSES = {"fast", "delayed"}


@dataclass(frozen=True)
class ReactionCondition:
    """Conditions required for a reaction to be eligible.

    A catalyst may only upgrade the rate class of a reaction whose base
    conditions are already satisfied; it never changes the equilibrium constant
    and never enables a reaction with unmet base conditions.
    """

    required: tuple[str, ...] = ()
    temperature_min: float | None = None
    temperature_max: float | None = None
    catalyst: str | None = None
    catalyst_upgrades_rate: bool = False

    def base_conditions_met(self, beaker: BeakerState) -> bool:
        for cond in self.required:
            if cond == "aqueous":
                if beaker.liquid_volume <= EPS:
                    return False
            elif cond == "light":
                if not beaker.condition_active("light"):
                    return False
            elif cond == "electrolysis":
                if not beaker.condition_active("electrolysis"):
                    return False
            elif cond == "oxidizing":
                # Explicit condition card for R27 only; never a universal oxidizer.
                if not beaker.condition_active("oxidizing"):
                    return False
            else:
                raise ValueError(f"未知反应条件: {cond}")
        if self.temperature_min is not None and beaker.temperature < self.temperature_min:
            return False
        if self.temperature_max is not None and beaker.temperature > self.temperature_max:
            return False
        return True

    def catalyst_present(self, beaker: BeakerState) -> bool:
        return self.catalyst is not None and beaker.condition_active(self.catalyst)

    @property
    def catalyst_required(self) -> bool:
        """A catalyst is a mandatory condition only if it does not merely upgrade rate."""
        return self.catalyst is not None and not self.catalyst_upgrades_rate

    def is_satisfied(self, beaker: BeakerState) -> bool:
        """Base conditions AND mandatory catalyst condition (if any)."""
        if not self.base_conditions_met(beaker):
            return False
        if self.catalyst_required and not self.catalyst_present(beaker):
            return False
        return True

    def unmet_reason(self, beaker: BeakerState) -> str:
        if not self.base_conditions_met(beaker):
            return "基础反应条件不满足"
        if self.catalyst_required and not self.catalyst_present(beaker):
            return "缺少所需催化剂"
        return ""


@dataclass(frozen=True)
class Reaction:
    id: str
    equation: str
    reactants: tuple[StoichEntry, ...]
    products: tuple[StoichEntry, ...]
    reaction_type: str
    rate_class: str             # "fast" | "delayed"
    approx_complete: bool
    catalyst: str | None
    catalyst_upgrades_rate: bool
    equilibrium_constant: float | None
    risk_level: str
    conditions: ReactionCondition
    penalty: str | None = None
    description: str = ""

    @classmethod
    def from_dict(cls, data: Dict) -> "Reaction":
        reactants = tuple(
            StoichEntry(parse_species(e["species"]).key, float(e["coefficient"]), e["phase"])
            for e in data["reactants"]
        )
        products = tuple(
            StoichEntry(parse_species(e["species"]).key, float(e["coefficient"]), e["phase"])
            for e in data["products"]
        )
        risk = data.get("risk_level", "normal")
        rate = data.get("rate_class", "fast")
        if risk not in VALID_RISKS:
            raise ValueError(f"未知风险等级: {risk}")
        if rate not in VALID_RATE_CLASSES:
            raise ValueError(f"未知反应速率类别: {rate}")
        cond_data = data.get("conditions", {})
        conditions = ReactionCondition(
            required=tuple(cond_data.get("required", [])),
            temperature_min=cond_data.get("temperature_min"),
            temperature_max=cond_data.get("temperature_max"),
            catalyst=cond_data.get("catalyst") or data.get("catalyst"),
            catalyst_upgrades_rate=bool(cond_data.get("catalyst_upgrades_rate", False)),
        )
        reaction = cls(
            id=data["id"],
            equation=data["equation"],
            reactants=reactants,
            products=products,
            reaction_type=data["reaction_type"],
            rate_class=rate,
            approx_complete=bool(data.get("approx_complete", True)),
            catalyst=conditions.catalyst,
            catalyst_upgrades_rate=conditions.catalyst_upgrades_rate,
            equilibrium_constant=data.get("equilibrium_constant"),
            risk_level=risk,
            conditions=conditions,
            penalty=data.get("penalty"),
            description=data.get("description", ""),
        )
        MassBalanceValidator.validate_equation(reactants, products, label=reaction.id)
        return reaction

    def display_equation(self) -> str:
        left = " + ".join(
            f"{'' if e.coefficient == 1 else f'{e.coefficient:g} '}{display_formula(e.species)}"
            + (f"({e.phase})" if e.phase != "aq" else "")
            for e in self.reactants
        )
        right = " + ".join(
            f"{'' if e.coefficient == 1 else f'{e.coefficient:g} '}{display_formula(e.species)}"
            + (f"({e.phase})" if e.phase != "aq" else "")
            for e in self.products
        )
        return f"{left} → {right}"

    def rate_class_for(self, beaker: BeakerState) -> str:
        """Effective rate class in the current beaker, given catalyst presence."""
        if self.rate_class == "delayed" and self.catalyst_upgrades_rate and self.conditions.catalyst_present(beaker):
            return "fast"
        return self.rate_class

    def max_extent(self, beaker: BeakerState) -> float:
        if not self.reactants:
            return 0.0
        return min(
            beaker.amount_for_reaction(e.species, e.phase) / e.coefficient
            for e in self.reactants
        )


def _check_unique_ids(ids: List[str]) -> None:
    seen: set[str] = set()
    for item_id in ids:
        if item_id in seen:
            raise ValueError(f"反应数据库中存在重复 id: {item_id}")
        seen.add(item_id)


def load_reactions(path: str | Path) -> List[Reaction]:
    """Load reactions from a JSON database and validate every equation."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    _check_unique_ids([item["id"] for item in raw["reactions"]])
    reactions = [Reaction.from_dict(item) for item in raw["reactions"]]
    reactions.sort(key=lambda r: r.id)
    return reactions


def load_reactions_from_data(data: Dict) -> List[Reaction]:
    """Load reactions from an in-memory dict (used for order-independence tests)."""
    _check_unique_ids([item["id"] for item in data["reactions"]])
    return [Reaction.from_dict(item) for item in data["reactions"]]
