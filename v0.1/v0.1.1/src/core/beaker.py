"""Independent beaker state structure.

All amounts are in mol; liquid_volume is in L; temperature is in °C.
dissolved_species stores individual ions/molecules with both amount and
concentration (mol/L). Solids do not add to liquid volume.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Dict, List

from .species import display_formula, parse_species
from .units import EPS, MAX_LIQUID_VOLUME_L, WATER_MOL_PER_L, concentration, moles_to_mass


@dataclass
class Amount:
    """Amount of one species in one phase/bucket."""

    species: str   # canonical key
    amount: float  # mol
    phase: str     # "aq" | "s" | "l" | "g"

    def concentration(self, volume_l: float) -> float | None:
        return concentration(self.amount, volume_l) if self.phase == "aq" else None

    @property
    def display(self) -> str:
        return display_formula(self.species)

    @property
    def mass_g(self) -> float:
        return moles_to_mass(self.amount, parse_species(self.species).molar_mass)


@dataclass
class ConditionStatus:
    name: str
    remaining_rounds: int   # -1 means persistent for the current game state
    persistent: bool = False
    source: str = ""


@dataclass
class StorageItem:
    """Solid held in a player's temporary storage (outside the beaker)."""

    species: str            # canonical key
    amount: float           # mol
    mass_g: float           # g
    original_phase: str     # "s"
    original_bucket: str    # "precipitates" | "unreacted_solids"
    owner: str
    stored_round: int

    @property
    def display(self) -> str:
        return display_formula(self.species)


@dataclass
class PhResult:
    """Result of the independent pH / equilibrium interface."""

    status: str             # "supported" | "unsupported" | "error"
    value: float | None
    method: str
    message: str
    diagnostics: Dict = field(default_factory=dict)

    @property
    def display(self) -> str:
        if self.status == "supported" and self.value is not None:
            return f"{self.value:.2f}"
        return "暂不支持精确计算"


@dataclass
class BeakerState:
    """Complete beaker state; isolated from any UI concerns."""

    liquid_volume: float = 0.0                     # L
    temperature: float = 25.0                      # °C
    ph: PhResult | None = None                     # computed by EquilibriumSolver
    dissolved_species: Dict[str, Amount] = field(default_factory=dict)
    precipitates: Dict[str, Amount] = field(default_factory=dict)
    unreacted_solids: Dict[str, Amount] = field(default_factory=dict)
    gases: Dict[str, Amount] = field(default_factory=dict)
    escaped_gases: List[Dict] = field(default_factory=list)
    environmental_conditions: Dict[str, ConditionStatus] = field(default_factory=dict)
    temporary_storage: Dict[str, List[StorageItem]] = field(default_factory=dict)
    overflow_log: List[Dict] = field(default_factory=list)
    pending_reactions: Dict[str, int] = field(default_factory=dict)

    BUCKETS = ("dissolved_species", "precipitates", "unreacted_solids", "gases")
    THERMAL_CONDITIONS = ("heated", "cooled")
    AMBIENT_TEMPERATURE_C = 25.0
    HEATED_TEMPERATURE_C = 80.0
    COOLED_TEMPERATURE_C = 5.0

    def clone(self) -> "BeakerState":
        return copy.deepcopy(self)

    def bucket(self, name: str) -> Dict[str, Amount]:
        if name not in self.BUCKETS:
            raise ValueError(f"未知物质区域: {name}")
        return getattr(self, name)

    def add(self, bucket_name: str, species_key: str, amount: float, phase: str) -> None:
        if amount < -EPS:
            raise ValueError(f"物质的量不能为负: {species_key} = {amount}")
        if amount <= EPS:
            return
        bucket = self.bucket(bucket_name)
        key = parse_species(species_key).key
        if key in bucket:
            bucket[key].amount += amount
        else:
            bucket[key] = Amount(species=key, amount=amount, phase=phase)

    def take(self, bucket_name: str, species_key: str, amount: float) -> float:
        """Remove up to `amount` mol from a bucket; return the amount actually removed."""
        key = parse_species(species_key).key
        bucket = self.bucket(bucket_name)
        entry = bucket.get(key)
        if entry is None or amount <= EPS:
            return 0.0
        removed = min(entry.amount, amount)
        entry.amount -= removed
        if entry.amount <= EPS:
            del bucket[key]
        return removed

    def amount_in(self, bucket_name: str, species_key: str) -> float:
        key = parse_species(species_key).key
        entry = self.bucket(bucket_name).get(key)
        return entry.amount if entry else 0.0

    def total_amount(self, species_key: str, phases: tuple[str, ...] | None = None) -> float:
        """Sum amount of a species across buckets (optionally filtered by phase)."""
        key = parse_species(species_key).key
        total = 0.0
        for name in self.BUCKETS:
            entry = getattr(self, name).get(key)
            if entry and (phases is None or entry.phase in phases):
                total += entry.amount
        return total

    def amount_for_reaction(self, species_key: str, required_phase: str) -> float:
        """Amount of a species available in a specific phase.

        For aqueous reactants, use concentration * volume directly (equivalently
        the mol recorded in dissolved_species). For solids, precipitates and
        unreacted_solids both participate. For gases, only in-beaker gases
        participate before they escape at the end of settlement.
        """
        key = parse_species(species_key).key
        if required_phase == "aq":
            return self.amount_in("dissolved_species", key)
        if required_phase == "s":
            return self.amount_in("precipitates", key) + self.amount_in("unreacted_solids", key)
        if required_phase == "g":
            return self.amount_in("gases", key)
        if required_phase == "l":
            # Liquid water is the solvent; available whenever there is liquid volume.
            return self.liquid_volume * WATER_MOL_PER_L if key == "H2O" else 0.0
        return 0.0

    def consume_for_reaction(self, species_key: str, required_phase: str, amount: float) -> float:
        """Consume `amount` mol from the appropriate phase bucket(s)."""
        key = parse_species(species_key).key
        if required_phase == "aq":
            return self.take("dissolved_species", key, amount)
        if required_phase == "s":
            from_precip = self.take("precipitates", key, amount)
            remaining = amount - from_precip
            from_unreacted = self.take("unreacted_solids", key, remaining)
            return from_precip + from_unreacted
        if required_phase == "g":
            return self.take("gases", key, amount)
        if required_phase == "l":
            if key == "H2O":
                removed = min(self.liquid_volume * WATER_MOL_PER_L, amount)
                self.liquid_volume = max(0.0, self.liquid_volume - removed / WATER_MOL_PER_L)
                return removed
            return 0.0
        return 0.0

    def produce_from_reaction(self, species_key: str, phase: str, amount: float) -> None:
        key = parse_species(species_key).key
        if phase == "aq":
            self.add("dissolved_species", key, amount, "aq")
        elif phase == "s":
            # Newly formed solids are precipitates (filterable).
            self.add("precipitates", key, amount, "s")
        elif phase == "g":
            self.add("gases", key, amount, "g")
        elif phase == "l":
            if key == "H2O":
                self.liquid_volume += amount / WATER_MOL_PER_L
        else:
            raise ValueError(f"未知产物相态: {phase}")

    def condition_active(self, name: str) -> bool:
        status = self.environmental_conditions.get(name)
        return status is not None and (status.persistent or status.remaining_rounds > 0)

    def _sync_temperature(self) -> None:
        """Temperature always follows the active thermal condition (or ambient)."""
        if self.condition_active("heated"):
            self.temperature = self.HEATED_TEMPERATURE_C
        elif self.condition_active("cooled"):
            self.temperature = self.COOLED_TEMPERATURE_C
        else:
            self.temperature = self.AMBIENT_TEMPERATURE_C

    def thermal_conflict(self, requested) -> bool:
        """Whether the requested thermal conditions contradict each other.

        Policy (V0.1.1): heating and cooling are mutually exclusive. A round in
        which both are requested conflicts, and so does a request that opposes
        a still-active opposite condition. The check is order independent:
        it never looks at who submitted what first.
        """
        requested = set(requested)
        if "heated" in requested and "cooled" in requested:
            return True
        if "heated" in requested and self.condition_active("cooled"):
            return True
        if "cooled" in requested and self.condition_active("heated"):
            return True
        return False

    def cancel_thermal_conditions(self) -> None:
        """Clear both thermal conditions and return the beaker to ambient."""
        self.environmental_conditions.pop("heated", None)
        self.environmental_conditions.pop("cooled", None)
        self.temperature = self.AMBIENT_TEMPERATURE_C

    def set_condition(self, name: str, remaining_rounds: int, source: str = "", persistent: bool = False) -> None:
        self.environmental_conditions[name] = ConditionStatus(
            name=name, remaining_rounds=remaining_rounds, persistent=persistent, source=source
        )
        if name in self.THERMAL_CONDITIONS:
            self._sync_temperature()
        elif name == "light":
            self.temperature = max(self.temperature, self.AMBIENT_TEMPERATURE_C)

    def clear_condition(self, name: str) -> None:
        self.environmental_conditions.pop(name, None)
        if name in self.THERMAL_CONDITIONS:
            self._sync_temperature()

    def tick_conditions(self) -> None:
        """Decrement non-persistent conditions at the end of a round."""
        for name in list(self.environmental_conditions.keys()):
            status = self.environmental_conditions[name]
            if not status.persistent:
                status.remaining_rounds -= 1
                if status.remaining_rounds <= 0:
                    self.clear_condition(name)

    def set_storage(self, owner: str, items: List[StorageItem]) -> None:
        self.temporary_storage[owner] = list(items)

    def get_storage(self, owner: str) -> List[StorageItem]:
        return self.temporary_storage.setdefault(owner, [])

    def all_amounts(self) -> List[Amount]:
        """List all Amount entries currently inside the beaker."""
        result: List[Amount] = []
        for name in self.BUCKETS:
            result.extend(self.bucket(name).values())
        return result

    def element_inventory(self) -> Dict[str, float]:
        """Total atoms (mol of atoms) and total charge (mol of elementary charge).

        Includes solvent water derived from liquid_volume so that reactions
        consuming/producing H2O satisfy atom conservation.
        """
        atoms: Dict[str, float] = {}
        charge = 0.0
        for entry in self.all_amounts():
            sp = parse_species(entry.species)
            for el, count in sp.elements.items():
                atoms[el] = atoms.get(el, 0.0) + count * entry.amount
            charge += sp.charge * entry.amount
        # Solvent water
        water_mol = self.liquid_volume * WATER_MOL_PER_L
        atoms["H"] = atoms.get("H", 0.0) + 2.0 * water_mol
        atoms["O"] = atoms.get("O", 0.0) + water_mol
        return {"atoms": atoms, "charge": charge}

    def to_dict(self, include_storage_owner: str | None = None) -> Dict:
        """JSON-serialisable snapshot for the UI."""
        def entries(bucket_name: str):
            volume = self.liquid_volume
            return [
                {
                    "species": key,
                    "display": display_formula(key),
                    "amount": entry.amount,
                    "concentration": entry.concentration(volume) if entry.phase == "aq" else None,
                    "phase": entry.phase,
                    "mass_g": entry.mass_g,
                }
                for key, entry in sorted(self.bucket(bucket_name).items())
                if entry.amount > EPS
            ]

        storage_owner = include_storage_owner or "player"
        return {
            "liquid_volume_L": self.liquid_volume,
            "temperature_C": self.temperature,
            "pH": self.ph.display if self.ph else "暂不支持精确计算",
            "pH_status": self.ph.status if self.ph else "unsupported",
            "pH_method": self.ph.method if self.ph else "",
            "dissolved_species": entries("dissolved_species"),
            "precipitates": entries("precipitates"),
            "unreacted_solids": entries("unreacted_solids"),
            "gases": entries("gases"),
            "escaped_gases": list(self.escaped_gases),
            "environmental_conditions": {
                k: {"remaining_rounds": v.remaining_rounds, "persistent": v.persistent, "source": v.source}
                for k, v in sorted(self.environmental_conditions.items())
            },
            "temporary_storage": [
                {
                    "species": it.species, "display": it.display, "amount": it.amount,
                    "mass_g": it.mass_g, "original_phase": it.original_phase,
                    "original_bucket": it.original_bucket, "owner": it.owner,
                    "stored_round": it.stored_round,
                }
                for it in self.get_storage(storage_owner)
            ],
            "overflow_log": list(self.overflow_log),
            "pending_reactions": dict(self.pending_reactions),
        }


def apply_overflow(beaker: BeakerState, ledger, round_no: int) -> List[Dict]:
    """Clamp liquid volume to MAX_LIQUID_VOLUME_L and remove solute proportionally.

    Uniformly distributed solute leaves with the overflowing solution according
    to n_lost = c * V_overflow. Directly records the mass balance in `ledger`.
    """
    events: List[Dict] = []
    if beaker.liquid_volume <= MAX_LIQUID_VOLUME_L + EPS:
        return events
    overflow_volume = beaker.liquid_volume - MAX_LIQUID_VOLUME_L
    fraction = overflow_volume / beaker.liquid_volume
    ledger.add_removal("H2O", overflow_volume * WATER_MOL_PER_L, "l", "overflow")
    for key, entry in list(beaker.dissolved_species.items()):
        lost = entry.amount * fraction
        beaker.take("dissolved_species", key, lost)
        ledger.add_removal(key, lost, "aq", "overflow")
        events.append({"species": key, "display": display_formula(key), "amount": lost, "reason": "overflow"})
    beaker.liquid_volume = MAX_LIQUID_VOLUME_L
    record = {"round": round_no, "volume_L": overflow_volume, "losses": events}
    beaker.overflow_log.append(record)
    return [record]
