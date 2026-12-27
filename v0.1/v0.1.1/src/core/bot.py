"""Local rule-driven bot (no LLM, no network, reproducible with fixed seed)."""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass, field
from typing import Dict, List, Tuple

from .cards import Card
from .game import Action, Game, GameActionError
from .inventory import to_canonical_amount, validate_increment
from .operations import SELF_CONTAINED_OPERATIONS
from .rng import SeededRNG
from .units import EPS
from .validator import ConservationError

logger = logging.getLogger("beaker.bot")

DIFFICULTIES = ("easy", "normal", "hard")
# Heating / cooling condition names. Operations that carry their own process
# (evaporation, distillation, crystallization) never need them as a partner.
THERMAL_CONDITIONS = ("heated", "cooled")


@dataclass
class ScoredAction:
    action: Action
    score: float
    result: object = None
    after_game: Game | None = None


class Bot:
    """Heuristic action selector with three local difficulty levels."""

    def __init__(self, difficulty: str = "normal", seed: int | None = None):
        if difficulty not in DIFFICULTIES:
            raise ValueError(f"未知难度: {difficulty}")
        self.difficulty = difficulty
        self.rng = SeededRNG(seed)
        self.last_decision: Dict = {}

    def choose_draw(self, game: Game, player_id: str = "bot") -> bool:
        """Decide whether to take the single free draw allowed this round."""
        return game.winner is None and not game.players[player_id].drawn_this_round

    @staticmethod
    def _opponent_of(player_id: str) -> str:
        return "player" if player_id == "bot" else "bot"

    def choose_action(self, game: Game, player_id: str = "bot") -> Action:
        opponent_id = self._opponent_of(player_id)
        role = "进攻方" if player_id == game.attacker_id else "防守方"
        candidates = self._enumerate_actions(game, player_id)
        # Three distinct counters are kept so that the debug log can never show
        # an impossible relation between them:
        #   enumerated_count - actions produced by the initial enumeration
        #   expanded_count    - actions produced by the combination expansion
        #   legal_count       - candidates that passed validation and were scored
        enumerated_count = len(candidates)
        enumerated_keys = {self._action_key(action) for action in candidates}
        expanded_count = 0
        rejected: Counter = Counter()

        def try_score(action: Action) -> ScoredAction | None:
            try:
                game.validate_action(player_id, action)
                after_game, result = game.simulated_game({player_id: action, opponent_id: Action.empty()})
            except (GameActionError, ConservationError, ValueError, KeyError) as exc:
                rejected[f"{type(exc).__name__}: {exc}"] += 1
                return None
            return ScoredAction(
                action, self._evaluate(game, after_game, result, player_id, action=action),
                result=result, after_game=after_game
            )

        scored: List[ScoredAction] = []
        for action in candidates:
            item = try_score(action)
            if item is not None:
                scored.append(item)

        if not scored:
            top_reasons = "；".join(f"{reason} ×{count}" for reason, count in rejected.most_common(3)) or "库存为空"
            reason = (
                f"[Bot/{self.difficulty}/{role}] 第 {game.round_no} 轮不出牌："
                f"初始枚举 {enumerated_count} 个候选，无合法行动。原因：{top_reasons}"
                f"（模拟范围：仅机器人单方行动，对手视为不出牌）"
            )
            self._record_decision(game, player_id, role, Action.empty(), None, None,
                                  enumerated_count, 0, enumerated_count, 0, reason)
            logger.debug(reason)
            return Action.empty()

        scored.sort(key=lambda item: (-item.score, self._action_key(item.action)))
        top = scored[:8]

        if self.difficulty != "easy":
            expanded = self._expand(game, player_id, top)
            expanded_count = len(expanded)
            for action in expanded:
                key = self._action_key(action)
                if key in enumerated_keys:
                    continue
                enumerated_keys.add(key)
                item = try_score(action)
                if item is not None:
                    scored.append(item)
            scored.sort(key=lambda item: (-item.score, self._action_key(item.action)))
            top = scored[:10]

        legal_count = len(scored)
        total_candidates = len(enumerated_keys)

        best = top[0]
        if self.difficulty == "hard":
            best_score = float("-inf")
            for candidate in top:
                try:
                    after_game, result = game.simulated_game(
                        {player_id: candidate.action, opponent_id: Action.empty()}
                    )
                except Exception:
                    continue
                replies = self._enumerate_actions(after_game, opponent_id, limit=10)
                worst = self._evaluate(game, after_game, result, player_id, action=candidate.action)
                for reply in replies:
                    try:
                        after_game.validate_action(opponent_id, reply)
                        next_game, next_result = after_game.simulated_game(
                            {player_id: Action.empty(), opponent_id: reply}
                        )
                    except Exception:
                        continue
                    worst = min(worst, self._evaluate(game, next_game, next_result, player_id, action=reply))
                if worst > best_score:
                    best_score = worst
                    best = candidate

        goal = ("优先完成任务" if role == "进攻方" else "优先阻止任务/破坏目标产物")
        detail = self._decision_details(game, best.after_game or game, best.result, player_id, role)
        extra = ""
        if best.action == Action.empty():
            extra = "；虽有合法行动，但其评分均不优于不出牌（避免替对手推进任务或空耗卡牌）"
        reason = (
            f"[Bot/{self.difficulty}/{role}] 第 {game.round_no} 轮选择「{self._describe(best.action, game)}」："
            f"{goal}「{game.task.name}」；{detail}；评分 {best.score:.2f}，"
            f"初始枚举 {enumerated_count} 个候选，扩展新增 {expanded_count} 个，共 {total_candidates} 个，"
            f"通过校验 {legal_count} 个{extra}"
            f"（模拟范围：仅机器人单方行动，对手视为不出牌，非实际结算结果）"
        )
        self._record_decision(game, player_id, role, best.action, best.score, best.result,
                              enumerated_count, expanded_count, total_candidates, legal_count, reason)
        logger.debug(reason)
        return best.action

    @staticmethod
    def _describe(action: Action, game: Game) -> str:
        parts = []
        if action.substance_card_id:
            card = game.cards[action.substance_card_id]
            parts.append(f"投入 {card.display} {action.substance_amount:g} {action.substance_unit}")
        if action.operation_card_id:
            parts.append(f"操作 {game.cards[action.operation_card_id].name}")
        elif action.operation_type == "reintroduce":
            parts.append("重新投入暂存物")
        if action.condition_card_ids:
            parts.append("条件 " + "、".join(game.cards[cid].name for cid in action.condition_card_ids))
        return "；".join(parts) if parts else "不出牌"

    def _decision_details(self, before: Game, after: Game, result, player_id: str, role: str) -> str:
        deltas = []
        for target in after.task.targets:
            b = self._target_amount(before.beaker, target)
            a = self._target_amount(after.beaker, target)
            if abs(a - b) > EPS or (target.minimum_amount > 0 and a >= target.minimum_amount):
                deltas.append(f"{target.display} {b:.4f}→{a:.4f} mol")
        notes = []
        if deltas:
            notes.append("目标变化 " + "，".join(deltas))
        if result is not None:
            applied = [a["reaction_id"] for a in result.reaction_report.applied]
            if applied:
                notes.append("触发反应 " + "、".join(applied))
            if result.reaction_report.risk_flags:
                notes.append("风险 " + "、".join(f["risk_level"] for f in result.reaction_report.risk_flags))
        if before.hold.state != after.hold.state:
            notes.append(f"维持状态 {before.hold.state}→{after.hold.state}")
        elif before.hold.hold_progress != after.hold.hold_progress:
            notes.append(f"维持进度 {before.hold.hold_progress}→{after.hold.hold_progress}")
        if not notes:
            notes.append("烧杯状态无显著变化")
        return "；".join(notes)

    def _record_decision(
        self, game: Game, player_id: str, role: str, action: Action,
        score: float | None, result,
        enumerated: int, expanded: int, total: int, legal: int, reason: str
    ) -> None:
        self.last_decision = {
            "player_id": player_id,
            "role": role,
            "difficulty": self.difficulty,
            "round_no": game.round_no,
            "task_id": game.task.task_id,
            "action_summary": self._describe(action, game),
            "is_empty": action == Action.empty(),
            "score": score,
            # Counting convention: enumerated = initial enumeration,
            # expanded = candidates added by the combination expansion,
            # total = all candidates considered, legal = candidates that
            # passed validation. legal <= total always holds.
            "candidates": enumerated,
            "enumerated_candidates": enumerated,
            "expanded_candidates": expanded,
            "total_candidates": total,
            "legal_candidates": legal,
            "simulation_scope": "仅模拟机器人单方行动，对手视为不出牌；不代表实际结算结果",
            "reason": reason,
            "reactions": [a["reaction_id"] for a in result.reaction_report.applied] if result else [],
        }

    @staticmethod
    def _action_key(action: Action) -> str:
        params = repr(sorted(action.operation_params.items(), key=lambda kv: str(kv[0])))
        return (
            f"{action.substance_card_id}:{action.substance_amount}:{action.substance_unit}|"
            f"{action.operation_card_id}:{action.operation_type}:{params}|"
            f"{sorted(action.condition_card_ids)}"
        )

    def _inventory_cards(self, game: Game, player_id: str) -> Dict[str, Tuple[Card, float]]:
        """Available inventory entries (card_id -> (Card, available_amount))."""
        result: Dict[str, Tuple[Card, float]] = {}
        for card_id, entry in game.players[player_id].inventory.entries.items():
            if entry.available_amount > 0 and card_id in game.cards:
                result[card_id] = (game.cards[card_id], entry.available_amount)
        return result

    def _substance_amounts(self, card: Card, available: float) -> List[float]:
        """Candidate input amounts in the card's canonical unit, obeying stock and increment."""
        step = card.minimum_increment
        max_steps = int(available / step + 1e-6)
        if max_steps <= 0:
            return []
        desired_steps = set()
        for target in (card.draw_amount, available, available * 0.5):
            desired_steps.add(min(max_steps, max(1, round(target / step))))
        for fraction in (0.25, 0.5, 1.0):
            desired_steps.add(min(max_steps, max(1, int(max_steps * fraction))))
        amounts = []
        for steps in sorted(desired_steps):
            amount = round(steps * step, 6)
            if amount <= available + 1e-6 and amount > 0:
                try:
                    validate_increment(card, amount)
                    to_canonical_amount(card, amount, card.amount_unit)
                    amounts.append(amount)
                except Exception:
                    continue
        return amounts

    def _enumerate_operations(self, game: Game, player_id: str) -> List[Action]:
        ops: List[Action] = []
        for card_id, (card, _) in self._inventory_cards(game, player_id).items():
            if card.card_type != "operation":
                continue
            op = card.operation
            if op == "filter":
                param_sets = [
                    {"targets": "all", "destination": "store"},
                    {"targets": "all", "destination": "discard"},
                ]
            elif op in ("dilute", "evaporate", "distill"):
                param_sets = [{"volume_ml": 50.0}, {"volume_ml": 100.0}]
            elif op == "decant":
                param_sets = [{"fraction": 0.5}]
            elif op == "crystallize":
                param_sets = [{"salt": "all"}]
            else:
                param_sets = [{}]
            for params in param_sets:
                ops.append(Action(operation_card_id=card_id, operation_params=params))
        for index in range(len(game.beaker.get_storage(player_id))):
            ops.append(Action(operation_type="reintroduce", operation_params={"storage_index": index}))
        return ops

    def _condition_options(self, game: Game, player_id: str) -> List[List[str]]:
        options: List[List[str]] = [[]]
        seen = set()
        for card_id, (card, _) in self._inventory_cards(game, player_id).items():
            if card.card_type in ("condition", "catalyst") and card.condition_name not in seen:
                seen.add(card.condition_name)
                options.append([card_id])
        return options[:6]

    def _enumerate_actions(self, game: Game, player_id: str, limit: int | None = None) -> List[Action]:
        actions: List[Action] = [Action.empty()]
        for card_id, (card, available) in self._inventory_cards(game, player_id).items():
            if card.card_type == "substance":
                for amount in self._substance_amounts(card, available):
                    actions.append(Action(
                        substance_card_id=card_id, substance_amount=amount,
                        substance_unit=card.amount_unit,
                    ))
        actions.extend(self._enumerate_operations(game, player_id))
        return actions[:limit] if limit is not None else actions

    @staticmethod
    def _operation_type(action: Action, game: Game) -> str | None:
        if action.operation_card_id:
            return game.cards[action.operation_card_id].operation
        return action.operation_type

    @staticmethod
    def _is_thermal_condition(card_ids: List[str], game: Game) -> bool:
        return any(game.cards[cid].condition_name in THERMAL_CONDITIONS for cid in card_ids)

    def _expand(self, game: Game, player_id: str, top: List[ScoredAction]) -> List[Action]:
        conditions = self._condition_options(game, player_id)[1:]
        ops = self._enumerate_operations(game, player_id)
        expanded: List[Action] = []
        for scored in top:
            base = scored.action
            base_operation = self._operation_type(base, game)
            # Evaporation / distillation / crystallization carry their own
            # process, so the bot never pairs them with a heating or cooling
            # condition card any more.
            for cond in conditions:
                if base_operation in SELF_CONTAINED_OPERATIONS:
                    continue
                expanded.append(Action(
                    substance_card_id=base.substance_card_id,
                    substance_amount=base.substance_amount,
                    substance_unit=base.substance_unit,
                    operation_card_id=base.operation_card_id,
                    operation_type=base.operation_type,
                    operation_params=dict(base.operation_params),
                    condition_card_ids=cond,
                ))
            for op in ops:
                if op.operation_card_id and base.operation_card_id:
                    continue
                if op.operation_type and base.operation_type:
                    continue
                expanded.append(Action(
                    substance_card_id=base.substance_card_id,
                    substance_amount=base.substance_amount,
                    substance_unit=base.substance_unit,
                    operation_card_id=op.operation_card_id,
                    operation_type=op.operation_type,
                    operation_params=dict(op.operation_params),
                    condition_card_ids=list(base.condition_card_ids),
                ))
        for cond in conditions:
            for op in ops[:4]:
                op_type = self._operation_type(op, game)
                if op_type in SELF_CONTAINED_OPERATIONS and self._is_thermal_condition(cond, game):
                    continue
                expanded.append(Action(
                    operation_card_id=op.operation_card_id,
                    operation_type=op.operation_type,
                    operation_params=dict(op.operation_params),
                    condition_card_ids=cond,
                ))
        return expanded

    @staticmethod
    def _target_amount(beaker, target) -> float:
        return target.amount_in(beaker)

    def _relevant_reactant_bonus(self, game: Game, action: Action, bot_id: str) -> float:
        """Reward adding a precursor that can synthesise (or destroy) a task target."""
        if action.substance_card_id is None:
            return 0.0
        card = game.cards.get(action.substance_card_id)
        if card is None or card.substance is None:
            return 0.0
        added = {(y.species, y.phase) for y in card.substance.yields}
        is_attacker = bot_id == game.attacker_id
        bonus = 0.0
        for target in game.task.targets:
            if target.minimum_amount <= 0:
                continue
            key = (target.species, target.required_phase)
            if key in added:
                continue
            for reaction in game.reactions:
                if reaction.risk_level == "forbidden" or not reaction.conditions.is_satisfied(game.beaker):
                    continue
                reactants = {(e.species, e.phase) for e in reaction.reactants}
                if is_attacker:
                    products = {(e.species, e.phase) for e in reaction.products}
                    if key in products and (added & reactants):
                        bonus += 1.0
                        break
                else:
                    if key in reactants and (added & reactants):
                        bonus += 1.0
                        break
        return min(bonus, 2.0)

    def _evaluate(self, before: Game, after: Game, result, bot_id: str, action: Action | None = None) -> float:
        task = after.task
        is_attacker = bot_id == after.attacker_id
        score = 0.0

        progress_sum = 0.0
        for target in task.targets:
            amount = self._target_amount(after.beaker, target)
            if target.minimum_amount > 0:
                progress_sum += min(amount / target.minimum_amount, 1.5)
            if target.maximum_amount is not None and amount > target.maximum_amount:
                progress_sum -= min((amount - target.maximum_amount) / target.maximum_amount, 2.0) * 0.5
        if task.require_clear_solution and (after.beaker.precipitates or after.beaker.unreacted_solids):
            progress_sum -= 0.5
        for cond in task.environmental_conditions:
            if not after.beaker.condition_active(cond):
                progress_sum -= 0.3
        for cond in task.forbidden_conditions:
            if after.beaker.condition_active(cond):
                progress_sum -= 0.5

        sign = 1.0 if is_attacker else -1.0
        score += sign * progress_sum * 10.0

        for target in task.targets:
            before_amount = self._target_amount(before.beaker, target)
            after_amount = self._target_amount(after.beaker, target)
            delta = after_amount - before_amount
            if target.minimum_amount > 0:
                score += sign * delta / target.minimum_amount * 6.0
                if is_attacker and before_amount < target.minimum_amount <= after_amount:
                    score += 12.0  # 进攻方：首次凑齐该正向目标
                if not is_attacker and before_amount >= target.minimum_amount:
                    # 防守方：优先破坏已生成的目标产物 / 使其跌破阈值
                    if after_amount < target.minimum_amount:
                        score += 20.0
                    elif after_amount < before_amount - EPS:
                        score += 10.0 * min(1.0, (before_amount - after_amount) / target.minimum_amount)
            if target.maximum_amount is not None:
                score -= sign * max(delta, 0.0) / max(target.maximum_amount, 1e-6) * 4.0

        if after.hold.state == "won":
            score += 500.0 if is_attacker else -500.0
        score += sign * after.hold.hold_progress * 14.0
        if after.hold.state == "achieved" and before.hold.state == "pending":
            score += sign * 5.0
        if not is_attacker and before.hold.state == "achieved" and after.hold.state == "pending":
            score += 25.0  # 防守方：打断已达成任务的维持进度

        if result.reaction_report.gas_escapes:
            score -= 0.5
        if result.reaction_report.overflow:
            score -= 4.0
        if result.reaction_report.risk_flags:
            score -= 8.0
        if result.reaction_report.blocked_forbidden:
            score -= 5.0
        if len(after.beaker.precipitates) + len(after.beaker.unreacted_solids) > 3:
            score -= 0.5

        if action is not None:
            score += self._relevant_reactant_bonus(after, action, bot_id)
            uses_aux = bool(action.condition_card_ids or action.operation_card_id or action.operation_type)
            if uses_aux and not result.reaction_report.applied:
                newly_forbidden = any(
                    after.beaker.condition_active(c) and not before.beaker.condition_active(c)
                    for c in task.forbidden_conditions
                )
                if not newly_forbidden:
                    score -= 1.5  # 避免无收益地空放条件/操作卡
        return score
