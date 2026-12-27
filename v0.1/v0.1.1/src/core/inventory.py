"""Unified card inventory: single source of truth for card amounts and stock.

Cards with identical chemical substance, physical state, concentration and
other chemistry-affecting attributes are merged into one inventory entry.
"""

from __future__ import annotations

import math
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Dict, Optional, Tuple

from .cards import Card
from .format import format_inventory_amount
from .units import EPS


class InventoryError(ValueError):
    """Raised when a card is unavailable or an amount violates stock/increment rules."""


def merge_key_for(card: Card) -> Tuple:
    """Chemical identity key used to decide whether two cards can merge.

    Different substances, phases, concentrations, dissolution/ionization
    behaviours or unit/increment rules never share a key.
    """
    sub = card.substance
    if sub is None:
        return ("non_substance", card.card_type, card.operation or card.condition_name or card.id)
    return (
        "substance", sub.formula, sub.phase, sub.concentration,
        sub.dissolution_behavior, sub.ionization_behavior,
        card.amount_unit, card.minimum_increment,
    )


@dataclass
class InventoryEntry:
    """One stack of a card; amount is expressed in the card's canonical amount_unit."""

    card_id: str
    substance_id: Optional[str]
    phase: str
    concentration: Optional[float]
    available_amount: float
    amount_unit: str
    minimum_increment: float
    draw_amount: float
    card_type: str
    merge_key: Tuple = field(repr=False)

    @classmethod
    def from_card(cls, card: Card, amount: float) -> "InventoryEntry":
        return cls(
            card_id=card.id,
            substance_id=card.substance.formula if card.substance else None,
            phase=card.substance.phase if card.substance else "",
            concentration=card.substance.concentration if card.substance else None,
            available_amount=amount,
            amount_unit=card.amount_unit,
            minimum_increment=card.minimum_increment,
            draw_amount=card.draw_amount,
            card_type=card.card_type,
            merge_key=merge_key_for(card),
        )


@dataclass(frozen=True)
class MergeResult:
    card_id: str
    gained_amount: float
    new_total: float
    is_new: bool
    message: str


def to_canonical_amount(card: Card, amount: float, unit: str) -> float:
    """Convert a player-entered amount to the card's canonical inventory unit."""
    if not math.isfinite(amount) or amount <= 0:
        raise InventoryError("投入量必须是大于 0 的有效数字（不允许 NaN 或 Infinity）")
    sub = card.substance
    unit = unit.strip().lower()
    if sub is None:
        if unit not in ("张", "个", "1"):
            raise InventoryError("该卡按张数使用")
        return amount
    if sub.phase == "s":
        if unit == "g":
            return amount
        if unit == "mol":
            return amount * sub.molar_mass
        raise InventoryError(f"固体卡只允许 g 或 mol，不能使用 {unit}")
    if sub.phase == "aq":
        if unit == "ml":
            return amount
        if unit == "l":
            return amount * 1000.0
        raise InventoryError(f"溶液卡只允许 mL 或 L，不能使用 {unit}")
    if sub.phase == "g":
        if unit == "mol":
            return amount
        raise InventoryError(f"气体卡只允许 mol，不能使用 {unit}")
    raise InventoryError(f"不支持的卡牌相态: {sub.phase}")


def validate_increment(card: Card, canonical_amount: float) -> None:
    """Ensure the amount is a valid multiple of the card's minimum increment."""
    step = card.minimum_increment
    if step <= 0:
        return
    if not math.isfinite(canonical_amount):
        raise InventoryError("投入量必须是有效数字（不允许 NaN 或 Infinity）")
    ratio = canonical_amount / step
    if abs(ratio - round(ratio)) > 1e-5:
        raise InventoryError(f"投入量必须符合最小刻度 {step:g} {card.amount_unit}")


class PlayerInventory:
    """Authoritative inventory state for one player."""

    def __init__(self, entries: Optional[Dict[str, InventoryEntry]] = None):
        self.entries: Dict[str, InventoryEntry] = entries or {}

    def clone(self) -> "PlayerInventory":
        return deepcopy(self)

    @staticmethod
    def _find_by_merge_key(inventory: "PlayerInventory", card: Card) -> Optional[InventoryEntry]:
        key = merge_key_for(card)
        for entry in inventory.entries.values():
            if entry.merge_key == key:
                return entry
        return None

    def add_card(self, card: Card, cards: Dict[str, Card], amount: float | None = None) -> MergeResult:
        """Merge drawn cards into an existing compatible stack or create a new one."""
        gained = card.draw_amount if amount is None else float(amount)
        if gained <= 0:
            raise InventoryError("获得数量必须大于 0")
        existing = self._find_by_merge_key(self, card)
        if existing is not None:
            before = existing.available_amount
            existing.available_amount = round(before + gained, 8)
            canonical_card = cards[existing.card_id]
            unit = existing.amount_unit
            gained_text = format_inventory_amount(gained, unit)
            total_text = format_inventory_amount(existing.available_amount, unit)
            message = f"获得 {canonical_card.name} +{gained_text}，当前库存 {total_text}。"
            return MergeResult(card.id, gained, existing.available_amount, False, message)

        entry = InventoryEntry.from_card(card, gained)
        self.entries[card.id] = entry
        noun = "物质卡" if card.card_type == "substance" else "卡牌"
        gained_text = format_inventory_amount(gained, card.amount_unit)
        message = f"获得新{noun}：{card.name} +{gained_text}。"
        return MergeResult(card.id, gained, entry.available_amount, True, message)

    def get(self, card_id: str) -> Optional[InventoryEntry]:
        return self.entries.get(card_id)

    def available(self, card_id: str) -> float:
        entry = self.entries.get(card_id)
        return entry.available_amount if entry else 0.0

    def has_card(self, card_id: str) -> bool:
        entry = self.entries.get(card_id)
        return entry is not None and entry.available_amount > EPS

    def consume(self, card: Card, canonical_amount: float | None = None) -> float:
        """Deduct stock after a successful unified settlement."""
        entry = self._find_by_merge_key(self, card) or self.entries.get(card.id)
        if entry is None or entry.available_amount <= EPS:
            raise InventoryError(f"库存不足：没有 {card.name}")
        amount = entry.available_amount if canonical_amount is None else float(canonical_amount)
        if amount <= EPS:
            raise InventoryError("扣除量必须大于 0")
        if amount > entry.available_amount + 1e-6:
            raise InventoryError(f"库存不足：{card.name} 剩余 {entry.available_amount:g} {entry.amount_unit}")
        entry.available_amount = max(0.0, round(entry.available_amount - amount, 8))
        if entry.available_amount <= EPS:
            self.entries.pop(entry.card_id, None)
        return entry.available_amount

    def card_count(self) -> int:
        """Number of distinct card types currently held."""
        return len(self.entries)

    def snapshot(self) -> Dict[str, float]:
        return {cid: entry.available_amount for cid, entry in self.entries.items()}

    def restore(self, snapshot: Dict[str, float], cards: Dict[str, Card]) -> None:
        """Roll back to a pre-settlement snapshot."""
        self.entries = {}
        for cid, amount in snapshot.items():
            if cid not in cards or amount <= EPS:
                continue
            entry = InventoryEntry.from_card(cards[cid], amount)
            self.entries[cid] = entry
