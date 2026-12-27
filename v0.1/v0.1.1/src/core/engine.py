"""Reaction determination engine: simultaneous competitive extent allocation."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Dict, List, Sequence, Tuple

from .beaker import BeakerState, apply_overflow
from .format import format_amount, format_volume_l
from .reaction import Reaction
from .species import display_formula
from .units import EPS
from .validator import ConservationError, MassBalanceValidator, MaterialLedger

MAX_WAVES = 16
# Longest repeating wave pattern that is inspected for a self-sustaining cycle.
MAX_CYCLE_PERIOD = 6
# Relative tolerance used when comparing the turnover of two identical periods.
CYCLE_TURNOVER_TOL = 1e-6


@dataclass
class WaveRecord:
    wave: int
    extents: Dict[str, float]
    equations: List[str]


@dataclass
class ReactionReport:
    waves: List[WaveRecord] = field(default_factory=list)
    applied: List[Dict] = field(default_factory=list)
    gas_escapes: List[Dict] = field(default_factory=list)
    blocked_forbidden: List[str] = field(default_factory=list)
    risk_flags: List[Dict] = field(default_factory=list)
    overflow: List[Dict] = field(default_factory=list)
    messages: List[str] = field(default_factory=list)
    # Why the cascade stopped (empty when it ended naturally).
    termination_reason: str = ""
    # "cycle" | "wave_limit" | ""
    terminated_by: str = ""
    cycle_info: Dict | None = None

    def to_dict(self) -> Dict:
        return {
            "waves": [
                {"wave": w.wave, "extents": w.extents, "equations": w.equations}
                for w in self.waves
            ],
            "applied": self.applied,
            "gas_escapes": self.gas_escapes,
            "blocked_forbidden": self.blocked_forbidden,
            "risk_flags": self.risk_flags,
            "overflow": self.overflow,
            "messages": self.messages,
            "termination_reason": self.termination_reason,
            "terminated_by": self.terminated_by,
            "cycle_info": self.cycle_info,
        }


class ReactionEngine:
    """Simultaneous, database-order-independent reaction solver for V0.1.

    Algorithm per settlement wave:
      1. Find all candidate reactions whose conditions and phases are satisfied.
      2. Compute each candidate's maximum extent from a state snapshot.
      3. For every shared reactant, compare total demand against availability and
         derive a per-reactant scale factor min(1, available / demand).
      4. Each reaction's extent is scaled by the minimum factor over its reactants,
         so competing reactions share a contested reactant proportionally instead
         of letting the first database entry consume it all.
      5. Consume all reactants of all reactions, then produce all products, then
         validate stoichiometry, element and charge conservation.
      6. Repeat until no further reaction can proceed (cascade waves).
      7. Stop a cascade that keeps re-triggering itself: when the sequence of
         applied reaction sets repeats and the repeating group regenerates all
         of its own reactants, the loop is terminated and reported instead of
         running up to the wave budget.
    """

    def __init__(self, reactions: Sequence[Reaction]):
        self.reactions: List[Reaction] = sorted(reactions, key=lambda r: r.id)
        self.by_id: Dict[str, Reaction] = {r.id: r for r in self.reactions}

    def _update_pending_delayed(self, beaker: BeakerState) -> set[str]:
        """Advance one-round delay counters and return reactions ready this round."""
        ready: set[str] = set()
        for rid in list(beaker.pending_reactions.keys()):
            reaction = self.by_id.get(rid)
            if (
                reaction is None
                or reaction.rate_class != "delayed"
                or not reaction.conditions.base_conditions_met(beaker)
                or reaction.rate_class_for(beaker) == "fast"
            ):
                beaker.pending_reactions.pop(rid, None)
                continue
            if beaker.pending_reactions[rid] <= 1:
                ready.add(rid)
                beaker.pending_reactions[rid] = 0
            else:
                beaker.pending_reactions[rid] -= 1
        return ready

    def _candidates(self, beaker: BeakerState, ready_delayed: set[str]) -> List[Reaction]:
        candidates: List[Reaction] = []
        for reaction in self.reactions:
            if reaction.risk_level == "forbidden":
                continue
            if not reaction.conditions.is_satisfied(beaker):
                continue
            if reaction.rate_class == "delayed" and reaction.rate_class_for(beaker) != "fast":
                if reaction.id not in ready_delayed:
                    continue
            if reaction.max_extent(beaker) <= EPS:
                continue
            candidates.append(reaction)
        return candidates

    def _allocate_extents(self, candidates: List[Reaction], beaker: BeakerState) -> Dict[str, float]:
        xi_max: Dict[str, float] = {r.id: r.max_extent(beaker) for r in candidates}
        demand: Dict[tuple[str, str], float] = defaultdict(float)
        for reaction in candidates:
            for entry in reaction.reactants:
                demand[(entry.species, entry.phase)] += xi_max[reaction.id] * entry.coefficient

        scale: Dict[tuple[str, str], float] = {}
        for (species, phase), total_demand in demand.items():
            available = beaker.amount_for_reaction(species, phase)
            scale[(species, phase)] = min(1.0, available / total_demand) if total_demand > EPS else 1.0

        extents: Dict[str, float] = {}
        for reaction in candidates:
            factor = min(scale[(e.species, e.phase)] for e in reaction.reactants)
            extents[reaction.id] = xi_max[reaction.id] * factor
        return extents

    def _apply_extents(self, beaker: BeakerState, extents: Dict[str, float]) -> None:
        """Consume all reactants first, then produce all products, and validate."""
        before = beaker.clone()
        for rid, extent in sorted(extents.items()):
            if extent <= EPS:
                continue
            reaction = self.by_id[rid]
            for entry in reaction.reactants:
                need = extent * entry.coefficient
                consumed = beaker.consume_for_reaction(entry.species, entry.phase, need)
                if abs(consumed - need) > 1e-6:
                    raise ConservationError(
                        f"反应 {rid} 反应物 {entry.species} 不足: 需要 {need:.8f}, 实际 {consumed:.8f}"
                    )
        for rid, extent in sorted(extents.items()):
            if extent <= EPS:
                continue
            reaction = self.by_id[rid]
            for entry in reaction.products:
                beaker.produce_from_reaction(entry.species, entry.phase, extent * entry.coefficient)
        MassBalanceValidator.validate_reaction_step(before, beaker, extents, self.by_id)

    @staticmethod
    def _group_species(reaction_ids: Sequence[str], by_id: Dict[str, Reaction]) -> Tuple[set, set]:
        """(consumed species, produced species) of a group of reactions.

        Species are tracked as (canonical species, phase) pairs so that a
        species regenerated in another phase never counts as a closed loop.
        """
        consumed: set = set()
        produced: set = set()
        for rid in reaction_ids:
            reaction = by_id.get(rid)
            if reaction is None:
                continue
            for entry in reaction.reactants:
                consumed.add((entry.species, entry.phase))
            for entry in reaction.products:
                produced.add((entry.species, entry.phase))
        return consumed, produced

    def _is_self_sustaining(self, reaction_ids: Sequence[str]) -> bool:
        """Whether a group of reactions regenerates every reactant it consumes.

        Such a group can oscillate forever without consuming any material from
        outside the group. This is exactly the failure mode of the simplified
        one-way V0.1 reaction table, e.g. R04 -> R16 -> R01/R02 -> R04.
        """
        consumed, produced = self._group_species(reaction_ids, self.by_id)
        if not consumed:
            return False
        return consumed.issubset(produced)

    def _detect_cycle(self, wave_log: List[Dict]) -> Dict | None:
        """Detect a repeating, self-sustaining reaction cascade.

        Two independent signals are combined:

        1. Structural - the sequence of applied reaction sets repeats with a
           period of 1..MAX_CYCLE_PERIOD. The comparison is on reaction
           identities, never on exact float equality of the amounts, because
           the reacted amounts change from wave to wave.
        2. Chemical - the reactions of one period regenerate every reactant
           they consume, i.e. the loop needs no external material.

        A repeated pattern whose turnover decays is a legitimate cascade
        (a finite reactant supply running out) and is therefore not treated
        as a cycle.
        """
        n = len(wave_log)
        for period in range(1, MAX_CYCLE_PERIOD + 1):
            if n < 2 * period:
                break
            recent = wave_log[n - period:]
            previous = wave_log[n - 2 * period:n - period]
            if [w["signature"] for w in recent] != [w["signature"] for w in previous]:
                continue
            recent_turnover = sum(w["turnover"] for w in recent)
            previous_turnover = sum(w["turnover"] for w in previous)
            if previous_turnover > EPS and recent_turnover < previous_turnover * (1.0 - CYCLE_TURNOVER_TOL):
                continue  # 逐波衰减：正常级联反应，不算循环
            reaction_ids = sorted({rid for w in recent for rid in w["reaction_ids"]})
            if not self._is_self_sustaining(reaction_ids):
                continue
            return {
                "period": period,
                "reactions": reaction_ids,
                "turnover": recent_turnover,
                "detail": (
                    f"检测到周期为 {period} 波的自持反应循环（{'、'.join(reaction_ids)}），"
                    f"已安全终止本轮级联反应"
                ),
            }
        return None

    def _escape_gases(self, beaker: BeakerState, ledger: MaterialLedger, round_no: int, report: ReactionReport) -> None:
        for key, entry in sorted(beaker.gases.items()):
            if entry.amount <= EPS:
                continue
            record = {
                "round": round_no,
                "species": key,
                "display": display_formula(key),
                "amount": entry.amount,
                "reason": "开放容器，未反应气体逸出",
            }
            beaker.escaped_gases.append(record)
            report.gas_escapes.append(record)
            ledger.add_removal(key, entry.amount, "g", "gas_escape")
        beaker.gases.clear()

    def resolve(self, beaker: BeakerState, ledger: MaterialLedger, round_no: int) -> ReactionReport:
        """Resolve all eligible reactions from the current unified beaker state."""
        report = ReactionReport()
        state_before = beaker.clone()

        for reaction in self.reactions:
            if reaction.risk_level == "forbidden" and reaction.conditions.is_satisfied(beaker) and reaction.max_extent(beaker) > EPS:
                msg = f"已阻止禁止反应（forbidden）: {reaction.display_equation()}"
                report.blocked_forbidden.append(msg)
                report.messages.append(msg)

        ready_delayed = self._update_pending_delayed(beaker)
        wave_log: List[Dict] = []
        for wave_no in range(1, MAX_WAVES + 1):
            candidates = self._candidates(beaker, ready_delayed)
            if not candidates:
                break
            extents = self._allocate_extents(candidates, beaker)
            active = {rid: val for rid, val in extents.items() if val > EPS}
            if not active:
                break
            self._apply_extents(beaker, active)
            equations = []
            for rid, extent in sorted(active.items()):
                reaction = self.by_id[rid]
                equations.append(f"{reaction.display_equation()}  (ξ = {format_amount(extent)})")
                entry = {
                    "reaction_id": rid,
                    "equation": reaction.display_equation(),
                    "extent": extent,
                    "reaction_type": reaction.reaction_type,
                    "risk_level": reaction.risk_level,
                }
                report.applied.append(entry)
                if reaction.risk_level != "normal":
                    report.risk_flags.append({
                        "reaction_id": rid,
                        "risk_level": reaction.risk_level,
                        "penalty": reaction.penalty,
                        "equation": reaction.display_equation(),
                    })
            report.waves.append(WaveRecord(wave_no, active, equations))
            wave_log.append({
                "wave": wave_no,
                "signature": frozenset(active.keys()),
                "reaction_ids": sorted(active.keys()),
                "turnover": sum(active.values()),
            })
            cycle_info = self._detect_cycle(wave_log)
            if cycle_info is not None:
                report.termination_reason = cycle_info["detail"]
                report.terminated_by = "cycle"
                report.cycle_info = cycle_info
                report.messages.append(cycle_info["detail"])
                break
        else:
            # The cascade never came to rest within the wave budget.
            report.termination_reason = (
                f"级联反应达到最大波数 {MAX_WAVES}，已终止本轮反应结算"
            )
            report.terminated_by = "wave_limit"
            report.messages.append(report.termination_reason)

        for reaction in self.reactions:
            if reaction.rate_class != "delayed" or reaction.rate_class_for(beaker) == "fast":
                beaker.pending_reactions.pop(reaction.id, None)
                continue
            if reaction.conditions.base_conditions_met(beaker) and reaction.max_extent(beaker) > EPS:
                beaker.pending_reactions[reaction.id] = 1
            else:
                beaker.pending_reactions.pop(reaction.id, None)

        self._escape_gases(beaker, ledger, round_no, report)
        report.overflow = apply_overflow(beaker, ledger, round_no)
        if report.overflow:
            report.messages.append(f"液体体积超过 1 L，溢出 {format_volume_l(report.overflow[0]['volume_L'])}，按浓度比例损失溶质")

        # Validate the engine's own scope (reaction settlement + gas escape + overflow)
        # with a ledger containing only engine-originated removals. The caller's
        # ledger also holds earlier round inputs/operations and is validated at
        # the round level by Game.
        from .units import WATER_MOL_PER_L
        engine_ledger = MaterialLedger()
        for escape in report.gas_escapes:
            engine_ledger.add_removal(escape["species"], escape["amount"], "g", "gas_escape")
        for overflow in report.overflow:
            engine_ledger.add_removal("H2O", overflow["volume_L"] * WATER_MOL_PER_L, "l", "overflow")
            for loss in overflow["losses"]:
                engine_ledger.add_removal(loss["species"], loss["amount"], "aq", "overflow")
        MassBalanceValidator.validate_transition(state_before, beaker, engine_ledger)
        return report
