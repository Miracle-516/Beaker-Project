"""Task cards, target evaluation and hold-progress tracking."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List

from .beaker import BeakerState
from .format import format_amount
from .species import display_formula, parse_species
from .units import EPS


@dataclass(frozen=True)
class TaskTarget:
    species: str
    minimum_amount: float = 0.0
    maximum_amount: float | None = None
    required_phase: str = "aq"    # "aq" | "s"
    label: str = ""

    def amount_in(self, beaker: BeakerState) -> float:
        if self.required_phase == "aq":
            return beaker.amount_in("dissolved_species", self.species)
        if self.required_phase == "s":
            return beaker.amount_in("precipitates", self.species) + beaker.amount_in("unreacted_solids", self.species)
        raise ValueError(f"未知目标相态: {self.required_phase}")

    def met(self, beaker: BeakerState) -> tuple[bool, str]:
        amount = self.amount_in(beaker)
        name = display_formula(self.species)
        if self.minimum_amount > 0 and amount + EPS < self.minimum_amount:
            return False, f"{name}({self.required_phase}) 需要 ≥ {format_amount(self.minimum_amount)}，当前 {format_amount(amount)}"
        if self.maximum_amount is not None and amount > self.maximum_amount + EPS:
            return False, f"{name}({self.required_phase}) 需要 ≤ {format_amount(self.maximum_amount)}，当前 {format_amount(amount)}"
        return True, f"{name}({self.required_phase}) = {format_amount(amount)}"

    @property
    def display(self) -> str:
        parts = [display_formula(self.species)]
        if self.minimum_amount > 0:
            parts.append(f"≥ {self.minimum_amount:g} mol")
        if self.maximum_amount is not None:
            parts.append(f"≤ {self.maximum_amount:g} mol")
        parts.append(f"({self.required_phase})")
        return " ".join(parts)


@dataclass(frozen=True)
class Task:
    task_id: str
    name: str
    target_species: str
    minimum_amount: float
    required_phase: str
    environmental_conditions: tuple[str, ...]
    forbidden_conditions: tuple[str, ...]
    hold_rounds: int
    description: str
    targets: tuple[TaskTarget, ...]
    require_clear_solution: bool = False

    @classmethod
    def from_dict(cls, data: Dict) -> "Task":
        targets = tuple(
            TaskTarget(
                species=parse_species(t["species"]).key,
                minimum_amount=float(t.get("minimum_amount", 0.0)),
                maximum_amount=t.get("maximum_amount"),
                required_phase=t.get("required_phase", "aq"),
                label=t.get("label", ""),
            )
            for t in data["targets"]
        )
        return cls(
            task_id=data["task_id"],
            name=data["name"],
            target_species=parse_species(data["target_species"]).key,
            minimum_amount=float(data["minimum_amount"]),
            required_phase=data["required_phase"],
            environmental_conditions=tuple(data.get("environmental_conditions", [])),
            forbidden_conditions=tuple(data.get("forbidden_conditions", [])),
            hold_rounds=int(data["hold_rounds"]),
            description=data.get("description", ""),
            targets=targets,
            require_clear_solution=bool(data.get("require_clear_solution", False)),
        )

    def evaluate(self, beaker: BeakerState) -> tuple[bool, List[str], Dict]:
        reasons: List[str] = []
        details = {"targets": []}
        for target in self.targets:
            ok, text = target.met(beaker)
            details["targets"].append({"display": target.display, "met": ok, "detail": text})
            if not ok:
                reasons.append(text)
        for cond in self.environmental_conditions:
            if not beaker.condition_active(cond):
                reasons.append(f"缺少必要环境条件: {cond}")
        for cond in self.forbidden_conditions:
            if beaker.condition_active(cond):
                reasons.append(f"存在禁止环境条件: {cond}")
        if self.require_clear_solution and (beaker.precipitates or beaker.unreacted_solids):
            reasons.append("溶液不均一：烧杯内存在固体，需澄清无沉淀")
        return (len(reasons) == 0), reasons, details

    def to_dict(self, progress: "HoldProgress | None" = None) -> Dict:
        return {
            "task_id": self.task_id,
            "name": self.name,
            "target_species": display_formula(self.target_species),
            "minimum_amount": self.minimum_amount,
            "required_phase": self.required_phase,
            "environmental_conditions": list(self.environmental_conditions),
            "forbidden_conditions": list(self.forbidden_conditions),
            "hold_rounds": self.hold_rounds,
            "description": self.description,
            "require_clear_solution": self.require_clear_solution,
            "targets": [t.display for t in self.targets],
            "progress": progress.to_dict() if progress else {"state": "pending", "hold_progress": 0, "hold_rounds": self.hold_rounds},
        }


@dataclass
class HoldProgress:
    """Hold-phase state machine.

    First settlement where all conditions are met enters 'achieved' with
    hold_progress = 0. Each subsequent settlement that keeps the conditions
    increments hold_progress by 1; reaching hold_rounds wins for the attacker.
    Any failed settlement resets progress to 'pending' / 0.
    """

    state: str = "pending"   # "pending" | "achieved" | "won"
    hold_progress: int = 0

    def update(self, met: bool, hold_rounds: int) -> str:
        if self.state == "won":
            return "won"
        if met:
            if self.state == "pending":
                self.state = "achieved"
                self.hold_progress = 0
            else:
                self.hold_progress += 1
                if self.hold_progress >= hold_rounds:
                    self.state = "won"
        else:
            self.state = "pending"
            self.hold_progress = 0
        return self.state

    def reset(self) -> None:
        self.state = "pending"
        self.hold_progress = 0

    def to_dict(self) -> Dict:
        return {"state": self.state, "hold_progress": self.hold_progress}


def _check_unique_ids(ids: List[str]) -> None:
    seen: set[str] = set()
    for item_id in ids:
        if item_id in seen:
            raise ValueError(f"任务数据库中存在重复 id: {item_id}")
        seen.add(item_id)


def load_tasks(path: str | Path) -> Dict[str, Task]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    _check_unique_ids([item["task_id"] for item in raw["tasks"]])
    tasks = {item["task_id"]: Task.from_dict(item) for item in raw["tasks"]}
    return tasks


def load_tasks_from_data(data: Dict) -> Dict[str, Task]:
    _check_unique_ids([item["task_id"] for item in data["tasks"]])
    return {item["task_id"]: Task.from_dict(item) for item in data["tasks"]}
