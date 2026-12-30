"""Mass balance, charge balance and stoichiometric validation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Tuple

from .beaker import Amount, BeakerState
from .species import parse_species
from .units import EPS, MAX_LIQUID_VOLUME_L, WATER_MOL_PER_L


class ConservationError(RuntimeError):
    """Raised when a state update violates conservation or non-negativity."""


@dataclass
class MaterialLedger:
    """Tracks matter entering and leaving the beaker during a settlement."""

    additions: List[Amount] = field(default_factory=list)
    removals: List[Amount] = field(default_factory=list)
    events: List[str] = field(default_factory=list)

    def add_input(self, species: str, amount: float, phase: str) -> None:
        if amount > EPS:
            self.additions.append(Amount(parse_species(species).key, amount, phase))

    def add_removal(self, species: str, amount: float, phase: str, reason: str = "") -> None:
        if amount > EPS:
            self.removals.append(Amount(parse_species(species).key, amount, phase))
            if reason:
                self.events.append(f"{reason}: {parse_species(species).display} -{amount:.5f} mol")

    @property
    def water_additions(self) -> float:
        return sum(a.amount for a in self.additions if a.species == "H2O")

    @property
    def water_removals(self) -> float:
        return sum(a.amount for a in self.removals if a.species == "H2O")

    def inventory(self) -> Dict[str, float]:
        atoms: Dict[str, float] = {}
        charge = 0.0
        for entries, sign in ((self.additions, 1.0), (self.removals, -1.0)):
            for entry in entries:
                sp = parse_species(entry.species)
                for el, count in sp.elements.items():
                    atoms[el] = atoms.get(el, 0.0) + sign * count * entry.amount
                charge += sign * sp.charge * entry.amount
        return {"atoms": atoms, "charge": charge}

    def clear(self) -> None:
        self.additions.clear()
        self.removals.clear()
        self.events.clear()


@dataclass(frozen=True)
class StoichEntry:
    species: str
    coefficient: float
    phase: str


class MassBalanceValidator:
    """Validates chemical equations, state non-negativity and global conservation."""

    TOL = 2e-7

    @classmethod
    def _sum_stoich(cls, entries: Iterable[StoichEntry]) -> Tuple[Dict[str, float], float]:
        atoms: Dict[str, float] = {}
        charge = 0.0
        for entry in entries:
            sp = parse_species(entry.species)
            for el, count in sp.elements.items():
                atoms[el] = atoms.get(el, 0.0) + count * entry.coefficient
            charge += sp.charge * entry.coefficient
        return atoms, charge

    @classmethod
    def validate_equation(cls, reactants: Iterable[StoichEntry], products: Iterable[StoichEntry], label: str = "") -> None:
        """Check element and charge conservation of a stoichiometric equation."""
        left_atoms, left_charge = cls._sum_stoich(reactants)
        right_atoms, right_charge = cls._sum_stoich(products)
        elements = set(left_atoms) | set(right_atoms)
        for el in sorted(elements):
            if abs(left_atoms.get(el, 0.0) - right_atoms.get(el, 0.0)) > cls.TOL:
                raise ConservationError(
                    f"反应 {label} 元素不守恒: {el} 左 {left_atoms.get(el, 0.0)} != 右 {right_atoms.get(el, 0.0)}"
                )
        if abs(left_charge - right_charge) > cls.TOL:
            raise ConservationError(f"反应 {label} 电荷不守恒: 左 {left_charge} != 右 {right_charge}")

    @classmethod
    def validate_reaction(cls, reactants: Iterable[StoichEntry], products: Iterable[StoichEntry], label: str = "") -> None:
        """Alias of validate_equation for reaction-engine callers."""
        cls.validate_equation(reactants, products, label)

    @classmethod
    def _phase_aggregate(cls, beaker: BeakerState) -> Dict[Tuple[str, str], float]:
        """Aggregate species amounts by (canonical species, phase), with water in 'l'."""
        agg: Dict[Tuple[str, str], float] = {}
        for bucket_name in ("dissolved_species", "precipitates", "unreacted_solids", "gases"):
            for key, entry in beaker.bucket(bucket_name).items():
                phase = "s" if bucket_name in ("precipitates", "unreacted_solids") else entry.phase
                agg[(key, phase)] = agg.get((key, phase), 0.0) + entry.amount
        agg[("H2O", "l")] = beaker.liquid_volume * WATER_MOL_PER_L
        return agg

    @classmethod
    def validate_state(cls, beaker: BeakerState, check_volume: bool = True) -> None:
        """Check non-negativity, volume bounds and net charge of the beaker."""
        if beaker.liquid_volume < -cls.TOL:
            raise ConservationError(f"液体体积为负: {beaker.liquid_volume} L")
        if check_volume and beaker.liquid_volume > MAX_LIQUID_VOLUME_L + 1e-5:
            raise ConservationError(f"液体体积越界: {beaker.liquid_volume} L")
        for bucket_name in BeakerState.BUCKETS:
            for key, entry in beaker.bucket(bucket_name).items():
                if entry.amount < -cls.TOL:
                    raise ConservationError(f"物质的量出现负数: {bucket_name}/{key} = {entry.amount}")
        inv = beaker.element_inventory()
        if abs(inv["charge"]) > cls.TOL:
            raise ConservationError(f"烧杯总电荷不为中性: {inv['charge']}")

    @classmethod
    def validate_reaction_step(
        cls,
        before: BeakerState,
        after: BeakerState,
        extents: Dict[str, float],
        reactions_by_id: Dict[str, "ReactionLike"],
    ) -> None:
        """Verify that the observed state delta equals the sum of reaction extents * stoichiometry."""
        expected: Dict[Tuple[str, str], float] = {}
        for rid, extent in extents.items():
            reaction = reactions_by_id[rid]
            if extent <= 0:
                continue
            for entry in reaction.reactants:
                key = parse_species(entry.species).key
                expected[(key, entry.phase)] = expected.get((key, entry.phase), 0.0) - extent * entry.coefficient
            for entry in reaction.products:
                key = parse_species(entry.species).key
                expected[(key, entry.phase)] = expected.get((key, entry.phase), 0.0) + extent * entry.coefficient
        observed_before = cls._phase_aggregate(before)
        observed_after = cls._phase_aggregate(after)
        keys = set(expected) | set(observed_before) | set(observed_after)
        for key in keys:
            delta = observed_after.get(key, 0.0) - observed_before.get(key, 0.0)
            pred = expected.get(key, 0.0)
            if abs(delta - pred) > 1e-5:
                raise ConservationError(
                    f"反应步进不符合化学计量: {key} 实际变化 {delta:.8f}, 预期 {pred:.8f}"
                )
        # Reaction waves are intermediate states: a wave may temporarily exceed
        # the 1 L cap before a later wave consumes water or apply_overflow()
        # clamps the volume. Keep stoichiometry, non-negativity and charge
        # checks per wave; the final volume cap is enforced after overflow by
        # the engine's validate_transition() and by Game's global check.
        cls.validate_state(after, check_volume=False)

    @classmethod
    def validate_transition(cls, before: BeakerState, after: BeakerState, ledger: MaterialLedger) -> None:
        """Global atom & charge balance: before + inputs == after + outputs."""
        # `before` may temporarily exceed the 1 L cap before overflow is applied.
        cls.validate_state(before, check_volume=False)
        cls.validate_state(after, check_volume=True)
        b = before.element_inventory()
        a = after.element_inventory()
        flows = ledger.inventory()
        elements = set(b["atoms"]) | set(a["atoms"]) | set(flows["atoms"])
        for el in sorted(elements):
            left = b["atoms"].get(el, 0.0) + flows["atoms"].get(el, 0.0)
            right = a["atoms"].get(el, 0.0)
            if abs(left - right) > 1e-5:
                raise ConservationError(
                    f"全局元素守恒失败: {el} 结算前+输入 {left:.8f} != 结算后 {right:.8f}"
                )
        if abs((b["charge"] + flows["charge"]) - a["charge"]) > 1e-5:
            raise ConservationError(
                f"全局电荷守恒失败: 结算前+输入 {b['charge']:.8f} != 结算后 {a['charge']:.8f}"
            )


class ReactionLike:
    """Structural protocol expected by validate_reaction_step."""

    reactants: List[StoichEntry]
    products: List[StoichEntry]
