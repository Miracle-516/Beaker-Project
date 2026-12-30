"""Game orchestration: inventory, automatic round-start draws, simultaneous unified settlement."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Tuple

from .beaker import BeakerState
from .cards import Card, load_cards
from .engine import ReactionEngine, ReactionReport
from .inventory import InventoryError, PlayerInventory, to_canonical_amount, validate_increment
from .operations import OperationError, apply_substance_card, execute_operation
from .ph import EquilibriumSolver
from .reaction import load_reactions
from .rng import SeededRNG
from .species import display_formula
from .tasks import HoldProgress, Task, load_tasks
from .units import MAX_LIQUID_VOLUME_L, amount_from_input, ml_to_l
from .validator import MaterialLedger, MassBalanceValidator

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
INITIAL_HAND_SIZE = 10
INITIAL_WATER_VOLUME_L = 0.100
MAX_ROUNDS = 20


class GameActionError(ValueError):
    """Raised when a submitted action or draw is illegal."""


@dataclass
class DrawResult:
    player_id: str
    card_id: str
    card_name: str
    gained_amount: float
    unit: str
    new_total: float
    is_new: bool
    message: str


@dataclass
class Player:
    id: str
    inventory: PlayerInventory = field(default_factory=PlayerInventory)
    task: Task | None = None
    drawn_this_round: bool = False           # 本轮自动摸牌是否已发放（兼容标记，不再限制主动摸牌）
    no_operation_active: bool = False       # 本轮操作卡禁用（已生效的惩罚）
    no_operation_next_round: bool = False   # 下轮操作卡禁用（本轮结算刚触发的惩罚）
    last_draw: Dict | None = None            # 本轮自动摸牌结果（含 round 字段）
    last_action_summary: str = "本轮不出牌"

    def has_card(self, card_id: str) -> bool:
        return self.inventory.has_card(card_id)


@dataclass
class Action:
    """One player's simultaneous decision for a round (inventory card ids)."""

    substance_card_id: str | None = None
    substance_amount: float | None = None
    substance_unit: str | None = None
    operation_card_id: str | None = None
    operation_type: str | None = None       # "reintroduce" uses no operation card
    operation_params: Dict = field(default_factory=dict)
    condition_card_ids: List[str] = field(default_factory=list)

    @classmethod
    def empty(cls) -> "Action":
        return cls()

    def all_card_ids(self) -> List[str]:
        ids: List[str] = []
        if self.substance_card_id:
            ids.append(self.substance_card_id)
        if self.operation_card_id:
            ids.append(self.operation_card_id)
        ids.extend(self.condition_card_ids)
        return ids


@dataclass
class RoundResult:
    round_no: int
    actions: Dict[str, Dict]
    substance_results: List[str]
    operation_results: List[str]
    reaction_report: ReactionReport
    task_status: Dict
    winner: str | None
    win_reason: str
    ph_display: str
    conservation: str = "通过"


class Game:
    """Local, deterministic, two-player-capable core game."""

    def __init__(
        self,
        cards: Dict[str, Card] | None = None,
        reactions=None,
        tasks: Dict[str, Task] | None = None,
        seed: int | None = None,
        task_id: str = "T01",
        human_role: str = "attacker",
    ):
        self.cards = cards or load_cards(DATA_DIR / "cards.json")
        self.reactions = reactions or load_reactions(DATA_DIR / "reactions.json")
        self.tasks = tasks or load_tasks(DATA_DIR / "tasks.json")
        self.engine = ReactionEngine(self.reactions)
        self.ph_solver = EquilibriumSolver()
        self.rng = SeededRNG(seed)
        self.seed = seed
        self.round_no = 1
        self.max_rounds = MAX_ROUNDS

        # Initial beaker: 100 mL pure water at 25 °C, pH 7.00, no solutes/solids/gases.
        self.beaker = BeakerState(liquid_volume=INITIAL_WATER_VOLUME_L, temperature=25.0)
        self.beaker.set_storage("player", [])
        self.beaker.set_storage("bot", [])

        if task_id not in self.tasks:
            raise ValueError(f"未知任务: {task_id}")
        self.task = self.tasks[task_id]
        if human_role not in ("attacker", "defender"):
            raise ValueError("human_role 必须是 attacker 或 defender")
        self.human_role = human_role
        attacker_id = "player" if human_role == "attacker" else "bot"
        defender_id = "bot" if human_role == "attacker" else "player"
        self.players: Dict[str, Player] = {
            "player": Player("player", task=self.task if attacker_id == "player" else None),
            "bot": Player("bot", task=self.task if attacker_id == "bot" else None),
        }
        self.attacker_id = attacker_id
        self.defender_id = defender_id
        self.hold = HoldProgress()
        self.winner: str | None = None
        self.win_reason = ""
        self.history: List[RoundResult] = []

        # Exclude only cards that directly provide the current task's target
        # product(s). Reactant cards remain in the pool; the master card catalog
        # is untouched so other tasks are unaffected.
        self._excluded_draw_card_ids = self.excluded_draw_card_ids(self.cards, self.task)
        self._draw_pool: List[Card] = [
            c for c in self.cards.values()
            if c.draw_weight > 0 and c.id not in self._excluded_draw_card_ids
        ]
        self._draw_weights: List[int] = [c.draw_weight for c in self._draw_pool]
        for pid in ("player", "bot"):
            self._initial_deal(pid)
        # Round 1 starts with one automatic card for each side, after the 10
        # distinct initial cards. Bound to game/round state, never to API reads.
        self._auto_draw_round_start()

        self.ph_solver.solve(self.beaker)

    @staticmethod
    def target_product_keys(task: Task) -> set[tuple[str, str]]:
        """(canonical species, phase) pairs that are positive task targets."""
        keys = {(t.species, t.required_phase) for t in task.targets if t.minimum_amount > 0}
        if task.minimum_amount > 0:
            keys.add((task.target_species, task.required_phase))
        return keys

    @classmethod
    def excluded_draw_card_ids(cls, cards: Dict[str, Card], task: Task) -> set[str]:
        """Cards whose dissolution/ionization yields directly satisfy all positive targets.

        A card is excluded only when it directly provides the whole target product
        set. Cards supplying just one ion or a reaction precursor stay available.
        """
        required = cls.target_product_keys(task)
        if not required:
            return set()
        excluded: set[str] = set()
        for card in cards.values():
            sub = card.substance
            if sub is None or card.draw_weight <= 0:
                continue
            yields = {(y.species, y.phase) for y in sub.yields}
            if required.issubset(yields):
                excluded.add(card.id)
        return excluded

    def _pick_card(self) -> Card:
        return self.rng.choices(self._draw_pool, weights=self._draw_weights, k=1)[0]

    def _initial_deal(self, player_id: str) -> None:
        """Deal distinct starting inventory entries so the opening hand is varied."""
        pool = list(self._draw_pool)
        weights = list(self._draw_weights)
        player = self.players[player_id]
        for _ in range(min(INITIAL_HAND_SIZE, len(pool))):
            card = self.rng.choices(pool, weights=weights, k=1)[0]
            idx = pool.index(card)
            pool.pop(idx)
            weights.pop(idx)
            player.inventory.add_card(card, self.cards)

    def _auto_draw(self, player_id: str) -> DrawResult:
        """Deal one automatic card to one side; only called by Game at round start."""
        card = self._pick_card()
        player = self.players[player_id]
        result = player.inventory.add_card(card, self.cards)
        player.drawn_this_round = True
        draw_info = {
            "round": self.round_no,
            "card_id": card.id,
            "card_name": card.name,
            "gained_amount": result.gained_amount,
            "unit": card.amount_unit,
            "new_total": result.new_total,
            "is_new": result.is_new,
            "message": result.message,
            "card_type": card.card_type,
            "auto": True,
        }
        player.last_draw = draw_info
        return DrawResult(player_id, card.id, card.name, result.gained_amount,
                          card.amount_unit, result.new_total, result.is_new, result.message)

    def _auto_draw_round_start(self) -> None:
        """Deal exactly one card to each side at the start of the current round."""
        if self.winner is not None:
            return
        for pid in ("player", "bot"):
            self._auto_draw(pid)

    def draw(self, player_id: str) -> DrawResult:
        """Active draw was removed in V0.1.2; the core deals cards at round start."""
        raise GameActionError("v0.1.2 已取消主动摸牌，每回合开始时双方各自动获得 1 张牌")

    def clone_for_simulation(self) -> "Game":
        """Private copy of the mutable game state.

        Card, reaction and task catalogs are immutable and therefore shared;
        only mutable state (beaker, inventories, task progress, round counter)
        is copied, which keeps bot simulations cheap.
        """
        clone = copy.copy(self)
        clone.players = {}
        for pid, p in self.players.items():
            clone.players[pid] = Player(
                id=p.id,
                inventory=copy.deepcopy(p.inventory),
                task=p.task,
                drawn_this_round=p.drawn_this_round,
                no_operation_active=p.no_operation_active,
                no_operation_next_round=p.no_operation_next_round,
                last_draw=copy.deepcopy(p.last_draw),
                last_action_summary=p.last_action_summary,
            )
        clone.beaker = self.beaker.clone()
        clone.hold = copy.deepcopy(self.hold)
        clone.history = list(self.history)
        clone.winner = self.winner
        clone.win_reason = self.win_reason
        clone.round_no = self.round_no
        clone.rng = self.rng.clone()
        clone._draw_pool = list(self._draw_pool)
        clone._draw_weights = list(self._draw_weights)
        clone._excluded_draw_card_ids = set(self._excluded_draw_card_ids)
        return clone

    def inventory_view(self, player_id: str) -> List[Dict]:
        """Authoritative inventory view for the owner only."""
        result = []
        for card_id, entry in sorted(self.players[player_id].inventory.entries.items()):
            card = self.cards[card_id]
            sub = card.substance
            result.append({
                "card_id": card_id,
                "name": card.name,
                "card_type": card.card_type,
                "element_label": card.element_label,
                "description": card.description,
                "risk_level": card.risk_level,
                "display": card.display,
                "formula": sub.display_formula if sub else None,
                "phase": sub.phase if sub else None,
                "category": sub.category if sub else None,
                "concentration": sub.concentration if sub else None,
                "molar_mass": sub.molar_mass if sub else None,
                "substance_id": card.substance_id,
                "available_amount": entry.available_amount,
                "amount_unit": entry.amount_unit,
                "minimum_increment": entry.minimum_increment,
                "draw_amount": entry.draw_amount,
                "default_amount": entry.draw_amount,
                "operation": card.operation,
                "condition_name": card.condition_name,
            })
        return result

    def validate_action(self, player_id: str, action: Action) -> None:
        """Validate an action without touching the official game state.

        Order of the checks (V0.1.1):
          1. card ownership, card type, unit, increment and remaining stock
          2. operation slot and high-risk penalty
          3. this round's substance input is simulated on a private beaker copy
          4. this action's condition and catalyst cards are applied to that copy
          5. only then the operation preconditions are checked, so an operation
             may rely on the conditions played in the same action
        """
        player = self.players[player_id]
        ids = action.all_card_ids()
        if len(ids) != len(set(ids)):
            raise GameActionError("同一张卡牌不能重复使用")

        # 1) Substance card: ownership, type, amount, unit, increment, stock.
        substance_card = None
        substance_moles = 0.0
        substance_volume_l = 0.0
        if action.substance_card_id:
            card_id = action.substance_card_id
            if not player.has_card(card_id):
                raise GameActionError("物质不足：库存中没有该卡牌")
            substance_card = self.cards[card_id]
            if substance_card.card_type != "substance":
                raise GameActionError("该卡不是物质卡")
            if substance_card.risk_level == "forbidden":
                raise GameActionError("该物质为 forbidden，不允许使用")
            if action.substance_amount is None or action.substance_amount <= 0:
                raise GameActionError("物质投入量必须大于 0")
            unit = (action.substance_unit or substance_card.amount_unit).strip().lower()
            try:
                canonical_substance_amount = to_canonical_amount(
                    substance_card, action.substance_amount, unit
                )
                validate_increment(substance_card, canonical_substance_amount)
            except InventoryError as exc:
                raise GameActionError(str(exc)) from exc
            if canonical_substance_amount > player.inventory.available(card_id) + 1e-6:
                raise GameActionError(
                    f"库存不足：{substance_card.name} 剩余 {player.inventory.available(card_id):g} "
                    f"{substance_card.amount_unit}，本次需要 {canonical_substance_amount:g} {substance_card.amount_unit}"
                )
            sub = substance_card.substance
            try:
                moles = amount_from_input(action.substance_amount, unit, sub.molar_mass, sub.concentration)
            except ValueError as exc:
                raise GameActionError(str(exc)) from exc
            if unit in ("ml", "l"):
                volume_l = ml_to_l(action.substance_amount) if unit == "ml" else action.substance_amount
                if volume_l > MAX_LIQUID_VOLUME_L + 1e-9:
                    raise GameActionError(f"液体体积超过容器上限 {MAX_LIQUID_VOLUME_L:g} L")
                substance_volume_l = volume_l
            if moles <= 0:
                raise GameActionError("物质投入量换算结果必须大于 0")
            substance_moles = moles

        # 2) Operation card: ownership and type.
        operation_card = None
        if action.operation_card_id:
            if not player.has_card(action.operation_card_id):
                raise GameActionError("库存中没有该操作卡")
            operation_card = self.cards[action.operation_card_id]
            if operation_card.card_type != "operation":
                raise GameActionError("该卡不是操作卡")
        if action.operation_type == "reintroduce":
            if action.operation_card_id:
                raise GameActionError("重新投入暂存物不需要操作卡，仅消耗操作卡名额")
            if not self.beaker.get_storage(player_id):
                raise GameActionError("操作对象不存在：暂存区为空")
        elif action.operation_type:
            raise GameActionError("使用操作必须指定库存中的操作卡")

        # 3) Condition / catalyst cards: ownership and type.
        condition_entries: List[Tuple[Card, str]] = []
        for card_id in action.condition_card_ids:
            if not player.has_card(card_id):
                raise GameActionError("库存中没有该条件/催化剂卡")
            card = self.cards[card_id]
            if card.card_type not in ("condition", "catalyst"):
                raise GameActionError("只有条件卡和催化剂卡可以作为附加条件使用")
            condition_entries.append((card, player_id))

        # 4) Operation slot and high-risk penalty.
        uses_operation = operation_card is not None or action.operation_type == "reintroduce"
        if uses_operation and (player.no_operation_active or player.no_operation_next_round):
            raise GameActionError("高风险惩罚：本轮无法使用操作卡")

        # 5) Probe beaker: substance input, then conditions, then the operation.
        probe = self.beaker.clone()
        if substance_card is not None:
            apply_substance_card(probe, substance_card, substance_moles, substance_volume_l, MaterialLedger())
        self._apply_condition_cards(probe, condition_entries)
        if operation_card is not None:
            params = action.operation_params or self._default_operation_params(operation_card.operation)
            try:
                execute_operation(probe, player_id, operation_card.operation, params,
                                  MaterialLedger(), self.round_no, self.cards)
            except OperationError as exc:
                raise GameActionError(str(exc)) from exc
        elif action.operation_type == "reintroduce":
            try:
                execute_operation(probe, player_id, "reintroduce", action.operation_params or {},
                                  MaterialLedger(), self.round_no)
            except OperationError as exc:
                raise GameActionError(str(exc)) from exc

    def _apply_condition_cards(self, beaker: BeakerState, entries: List[Tuple[Card, str]]) -> List[str]:
        """Apply condition / catalyst cards to a beaker.

        V0.1.2: each heating or cooling card creates an independent
        temperature effect (+20 / -20 °C, 3 rounds, played round counts as 1).
        Effects stack and cancel additively; the final temperature is derived
        from base 25 °C and all active effects clamped to 5..65 °C. Because both
        sides' cards are collected before application, the outcome is independent
        of submission order and player identity. Ordinary conditions remain
        2 rounds and catalysts remain 1 round.
        """
        messages: List[str] = []
        thermal = [(c, s) for c, s in entries if c.condition_name in BeakerState.THERMAL_CONDITIONS]
        others = [(c, s) for c, s in entries if c.condition_name not in BeakerState.THERMAL_CONDITIONS]
        thermal_parts: List[str] = []
        for card, source in thermal:
            delta = (BeakerState.HEAT_CARD_DELTA_C if card.condition_name == "heated"
                     else BeakerState.COOL_CARD_DELTA_C)
            beaker.add_temperature_effect(
                card_id=card.id, delta=delta, owner=source, card_name=card.name,
                remaining_rounds=BeakerState.TEMPERATURE_EFFECT_ROUNDS,
            )
            thermal_parts.append(f"[{source}] {card.name} {delta:+g} °C（余 {BeakerState.TEMPERATURE_EFFECT_ROUNDS} 轮）")
        if thermal_parts:
            messages.append("温度效果：" + "、".join(thermal_parts) + f"；最终温度 {beaker.temperature:g} °C")
        for card, source in others:
            if not card.condition_name:
                continue
            rounds = 1 if card.card_type == "catalyst" else 2
            beaker.set_condition(card.condition_name, rounds, source=source, persistent=False)
        return messages

    @staticmethod
    def _default_operation_params(operation: str) -> Dict:
        if operation == "filter":
            return {"targets": "all", "destination": "store"}
        if operation in ("dilute", "evaporate", "distill"):
            return {"volume_ml": 50.0}
        if operation == "decant":
            return {"fraction": 0.5}
        if operation == "crystallize":
            return {"salt": "all"}
        return {}

    def _substance_to_moles_and_volume(self, card: Card, amount: float, unit: str):
        sub = card.substance
        volume_l = 0.0
        if unit in ("ml", "l"):
            volume_l = ml_to_l(amount) if unit == "ml" else amount
        moles = amount_from_input(amount, unit, sub.molar_mass, sub.concentration)
        return moles, volume_l

    def _describe_action(self, player_id: str, action: Action) -> Dict:
        parts = []
        if action.substance_card_id:
            card = self.cards[action.substance_card_id]
            parts.append(f"物质卡 {card.display} {action.substance_amount:g} {action.substance_unit}")
        if action.operation_card_id:
            card = self.cards[action.operation_card_id]
            parts.append(f"操作卡 {card.name} {action.operation_params or ''}")
        elif action.operation_type == "reintroduce":
            parts.append(f"重新投入暂存物 {action.operation_params}")
        for card_id in action.condition_card_ids:
            parts.append(f"条件/催化剂 {self.cards[card_id].name}")
        summary = "；".join(parts) if parts else "本轮不出牌"
        self.players[player_id].last_action_summary = summary
        return {"player": player_id, "summary": summary}

    def _resolve(self, actions: Dict[str, Action], tick: bool = True) -> RoundResult:
        """Resolve one round atomically.

        The whole settlement runs on a private copy of the game: substance
        input, condition cards, operations, reaction settlement, pH update,
        task progress, conservation checks and inventory deduction. Only after
        every step succeeded is the result committed to the official state, so
        a failed settlement leaves no partial modification behind.
        """
        work = self.clone_for_simulation()
        result = work._settle(actions, tick=tick)
        if tick:
            self._adopt(work)
        return result

    def _adopt(self, other: "Game") -> None:
        """Commit a successfully settled game state coming from a private copy."""
        self.beaker = other.beaker
        self.hold = other.hold
        self.winner = other.winner
        self.win_reason = other.win_reason
        self.round_no = other.round_no
        self.history = other.history
        # Auto draws happen on the work copy; adopt its RNG state so that
        # inventories and future draws stay consistent and reproducible.
        self.rng.setstate(other.rng.state())
        for pid in ("player", "bot"):
            target = self.players[pid]
            source = other.players[pid]
            target.inventory = source.inventory
            target.drawn_this_round = source.drawn_this_round
            target.no_operation_active = source.no_operation_active
            target.no_operation_next_round = source.no_operation_next_round
            target.last_draw = source.last_draw
            target.last_action_summary = source.last_action_summary

    def _settle(self, actions: Dict[str, Action], tick: bool = True) -> RoundResult:
        """Run one full settlement on this instance.

        The caller guarantees that this instance is a private copy, therefore a
        raised exception simply discards every partial change.
        """
        for pid in ("player", "bot"):
            self.validate_action(pid, actions[pid])

        ledger = MaterialLedger()
        state_before = self.beaker.clone()
        substance_results: List[str] = []
        operation_results: List[str] = []
        condition_messages: List[str] = []
        revealed: Dict[str, Dict] = {}
        contributed_species: Dict[str, set[str]] = {"player": set(), "bot": set()}
        consumed_cards: Dict[str, List[str]] = {"player": [], "bot": []}

        for pid in ("player", "bot"):
            revealed[pid] = self._describe_action(pid, actions[pid])

        # 1. Both substance cards enter the beaker simultaneously
        for pid in ("player", "bot"):
            action = actions[pid]
            if action.substance_card_id:
                card = self.cards[action.substance_card_id]
                unit = (action.substance_unit or card.amount_unit).lower()
                moles, volume_l = self._substance_to_moles_and_volume(card, action.substance_amount, unit)
                result = apply_substance_card(self.beaker, card, moles, volume_l, ledger)
                substance_results.append(f"[{pid}] {result.message}")
                for y in card.substance.yields:
                    contributed_species[pid].add(y.species)

        # 2. Condition / catalyst cards from both players are collected first and
        #    applied together, so that conflicting thermal conditions are
        #    resolved symmetrically instead of by submission order.
        condition_entries: List[Tuple[Card, str]] = []
        for pid in ("player", "bot"):
            for card_id in actions[pid].condition_card_ids:
                card = self.cards[card_id]
                condition_entries.append((card, pid))
                consumed_cards[pid].append(card_id)
        condition_messages = self._apply_condition_cards(self.beaker, condition_entries)

        # 3. Operations: canonical order alternates by round parity
        op_order = ("player", "bot") if self.round_no % 2 == 1 else ("bot", "player")
        for pid in op_order:
            action = actions[pid]
            if action.operation_card_id:
                card = self.cards[action.operation_card_id]
                params = action.operation_params or self._default_operation_params(card.operation)
                try:
                    result = execute_operation(
                        self.beaker, pid, card.operation, params, ledger, self.round_no, self.cards
                    )
                    operation_results.append(f"[{pid}] {result.message}")
                    consumed_cards[pid].append(card.id)
                except OperationError as exc:
                    operation_results.append(f"[{pid}] 操作被拒绝：{exc}")
            elif action.operation_type == "reintroduce":
                result = execute_operation(
                    self.beaker, pid, "reintroduce", action.operation_params or {},
                    ledger, self.round_no, self.cards
                )
                operation_results.append(f"[{pid}] {result.message}")

        # 4. Reaction settlement (includes gas escape and overflow)
        report = self.engine.resolve(self.beaker, ledger, self.round_no)
        for message in condition_messages:
            report.messages.append(message)
        self.ph_solver.solve(self.beaker)

        # 5. Abstract high-risk penalties
        for flag in report.risk_flags:
            if flag["risk_level"] == "high_risk" and flag.get("penalty") == "next_round_no_operation":
                reaction = self.engine.by_id[flag["reaction_id"]]
                for pid in ("player", "bot"):
                    if any(e.species in contributed_species[pid] for e in reaction.reactants):
                        self.players[pid].no_operation_next_round = True
                report.messages.append("高风险标签触发：相关操作者下一轮无法使用操作卡")

        # 6. Task hold progress
        met, reasons, _ = self.task.evaluate(self.beaker)
        self.hold.update(met, self.task.hold_rounds)
        task_status = {
            "met_now": met,
            "reasons": reasons,
            "state": self.hold.state,
            "hold_progress": self.hold.hold_progress,
            "hold_rounds": self.task.hold_rounds,
        }
        if self.hold.state == "won":
            self.winner = self.attacker_id
            self.win_reason = f"进攻方完成任务「{self.task.name}」并维持 {self.task.hold_rounds} 回合"

        # 7. Global conservation check before committing inventory changes
        MassBalanceValidator.validate_transition(state_before, self.beaker, ledger)

        # 8. Commit inventory deduction only after successful unified settlement
        for pid in ("player", "bot"):
            action = actions[pid]
            inventory = self.players[pid].inventory
            for card_id in consumed_cards[pid]:
                inventory.consume(self.cards[card_id], 1.0)
            if action.substance_card_id:
                card = self.cards[action.substance_card_id]
                unit = (action.substance_unit or card.amount_unit).lower()
                inventory.consume(card, to_canonical_amount(card, action.substance_amount, unit))

        # 9. Advance round only when tick=True (simulations never draw or tick):
        # promote penalties, decrement independent temperature effects and
        # ordinary conditions, then deal exactly one automatic card to each side
        # if the game has not ended.
        if tick:
            self.round_no += 1
            if self.winner is None and self.round_no > self.max_rounds:
                self.winner = self.defender_id
                self.win_reason = f"达到最大回合数 {self.max_rounds}，防守方阻止任务获胜"
            if self.winner is None:
                for pid in ("player", "bot"):
                    self.players[pid].no_operation_active = self.players[pid].no_operation_next_round
                    self.players[pid].no_operation_next_round = False
                    self.players[pid].drawn_this_round = False
                    self.players[pid].last_draw = None
                self.beaker.tick_conditions()
                self.beaker.tick_temperature_effects()
                self._auto_draw_round_start()

        result = RoundResult(
            round_no=self.round_no - 1 if tick else self.round_no,
            actions=revealed,
            substance_results=substance_results,
            operation_results=operation_results,
            reaction_report=report,
            task_status=task_status,
            winner=self.winner,
            win_reason=self.win_reason,
            ph_display=self.beaker.ph.display if self.beaker.ph else "暂不支持精确计算",
            conservation="通过",  # 仅在 validate_transition 通过后到达此处
        )
        if tick:
            self.history.append(result)
        return result

    def submit_round(self, actions: Dict[str, Action]) -> RoundResult:
        if self.winner is not None:
            raise GameActionError("对局已结束")
        return self._resolve(actions, tick=True)

    def simulated_game(self, actions: Dict[str, Action]) -> tuple["Game", RoundResult]:
        clone = self.clone_for_simulation()
        result = clone._settle(actions, tick=False)
        return clone, result

    def simulate(self, actions: Dict[str, Action]) -> RoundResult:
        _, result = self.simulated_game(actions)
        return result

    def last_result(self) -> RoundResult | None:
        return self.history[-1] if self.history else None

    @staticmethod
    def _storage_summary(items) -> List[Dict]:
        return [
            {"display": display_formula(it.species), "species": it.species,
             "amount": it.amount, "mass_g": it.mass_g}
            for it in items
        ]

    @property
    def display_round(self) -> int:
        """Round number shown to the player; never beyond the round limit."""
        return min(self.round_no, self.max_rounds)

    def state_dict(self) -> Dict:
        """Client state. Opponent's hidden inventory contents are never exposed."""
        return {
            "round": self.display_round,
            "round_no": self.round_no,
            "max_rounds": self.max_rounds,
            "seed": self.seed,
            "human_role": self.human_role,
            "attacker_id": self.attacker_id,
            "defender_id": self.defender_id,
            "winner": self.winner,
            "win_reason": self.win_reason,
            "task": self.task.to_dict(self.hold),
            "draw_pool_excluded": sorted(self._excluded_draw_card_ids),
            "beaker": self.beaker.to_dict(include_storage_owner="player"),
            "players": {
                "player": {
                    "id": "player",
                    "name": "玩家",
                    "role": "进攻方" if self.attacker_id == "player" else "防守方",
                    "card_count": self.players["player"].inventory.card_count(),
                    "drawn_this_round": self.players["player"].drawn_this_round,
                    "last_draw": self.players["player"].last_draw,
                    "last_action_summary": self.players["player"].last_action_summary,
                    "storage_summary": self._storage_summary(self.beaker.get_storage("player")),
                    "inventory": self.inventory_view("player"),
                    "no_operation_active": self.players["player"].no_operation_active,
                    "no_operation_next_round": self.players["player"].no_operation_next_round,
                },
                "bot": {
                    "id": "bot",
                    "name": "机器人",
                    "role": "进攻方" if self.attacker_id == "bot" else "防守方",
                    "card_count": self.players["bot"].inventory.card_count(),
                    "drawn_this_round": self.players["bot"].drawn_this_round,
                    "last_draw": {"message": "摸牌 1 张", "round": self.players["bot"].last_draw.get("round")}
                    if self.players["bot"].last_draw else None,
                    "last_action_summary": self.players["bot"].last_action_summary,
                    "storage_summary": self._storage_summary(self.beaker.get_storage("bot")),
                    "no_operation_active": self.players["bot"].no_operation_active,
                    "no_operation_next_round": self.players["bot"].no_operation_next_round,
                },
            },
            "hands": {"player": self.inventory_view("player")},
            "penalties": {
                pid: {
                    "no_operation_active": p.no_operation_active,
                    "no_operation_next_round": p.no_operation_next_round,
                }
                for pid, p in self.players.items()
            },
            "last_round": self._serialize_round(self.last_result()),
            "history": [self._serialize_round(r) for r in self.history[-12:]],
        }

    @staticmethod
    def _serialize_round(result: RoundResult | None) -> Dict | None:
        if result is None:
            return None
        return {
            "round_no": result.round_no,
            "actions": result.actions,
            "substance_results": result.substance_results,
            "operation_results": result.operation_results,
            "reactions": result.reaction_report.to_dict(),
            "task_status": result.task_status,
            "winner": result.winner,
            "win_reason": result.win_reason,
            "ph_display": result.ph_display,
            "conservation": result.conservation,
        }
