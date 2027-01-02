"""Data-driven substance definition and dissolution/ionization model."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List

from .species import parse_species


@dataclass(frozen=True)
class YieldEntry:
    species: str        # canonical species key
    coefficient: float  # mol of species per 1 mol of card substance
    phase: str          # "aq" | "s" | "l" | "g"


@dataclass(frozen=True)
class Substance:
    """Chemical properties of a substance card.

    dissolution_behavior: "soluble" | "insoluble" | "gas" | "liquid"
    ionization_behavior: "strong_electrolyte" | "none" | "molecular"
    """

    id: str
    name: str
    formula: str
    category: str       # 单质 / 酸 / 碱 / 盐 / 氧化物 / 其他
    phase: str          # s / l / aq / g
    molar_mass: float
    concentration: float | None     # mol/L, for solution cards
    dissolution_behavior: str
    ionization_behavior: str
    risk_level: str     # normal / warning / high_risk / forbidden
    supported_conditions: List[str]
    description: str
    yields: List[YieldEntry]
    amount_unit: str    # mol / g / mL
    default_amount: float
    draw_weight: int = 1
    max_aq_concentration: float = 5.0  # game parameter for evaporation limit

    @classmethod
    def from_dict(cls, data: Dict) -> "Substance":
        check_mass = parse_species(data["formula"]).molar_mass
        declared = float(data.get("molar_mass", check_mass))
        if abs(declared - check_mass) > 0.02:
            raise ValueError(
                f"物质卡 {data['id']} 摩尔质量与化学式不一致: 声明 {declared}, 计算 {check_mass:.3f}"
            )
        yields = []
        for entry in data["yields"]:
            key = parse_species(entry["species"]).key
            yields.append(YieldEntry(key, float(entry["coefficient"]), entry["phase"]))
        # Verify yield stoichiometry: element counts and charge must match the formula
        source = parse_species(data["formula"])
        totals: Dict[str, float] = {}
        charge = 0.0
        for y in yields:
            sp = parse_species(y.species)
            for el, count in sp.elements.items():
                totals[el] = totals.get(el, 0.0) + count * y.coefficient
            charge += sp.charge * y.coefficient
        for el, count in source.elements.items():
            if abs(totals.get(el, 0.0) - count) > 1e-8:
                raise ValueError(f"物质卡 {data['id']} 溶解/电离产物元素不守恒: {el}")
        for el in totals:
            if el not in source.elements:
                raise ValueError(f"物质卡 {data['id']} 产物出现额外元素: {el}")
        if abs(charge - source.charge) > 1e-8:
            raise ValueError(f"物质卡 {data['id']} 溶解/电离产物电荷不守恒")
        return cls(
            id=data["id"],
            name=data["name"],
            formula=data["formula"],
            category=data["category"],
            phase=data["phase"],
            molar_mass=check_mass,
            concentration=data.get("concentration"),
            dissolution_behavior=data["dissolution_behavior"],
            ionization_behavior=data["ionization_behavior"],
            risk_level=data.get("risk_level", "normal"),
            supported_conditions=list(data.get("supported_conditions", [])),
            description=data.get("description", ""),
            yields=yields,
            amount_unit=data["amount_unit"],
            default_amount=float(data["default_amount"]),
            draw_weight=int(data.get("draw_weight", 1)),
            max_aq_concentration=float(data.get("max_aq_concentration", 5.0)),
        )

    @property
    def display_formula(self) -> str:
        return parse_species(self.formula).display
