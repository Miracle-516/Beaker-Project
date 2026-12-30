"""Data-driven card catalog and hand instances."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List

from .substance import Substance

VALID_CARD_TYPES = {"substance", "condition", "operation", "catalyst"}


@dataclass(frozen=True)
class Card:
    id: str
    name: str
    card_type: str
    description: str = ""
    draw_weight: int = 1
    substance: Substance | None = None
    condition_name: str | None = None
    operation: str | None = None
    risk_level: str = "normal"
    element_label: str = ""
    amount_unit: str = ""
    default_amount: float = 0.0
    draw_amount: float = 1.0
    minimum_increment: float = 1.0
    substance_id: str | None = None

    @property
    def display(self) -> str:
        if self.substance:
            return f"{self.substance.display_formula} {self.substance.phase}"
        return self.name

    @classmethod
    def from_dict(cls, item: Dict) -> "Card":
        substance = Substance.from_dict(item) if item["card_type"] == "substance" else None
        amount_unit = item.get("amount_unit") or ("张" if substance is None else "mol")
        default_amount = float(item.get("default_amount", 1.0 if substance is None else 0.0))
        draw_amount = float(item.get("draw_amount", default_amount if default_amount > 0 else 1.0))
        minimum_increment = float(item.get("minimum_increment", 1.0))
        return cls(
            id=item["id"],
            name=item["name"],
            card_type=item["card_type"],
            description=item.get("description", ""),
            draw_weight=int(item.get("draw_weight", 1)),
            substance=substance,
            condition_name=item.get("condition_name"),
            operation=item.get("operation"),
            risk_level=item.get("risk_level", "normal"),
            element_label=item.get("element_label", ""),
            amount_unit=amount_unit,
            default_amount=default_amount,
            draw_amount=draw_amount,
            minimum_increment=minimum_increment,
            substance_id=substance.formula if substance else None,
        )


@dataclass(frozen=True)
class CardInstance:
    """A concrete copy of a card in a player's hand."""

    uid: str
    card_id: str


def _check_unique_ids(ids: List[str]) -> None:
    seen: set[str] = set()
    for item_id in ids:
        if item_id in seen:
            raise ValueError(f"卡牌数据库中存在重复 id: {item_id}")
        seen.add(item_id)


def load_cards(path: str | Path) -> Dict[str, Card]:
    """Load all card definitions from cards.json and cross-validate substances."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    _check_unique_ids([item["id"] for item in raw["cards"]])
    cards: Dict[str, Card] = {}
    for item in raw["cards"]:
        card_type = item["card_type"]
        if card_type not in VALID_CARD_TYPES:
            raise ValueError(f"未知卡牌类型: {card_type}")
        cards[item["id"]] = Card.from_dict(item)
    return cards


def load_cards_from_data(data: Dict) -> Dict[str, Card]:
    _check_unique_ids([item["id"] for item in data["cards"]])
    return {item["id"]: Card.from_dict(item) for item in data["cards"]}
