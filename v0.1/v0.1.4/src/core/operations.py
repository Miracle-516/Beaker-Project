"""Operation card execution with explicit state-change and validation rules."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List

from .beaker import Amount, BeakerState, StorageItem
from .cards import Card
from .format import format_amount, format_volume_l, format_volume_ml
from .species import display_formula, parse_species
from .units import EPS, MAX_LIQUID_VOLUME_L, WATER_MOL_PER_L, ml_to_l
from .validator import ConservationError, MaterialLedger, MassBalanceValidator

# Game parameters for V0.1 simplified operations (not real lab parameters)
DEFAULT_MAX_AQ_CONCENTRATION = 5.0
CRYSTALLIZATION_RULES = {
    "NaCl": {"ions": {"Na^+": 1, "Cl^-": 1}, "threshold": 1.0},
    "NaHCO3": {"ions": {"Na^+": 1, "HCO3^-": 1}, "threshold": 0.5},
    "KNO3": {"ions": {"K^+": 1, "NO3^-": 1}, "threshold": 0.3},
}
VOLATILE_DISSOLVED_SPECIES = {"H2O2"}
# V0.1.1: an operation card carries the process it needs. Evaporation and
# distillation heat the beaker internally, crystallization cools it internally.
# The temporary process temperature never persists in the beaker state and no
# heated/cooled condition marker is left behind.
EVAPORATION_TEMPERATURE_C = 80.0
DISTILLATION_TEMPERATURE_C = 80.0
CRYSTALLIZATION_TEMPERATURE_C = 5.0
SELF_CONTAINED_OPERATIONS = ("evaporate", "distill", "crystallize")


class OperationError(ValueError):
    """Raised when an operation's preconditions fail."""


@dataclass
class OperationResult:
    message: str
    details: Dict = field(default_factory=dict)


def _solid_amounts(beaker: BeakerState) -> Dict[str, float]:
    solids: Dict[str, float] = {}
    for bucket in ("precipitates", "unreacted_solids"):
        for key, entry in beaker.bucket(bucket).items():
            solids[key] = solids.get(key, 0.0) + entry.amount
    return solids


def _max_concentration_of(beaker: BeakerState, cards: Dict[str, Card]) -> float:
    """Highest permitted dissolved concentration for the current solution."""
    limits = []
    for key, entry in beaker.dissolved_species.items():
        for card in cards.values():
            if card.substance and any(y.species == key for y in card.substance.yields):
                limits.append(card.substance.max_aq_concentration)
                break
        else:
            limits.append(DEFAULT_MAX_AQ_CONCENTRATION)
    return min(limits) if limits else DEFAULT_MAX_AQ_CONCENTRATION


def apply_substance_card(
    beaker: BeakerState,
    card: Card,
    card_moles: float,
    volume_l: float,
    ledger: MaterialLedger,
) -> OperationResult:
    """Introduce a substance card's dissolution/ionization products into the beaker.

    `card_moles` is the amount of the card's formula in mol. `volume_l` is the
    volume of solution added (0 for solids and gases).
    """
    substance = card.substance
    if substance is None:
        raise OperationError("该卡不是物质卡")
    if card_moles <= EPS:
        raise OperationError("物质投入量必须大于 0")
    if volume_l > MAX_LIQUID_VOLUME_L + EPS:
        raise OperationError(f"单次加入溶液体积超过容器上限 {MAX_LIQUID_VOLUME_L:g} L")
    if substance.risk_level == "forbidden":
        raise OperationError("该物质被标记为 forbidden，不允许投入")

    if volume_l > EPS:
        beaker.liquid_volume += volume_l
        ledger.add_input("H2O", volume_l * WATER_MOL_PER_L, "l")

    produced: List[str] = []
    for y in substance.yields:
        amount = card_moles * y.coefficient
        if y.phase == "aq":
            beaker.add("dissolved_species", y.species, amount, "aq")
        elif y.phase == "s":
            beaker.add("unreacted_solids", y.species, amount, "s")
        elif y.phase == "g":
            beaker.add("gases", y.species, amount, "g")
        elif y.phase == "l" and y.species == "H2O":
            beaker.liquid_volume += amount / WATER_MOL_PER_L
        else:
            raise OperationError(f"不支持的产物相态: {y.phase}")
        # Every yield is recorded in the ledger exactly once; liquid water's
        # volume contribution is handled above and shares this single entry.
        ledger.add_input(y.species, amount, y.phase)
        produced.append(f"{display_formula(y.species)} {format_amount(amount)}")
    return OperationResult(
        f"投入 {substance.display_formula}（{format_amount(card_moles)}）：生成 " + "、".join(produced),
        {"card_id": card.id, "moles": card_moles, "volume_L": volume_l, "produced": produced},
    )


def execute_operation(
    beaker: BeakerState,
    owner: str,
    operation: str,
    params: Dict,
    ledger: MaterialLedger,
    round_no: int,
    cards: Dict[str, Card] | None = None,
) -> OperationResult:
    """Execute one operation card (or reintroduce action) on the shared beaker."""
    cards = cards or {}
    if operation == "filter":
        return _filter(beaker, owner, params, ledger, round_no)
    if operation == "dilute":
        return _dilute(beaker, params, ledger)
    if operation == "evaporate":
        return _evaporate(beaker, params, ledger, cards, "蒸发")
    if operation == "distill":
        return _distill(beaker, params, ledger, cards)
    if operation == "decant":
        return _decant(beaker, params, ledger)
    if operation == "crystallize":
        return _crystallize(beaker, params, ledger)
    if operation == "reintroduce":
        return _reintroduce(beaker, owner, params, ledger)
    raise OperationError(f"暂不支持的操作: {operation}")


def _filter(beaker: BeakerState, owner: str, params: Dict, ledger: MaterialLedger, round_no: int) -> OperationResult:
    """Remove solid particles only; dissolved ions are never removed."""
    destination = params.get("destination", "store")
    if destination not in ("store", "discard"):
        raise OperationError("过滤后必须选择丢弃（discard）或暂存（store）")
    targets = params.get("targets", "all")
    solids = _solid_amounts(beaker)
    if not solids:
        raise OperationError("操作对象不存在：烧杯内没有可过滤的固体颗粒")
    selected: Dict[str, float] = {}
    if targets == "all":
        selected = dict(solids)
    elif targets in ("precipitates", "unreacted_solids"):
        bucket = beaker.bucket(targets)
        selected = {key: entry.amount for key, entry in bucket.items() if entry.amount > EPS}
        if not selected:
            raise OperationError(f"操作对象不存在：烧杯内没有可过滤的{targets}")
    else:
        if not isinstance(targets, (list, tuple, dict)):
            raise OperationError("过滤目标格式错误")
        items = targets.items() if isinstance(targets, dict) else [(k, None) for k in targets]
        for key, amount in items:
            canonical = parse_species(key).key
            available = solids.get(canonical, 0.0)
            if available <= EPS:
                raise OperationError(f"操作对象不存在：烧杯内没有固体 {display_formula(canonical)}")
            take = available if amount is None else min(available, float(amount))
            if take <= EPS:
                raise OperationError("过滤量必须大于 0")
            selected[canonical] = take

    removed: List[str] = []
    for key, amount in sorted(selected.items()):
        from_precip = beaker.take("precipitates", key, amount)
        from_unreacted = beaker.take("unreacted_solids", key, amount - from_precip)
        actual = from_precip + from_unreacted
        if abs(actual - amount) > 1e-6:
            raise ConservationError(f"过滤物质的量不一致: {key}")
        ledger.add_removal(key, actual, "s", "filter_discard" if destination == "discard" else "filter_store")
        if destination == "store":
            bucket = "precipitates" if from_precip >= from_unreacted else "unreacted_solids"
            beaker.get_storage(owner).append(StorageItem(
                species=key,
                amount=actual,
                mass_g=Amount(key, actual, "s").mass_g,
                original_phase="s",
                original_bucket=bucket,
                owner=owner,
                stored_round=round_no,
            ))
        removed.append(f"{display_formula(key)} {format_amount(actual)}")
    dest_text = "暂存区" if destination == "store" else "丢弃"
    return OperationResult(
        f"过滤分离固体（{dest_text}）：" + "、".join(removed) + "；溶解离子未受影响",
        {"destination": destination, "removed": removed},
    )


def _dilute(beaker: BeakerState, params: Dict, ledger: MaterialLedger) -> OperationResult:
    volume_l = ml_to_l(float(params.get("volume_ml", 0.0)))
    if volume_l <= EPS:
        raise OperationError("稀释水量必须大于 0 mL")
    if beaker.liquid_volume <= EPS:
        raise OperationError("烧杯内没有溶液，无法稀释")
    if volume_l > MAX_LIQUID_VOLUME_L + EPS:
        raise OperationError(f"单次加水量超过容器上限 {MAX_LIQUID_VOLUME_L:g} L")
    beaker.liquid_volume += volume_l
    ledger.add_input("H2O", volume_l * WATER_MOL_PER_L, "l")
    return OperationResult(
        f"稀释：加入纯水 {format_volume_ml(volume_l * 1000)}，液体体积变为 {format_volume_l(min(beaker.liquid_volume, MAX_LIQUID_VOLUME_L))}"
        + ("（超出 1 L 部分将按溢出规则处理）" if beaker.liquid_volume > MAX_LIQUID_VOLUME_L + EPS else ""),
        {"volume_added_L": volume_l},
    )


def _remove_water(
    beaker: BeakerState,
    volume_l: float,
    ledger: MaterialLedger,
    cards: Dict[str, Card],
    label: str,
    enforce_solubility: bool = True,
) -> float:
    if volume_l <= EPS:
        raise OperationError(f"{label}量必须大于 0 mL")
    if beaker.liquid_volume <= EPS:
        raise OperationError("烧杯内没有液体，无法执行操作")
    requested = min(volume_l, beaker.liquid_volume)
    min_volume = 0.0
    if enforce_solubility and beaker.dissolved_species:
        max_c = _max_concentration_of(beaker, cards)
        min_volume = max(entry.amount / max_c for entry in beaker.dissolved_species.values())
    min_volume = min(min_volume, beaker.liquid_volume)
    actual = min(requested, max(0.0, beaker.liquid_volume - min_volume))
    if actual <= EPS:
        raise OperationError("溶液浓度已达 V0.1 简化上限，无法继续移除水分")
    beaker.liquid_volume -= actual
    ledger.add_removal("H2O", actual * WATER_MOL_PER_L, "l", label)
    return actual


def _with_process_temperature(beaker: BeakerState, temperature: float, action):
    """Run `action` with a temporary process temperature.

    The temperature change is local to the operation: it is restored right
    after the operation and it never leaves a heated/cooled marker behind.
    """
    original = beaker.temperature
    beaker.temperature = temperature
    try:
        return action()
    finally:
        beaker.temperature = original


def _evaporate(beaker: BeakerState, params: Dict, ledger: MaterialLedger, cards: Dict[str, Card], label: str) -> OperationResult:
    volume_l = ml_to_l(float(params.get("volume_ml", 0.0)))
    actual = _with_process_temperature(
        beaker, EVAPORATION_TEMPERATURE_C,
        lambda: _remove_water(beaker, volume_l, ledger, cards, label),
    )
    return OperationResult(
        f"{label}（操作卡自带加热过程）：移除水分 {format_volume_ml(actual * 1000)}，"
        f"剩余液体 {format_volume_l(beaker.liquid_volume)}；溶质物质的量不变，浓度升高",
        {"volume_removed_L": actual, "process_temperature_C": EVAPORATION_TEMPERATURE_C},
    )


def _distill(beaker: BeakerState, params: Dict, ledger: MaterialLedger, cards: Dict[str, Card]) -> OperationResult:
    volatile = [k for k in beaker.dissolved_species if k in VOLATILE_DISSOLVED_SPECIES]
    molecular = [k for k, e in beaker.dissolved_species.items() if not parse_species(k).is_ion]
    if volatile or molecular:
        names = "、".join(display_formula(k) for k in sorted(set(volatile + molecular)))
        raise OperationError(f"当前体系含挥发性/未电离溶质（{names}），暂不支持精确蒸馏计算")
    volume_l = ml_to_l(float(params.get("volume_ml", 0.0)))
    actual = _with_process_temperature(
        beaker, DISTILLATION_TEMPERATURE_C,
        lambda: _remove_water(beaker, volume_l, ledger, cards, "蒸馏"),
    )
    return OperationResult(
        f"蒸馏（操作卡自带加热汽化与冷凝过程）：收集蒸馏水 {format_volume_ml(actual * 1000)}，"
        f"烧杯剩余液体 {format_volume_l(beaker.liquid_volume)}（不挥发溶质全部保留）",
        {"volume_removed_L": actual, "process_temperature_C": DISTILLATION_TEMPERATURE_C},
    )


def _decant(beaker: BeakerState, params: Dict, ledger: MaterialLedger) -> OperationResult:
    if beaker.liquid_volume <= EPS:
        raise OperationError("烧杯内没有上清液，无法倾析")
    if not _solid_amounts(beaker):
        raise OperationError("操作对象不存在：没有已沉降固体，无法倾析")
    fraction = float(params.get("fraction", 0.5))
    if not (0.0 < fraction <= 0.9):
        raise OperationError("倾析比例必须在 (0, 0.9] 之间")
    dv = beaker.liquid_volume * fraction
    losses: List[str] = []
    for key, entry in sorted(list(beaker.dissolved_species.items())):
        lost = entry.amount * fraction  # n_lost = c * V_removed
        removed = beaker.take("dissolved_species", key, lost)
        ledger.add_removal(key, removed, "aq", "decant")
        if removed > EPS:
            losses.append(f"{display_formula(key)} {format_amount(removed)}")
    beaker.liquid_volume -= dv
    ledger.add_removal("H2O", dv * WATER_MOL_PER_L, "l", "decant")
    return OperationResult(
        f"倾析：移出上清液 {format_volume_ml(dv * 1000)}（按浓度损失溶质：" + ("、".join(losses) if losses else "无") + "），固体留在烧杯内",
        {"volume_removed_L": dv, "losses": losses},
    )


def _crystallize(beaker: BeakerState, params: Dict, ledger: MaterialLedger) -> OperationResult:
    if beaker.liquid_volume <= EPS:
        raise OperationError("烧杯内没有溶液，无法结晶")
    target = params.get("salt", "all")
    candidates = CRYSTALLIZATION_RULES if target == "all" else {target: CRYSTALLIZATION_RULES.get(target)}
    if any(v is None for v in candidates.values()):
        raise OperationError("当前体系暂不支持该盐的结晶计算")
    formed: List[str] = []
    # The operation card carries its own cooling process; the simplified
    # crystallization thresholds themselves are unchanged.
    def _run():
        for salt, rule in sorted(candidates.items()):
            if rule is None:
                continue
            ions = rule["ions"]
            if not all(beaker.amount_in("dissolved_species", k) > EPS for k in ions):
                continue
            mol_limit = min(beaker.amount_in("dissolved_species", k) / coeff for k, coeff in ions.items())
            concentration = mol_limit / beaker.liquid_volume
            if concentration + EPS < rule["threshold"]:
                continue
            for k, coeff in ions.items():
                removed = beaker.take("dissolved_species", k, mol_limit * coeff)
                ledger.add_removal(k, removed, "aq", "crystallize_internal")
            beaker.add("precipitates", salt, mol_limit, "s")
            ledger.add_input(salt, mol_limit, "s")
            formed.append(f"{display_formula(salt)}(s) {format_amount(mol_limit)}")

    _with_process_temperature(beaker, CRYSTALLIZATION_TEMPERATURE_C, _run)
    if not formed:
        raise OperationError("当前体系没有达到简化结晶阈值的支持盐对，暂不支持精确结晶计算")
    return OperationResult(
        "结晶（操作卡自带冷却过程）析出：" + "、".join(formed) + "（V0.1 按无水晶体简化处理）",
        {"formed": formed, "process_temperature_C": CRYSTALLIZATION_TEMPERATURE_C},
    )


def _reintroduce(beaker: BeakerState, owner: str, params: Dict, ledger: MaterialLedger) -> OperationResult:
    """Reintroduce stored solid: consumes one operation slot, no substance card."""
    storage = beaker.get_storage(owner)
    if not storage:
        raise OperationError("暂存区为空，无法重新投入")
    index = params.get("storage_index", 0)
    if not isinstance(index, int) or index < 0 or index >= len(storage):
        raise OperationError("操作对象不存在：暂存区索引无效")
    item = storage[index]
    amount = item.amount if params.get("amount") is None else min(item.amount, float(params["amount"]))
    if amount <= EPS:
        raise OperationError("重新投入量必须大于 0")
    bucket = item.original_bucket if item.original_bucket in ("precipitates", "unreacted_solids") else "precipitates"
    beaker.add(bucket, item.species, amount, "s")
    ledger.add_input(item.species, amount, "s")
    item.amount -= amount
    item.mass_g = Amount(item.species, item.amount, "s").mass_g if item.amount > EPS else 0.0
    if item.amount <= EPS:
        storage.pop(index)
    return OperationResult(
        f"重新投入暂存固体 {display_formula(item.species)} {format_amount(amount)}（消耗操作卡名额，未使用物质卡）",
        {"species": item.species, "amount": amount, "bucket": bucket},
    )


def validate_operation_preconditions(
    beaker: BeakerState,
    owner: str,
    operation: str,
    params: Dict,
) -> None:
    """Check preconditions without mutating the beaker (used by bot simulation)."""
    probe = beaker.clone()
    ledger = MaterialLedger()
    execute_operation(probe, owner, operation, params, ledger, 0)
    MassBalanceValidator.validate_transition(beaker, probe, ledger)
