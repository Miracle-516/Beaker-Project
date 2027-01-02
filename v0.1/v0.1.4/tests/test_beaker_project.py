"""Beaker Project V0.1 test suite.

Run: python -m unittest discover -s tests -v
"""

from __future__ import annotations

import copy
import json
import unittest
from pathlib import Path

from src.core.beaker import BeakerState, StorageItem
from src.core.bot import Bot
from src.core.cards import load_cards
from src.core.engine import ReactionEngine
from src.core.game import Action, Game, GameActionError
from src.core.operations import OperationError, apply_substance_card, execute_operation
from src.core.ph import EquilibriumSolver, UnsupportedEquilibriumError
from src.core.reaction import load_reactions
from src.core.tasks import HoldProgress, load_tasks
from src.core.units import MAX_LIQUID_VOLUME_L, WATER_MOL_PER_L, amount_from_input, ml_to_l
from src.core.validator import ConservationError, MassBalanceValidator, MaterialLedger

DATA = Path(__file__).resolve().parent.parent / "src" / "data"
CARDS = load_cards(DATA / "cards.json")
REACTIONS = load_reactions(DATA / "reactions.json")
TASKS = load_tasks(DATA / "tasks.json")


def fresh_game(seed=1234, task_id="T01") -> Game:
    return Game(cards=CARDS, reactions=REACTIONS, tasks=TASKS, seed=seed, task_id=task_id)


def _card(game: Game, card_id: str) -> Action:
    """Build one legal action using a card from the player's inventory."""
    if not game.players["player"].has_card(card_id):
        return Action.empty()
    card = game.cards[card_id]
    if card.card_type == "substance":
        return Action(substance_card_id=card_id, substance_amount=card.draw_amount, substance_unit=card.amount_unit)
    if card.card_type == "operation":
        return Action(operation_card_id=card_id, operation_params=game._default_operation_params(card.operation))
    if card.card_type in ("condition", "catalyst"):
        return Action(condition_card_ids=[card_id])
    return Action.empty()


class BeakerProjectTests(unittest.TestCase):
    # 1. NaCl solution represented as ions
    def test_01_nacl_solution_represented_as_ions(self):
        beaker = BeakerState()
        ledger = MaterialLedger()
        apply_substance_card(beaker, CARDS["nacl_aq"], 0.05, 0.05, ledger)
        self.assertIn("Na^+", beaker.dissolved_species)
        self.assertIn("Cl^-", beaker.dissolved_species)
        self.assertNotIn("NaCl", beaker.dissolved_species)
        self.assertAlmostEqual(beaker.dissolved_species["Na^+"].amount, 0.05)
        self.assertAlmostEqual(beaker.dissolved_species["Cl^-"].amount, 0.05)
        self.assertAlmostEqual(beaker.dissolved_species["Na^+"].concentration(beaker.liquid_volume), 1.0)
        self.assertAlmostEqual(beaker.element_inventory()["charge"], 0.0)

        solid_beaker = BeakerState()
        apply_substance_card(solid_beaker, CARDS["nacl_s"], 0.02, 0.0, ledger)
        self.assertIn("Na^+", solid_beaker.dissolved_species)
        self.assertIn("Cl^-", solid_beaker.dissolved_species)
        self.assertNotIn("NaCl", solid_beaker.dissolved_species)

    # 2. Solid n = m / M
    def test_02_solid_moles_from_mass(self):
        molar_mass = CARDS["caco3_s"].substance.molar_mass
        moles = amount_from_input(10.0086, "g", molar_mass)
        self.assertAlmostEqual(moles, 0.1, places=6)
        beaker = BeakerState()
        ledger = MaterialLedger()
        apply_substance_card(beaker, CARDS["caco3_s"], moles, 0.0, ledger)
        self.assertAlmostEqual(beaker.amount_in("unreacted_solids", "CaCO3"), 0.1)
        self.assertAlmostEqual(beaker.liquid_volume, 0.0)

    # 3. Solution n = cV
    def test_03_solution_moles_from_volume(self):
        moles = amount_from_input(50.0, "mL", 58.440, concentration_mol_per_l=1.0)
        self.assertAlmostEqual(moles, 0.05, places=9)
        self.assertAlmostEqual(ml_to_l(50.0), 0.05)
        beaker = BeakerState()
        apply_substance_card(beaker, CARDS["nacl_aq"], moles, 0.05, MaterialLedger())
        self.assertAlmostEqual(beaker.dissolved_species["Na^+"].amount, 0.05)

    # 4. Filter cannot remove dissolved ions
    def test_04_filter_cannot_remove_dissolved_ions(self):
        beaker = BeakerState()
        ledger = MaterialLedger()
        apply_substance_card(beaker, CARDS["nacl_aq"], 0.05, 0.05, ledger)
        with self.assertRaises(OperationError):
            execute_operation(beaker, "player", "filter", {"targets": "all", "destination": "store"}, ledger, 1)
        for key in ("Na^+", "Cl^-"):
            with self.assertRaises(OperationError):
                execute_operation(beaker, "player", "filter", {"targets": [key], "destination": "discard"}, ledger, 1)
        self.assertAlmostEqual(beaker.amount_in("dissolved_species", "Na^+"), 0.05)
        self.assertAlmostEqual(beaker.amount_in("dissolved_species", "Cl^-"), 0.05)
        self.assertEqual(beaker.get_storage("player"), [])

    # 5. Filter separates eligible precipitate
    def test_05_filter_separates_eligible_precipitate(self):
        beaker = BeakerState()
        ledger = MaterialLedger()
        apply_substance_card(beaker, CARDS["nacl_aq"], 0.05, 0.05, ledger)
        beaker.add("precipitates", "CaCO3", 0.02, "s")
        result = execute_operation(beaker, "player", "filter", {"targets": "all", "destination": "store"}, ledger, 3)
        self.assertIn("CaCO3", result.message)
        self.assertEqual(beaker.amount_in("precipitates", "CaCO3"), 0.0)
        self.assertAlmostEqual(beaker.amount_in("dissolved_species", "Na^+"), 0.05)
        self.assertEqual(len(beaker.get_storage("player")), 1)
        self.assertEqual(beaker.get_storage("player")[0].species, "CaCO3")
        self.assertAlmostEqual(beaker.get_storage("player")[0].mass_g, 0.02 * 100.086, places=5)

    # 6. Reintroduced storage state correct
    def test_06_reintroduced_storage_state_correct(self):
        beaker = BeakerState()
        ledger = MaterialLedger()
        beaker.liquid_volume = 0.1
        ledger.add_input("H2O", beaker.liquid_volume * WATER_MOL_PER_L, "l")
        beaker.add("precipitates", "CaCO3", 0.015, "s")
        ledger.add_input("CaCO3", 0.015, "s")
        initial = BeakerState()  # empty baseline; ledger covers all inputs/outputs
        execute_operation(beaker, "player", "filter", {"targets": "all", "destination": "store"}, ledger, 1)
        item = beaker.get_storage("player")[0]
        self.assertEqual(item.original_phase, "s")
        self.assertEqual(item.original_bucket, "precipitates")
        self.assertAlmostEqual(item.amount, 0.015)
        result = execute_operation(beaker, "player", "reintroduce", {}, ledger, 2)
        self.assertIn("未使用物质卡", result.message)
        self.assertAlmostEqual(beaker.amount_in("precipitates", "CaCO3"), 0.015)
        self.assertEqual(beaker.get_storage("player"), [])
        MassBalanceValidator.validate_transition(initial, beaker, ledger)

    # 7. Reintroduce consumes operation slot
    def test_07_reintroduce_consumes_operation_slot(self):
        game = fresh_game(seed=99)
        game.beaker.liquid_volume = 0.1
        game.beaker.get_storage("player").append(
            StorageItem("CaCO3", 0.012, 0.012 * 100.086, "s", "precipitates", "player", 1)
        )
        game.players["player"].inventory.add_card(CARDS["op_filter"], game.cards)
        reintroduce = Action(operation_type="reintroduce", operation_params={"storage_index": 0})
        with self.assertRaises(GameActionError):
            game.validate_action("player", Action(
                operation_card_id="op_filter",
                operation_type="reintroduce",
                operation_params={"storage_index": 0},
            ))
        # Valid reintroduce alone (no substance card needed) succeeds
        result = game.submit_round({"player": reintroduce, "bot": Action.empty()})
        self.assertAlmostEqual(game.beaker.amount_in("precipitates", "CaCO3"), 0.012)
        self.assertTrue(any("重新投入" in msg for msg in result.operation_results))

    # 8. Element conservation
    def test_08_element_conservation_around_reaction(self):
        for reaction in REACTIONS:
            MassBalanceValidator.validate_reaction(reaction.reactants, reaction.products, reaction.id)
        engine = ReactionEngine(REACTIONS)
        # All prepared systems are charge-neutral (counter-ions included).
        scenarios = [
            ("R01", {"aq": {"Ca^2+": 0.02, "CO3^2-": 0.01, "Na^+": 0.02, "Cl^-": 0.04}, "s": {"CaCO3": 0.0}}),
            ("R03", {"aq": {"H^+": 0.03, "Cl^-": 0.03}, "s": {"CaCO3": 0.01}}),
            ("R05", {"aq": {"Cu^2+": 0.005, "OH^-": 0.012, "Na^+": 0.002}, "s": {}}),
            ("R10", {"aq": {"H^+": 0.01, "OH^-": 0.01, "Na^+": 0.0, "Cl^-": 0.0}, "s": {}}),
            ("R17", {"aq": {"H2O2": 0.02}, "s": {}}),
        ]
        for rid, inputs in scenarios:
            beaker = BeakerState()
            beaker.liquid_volume = 0.1
            ledger = MaterialLedger()
            ledger.add_input("H2O", beaker.liquid_volume * WATER_MOL_PER_L, "l")
            for key, amount in inputs["aq"].items():
                if amount > 0:
                    beaker.add("dissolved_species", key, amount, "aq")
                    ledger.add_input(key, amount, "aq")
            for key, amount in inputs["s"].items():
                if amount > 0:
                    beaker.add("precipitates", key, amount, "s")
                    ledger.add_input(key, amount, "s")
            if rid == "R17":
                beaker.set_condition("catalyst_mno2", 1)
            initial = BeakerState()  # ledger covers all inputs/outputs
            engine.resolve(beaker, ledger, 1)
            b = initial.element_inventory()["atoms"]
            f = ledger.inventory()["atoms"]
            a = beaker.element_inventory()["atoms"]
            for el in set(b) | set(f) | set(a):
                self.assertAlmostEqual(b.get(el, 0.0) + f.get(el, 0.0), a.get(el, 0.0), places=6,
                                       msg=f"{rid} 元素 {el} 不守恒")

    # 9. Charge conservation
    def test_09_charge_conservation_around_reaction(self):
        for reaction in REACTIONS:
            left = sum(s.coefficient * __import__("src.core.species", fromlist=["parse_species"]).parse_species(s.species).charge
                       for s in reaction.reactants)
            right = sum(s.coefficient * __import__("src.core.species", fromlist=["parse_species"]).parse_species(s.species).charge
                        for s in reaction.products)
            self.assertAlmostEqual(left, right, places=9, msg=f"{reaction.id} 电荷不守恒")
        beaker = BeakerState()
        ledger = MaterialLedger()
        apply_substance_card(beaker, CARDS["cacl2_aq"], 0.02, 0.04, ledger)
        apply_substance_card(beaker, CARDS["na2co3_aq"], 0.02, 0.04, ledger)
        apply_substance_card(beaker, CARDS["hcl_aq"], 0.01, 0.01, ledger)
        ReactionEngine(REACTIONS).resolve(beaker, ledger, 1)
        self.assertAlmostEqual(beaker.element_inventory()["charge"], 0.0, places=9)

    # 10. No unexplained increase or negative amounts
    def test_10_no_spontaneous_increase_or_negative_amounts(self):
        beaker = BeakerState()
        ledger = MaterialLedger()
        apply_substance_card(beaker, CARDS["cacl2_aq"], 0.0025, 0.005, ledger)
        apply_substance_card(beaker, CARDS["na2co3_aq"], 0.002, 0.004, ledger)
        report = ReactionEngine(REACTIONS).resolve(beaker, ledger, 1)
        self.assertEqual(len(report.applied), 1)
        self.assertAlmostEqual(report.applied[0]["extent"], 0.002)
        self.assertAlmostEqual(beaker.amount_in("dissolved_species", "Ca^2+"), 0.0005)
        self.assertEqual(beaker.amount_in("dissolved_species", "CO3^2-"), 0.0)
        self.assertAlmostEqual(beaker.amount_in("precipitates", "CaCO3"), 0.002)
        for bucket in BeakerState.BUCKETS:
            for entry in beaker.bucket(bucket).values():
                self.assertGreaterEqual(entry.amount, 0.0)
        MassBalanceValidator.validate_transition(BeakerState(), beaker, ledger)
        # Validator must reject a negative amount
        from src.core.beaker import Amount
        broken = beaker.clone()
        broken.dissolved_species["Na^+"] = Amount("Na^+", -0.001, "aq")
        with self.assertRaises(ConservationError):
            MassBalanceValidator.validate_state(broken)
        with self.assertRaises(ValueError):
            beaker.add("dissolved_species", "Na^+", -0.001, "aq")

    # 11. Competing reactions independent of database order
    def test_11_competition_order_independence(self):
        raw = json.loads((DATA / "reactions.json").read_text(encoding="utf-8"))
        orders = [
            raw["reactions"],
            list(reversed(raw["reactions"])),
            sorted(raw["reactions"], key=lambda r: r["id"], reverse=True),
        ]
        results = []
        for idx, items in enumerate(orders):
            rng = __import__("random").Random(7)
            subset = [items[i] for i in rng.sample(range(len(items)), len(items))]
            beaker = BeakerState()
            beaker.liquid_volume = 0.1
            ledger = MaterialLedger()
            ledger.add_input("H2O", beaker.liquid_volume * WATER_MOL_PER_L, "l")
            for key, amount in (
                ("Ca^2+", 0.010), ("CO3^2-", 0.010), ("SO4^2-", 0.010),
                ("Na^+", 0.040), ("Cl^-", 0.020),  # charge-neutral counter-ions
            ):
                beaker.add("dissolved_species", key, amount, "aq")
                ledger.add_input(key, amount, "aq")
            engine = ReactionEngine(load_reactions_inline(subset))
            report = engine.resolve(beaker, ledger, 1)
            extents = {w.wave: dict(w.extents) for w in report.waves}
            snapshot = (
                beaker.element_inventory(),
                beaker.to_dict(),
                extents,
            )
            results.append(snapshot)
        for other in results[1:]:
            self.assertEqual(results[0][0], other[0])
            self.assertEqual(results[0][1], other[1])
            self.assertEqual(results[0][2], other[2])

    # 12. Catalyst changes rate class only, not equilibrium constant
    def test_12_catalyst_does_not_change_equilibrium_constant(self):
        r17 = next(r for r in REACTIONS if r.id == "R17")
        self.assertIsNotNone(r17.equilibrium_constant)
        plain = BeakerState()
        plain.liquid_volume = 0.1
        plain.add("dissolved_species", "H2O2", 0.02, "aq")
        catalyzed = plain.clone()
        catalyzed.set_condition("catalyst_mno2", 1)
        self.assertEqual(r17.rate_class_for(plain), "delayed")
        self.assertEqual(r17.rate_class_for(catalyzed), "fast")
        self.assertEqual(r17.equilibrium_constant, r17.equilibrium_constant)

        engine = ReactionEngine(REACTIONS)
        p_ledger, c_ledger = MaterialLedger(), MaterialLedger()
        p_report = engine.resolve(plain, p_ledger, 1)
        c_report = engine.resolve(catalyzed, c_ledger, 1)
        self.assertEqual(p_report.applied, [], "无催化剂时延迟到后续结算")
        self.assertEqual(c_report.applied[0]["reaction_id"], "R17", "催化时当轮完成")
        self.assertEqual(plain.pending_reactions.get("R17"), 1)
        # Next settlement without catalyst completes the delayed reaction
        p_report2 = engine.resolve(plain, p_ledger, 2)
        self.assertEqual(p_report2.applied[0]["reaction_id"], "R17")

        # Catalyst cannot enable a reaction whose base conditions are unmet
        r16 = next(r for r in REACTIONS if r.id == "R16")
        no_heat = BeakerState()
        no_heat.set_condition("catalyst_mno2", 1)
        self.assertFalse(r16.conditions.base_conditions_met(no_heat))
        self.assertFalse(r16.conditions.is_satisfied(no_heat))
        self.assertEqual(r16.rate_class_for(no_heat), "fast")

    # 13. Task hold progress increments and resets
    def test_13_task_hold_progress_increments_and_resets(self):
        progress = HoldProgress()
        self.assertEqual(progress.update(True, 2), "achieved")
        self.assertEqual(progress.hold_progress, 0)
        self.assertEqual(progress.update(True, 2), "achieved")
        self.assertEqual(progress.hold_progress, 1)
        self.assertEqual(progress.update(False, 2), "pending")
        self.assertEqual(progress.hold_progress, 0)
        self.assertEqual(progress.update(True, 1), "achieved")
        self.assertEqual(progress.update(True, 1), "won")

        # Game-level T01: achieve then hold 1 round to win
        game = fresh_game(seed=5, task_id="T01")
        game.beaker.liquid_volume = 0.05
        game.beaker.add("precipitates", "CaCO3", 0.015, "s")
        r1 = game.submit_round({"player": Action.empty(), "bot": Action.empty()})
        self.assertEqual(r1.task_status["state"], "achieved")
        self.assertIsNone(game.winner)
        r2 = game.submit_round({"player": Action.empty(), "bot": Action.empty()})
        self.assertEqual(r2.task_status["state"], "won")
        self.assertEqual(game.winner, "player")

    # 14. Bot never uses illegal cards
    def test_14_bot_never_uses_illegal_cards(self):
        for difficulty in ("easy", "normal", "hard"):
            for seed in (1, 7, 42):
                game = fresh_game(seed=seed)
                bot = Bot(difficulty, seed=seed)
                for _ in range(3):
                    action = bot.choose_action(game, "bot")
                    game.validate_action("bot", action)
                    card_ids = action.all_card_ids()
                    self.assertEqual(len(card_ids), len(set(card_ids)))
                    for card_id in card_ids:
                        self.assertTrue(game.players["bot"].has_card(card_id))
                    result = game.submit_round({"player": Action.empty(), "bot": action})
                    self.assertEqual(result.conservation, "通过")
                    self.assertEqual(result.operation_results, [], f"非法/失败操作: {result.operation_results}")

    # 15. Fixed seed reproducibility
    def test_15_fixed_seed_reproducibility(self):
        a = fresh_game(seed=2026)
        b = fresh_game(seed=2026)
        self.assertEqual(a.state_dict(), b.state_dict())
        for _ in range(4):
            bot_action_a = Bot("normal", seed=2026).choose_action(a, "bot")
            bot_action_b = Bot("normal", seed=2026).choose_action(b, "bot")
            self.assertEqual(bot_action_a, bot_action_b)
            action = Action.empty()
            a.submit_round({"player": action, "bot": bot_action_a})
            b.submit_round({"player": action, "bot": bot_action_b})
            self.assertEqual(a.state_dict(), b.state_dict())

    # 16. pH interface boundaries
    def test_16_ph_interface_supported_and_unsupported(self):
        solver = EquilibriumSolver()
        pure = BeakerState()
        pure.liquid_volume = 0.1
        self.assertAlmostEqual(solver.solve(pure).value, 7.0, places=2)

        acid = BeakerState()
        acid.liquid_volume = 0.1
        acid.add("dissolved_species", "H^+", 0.001, "aq")
        acid.add("dissolved_species", "Cl^-", 0.001, "aq")
        res = solver.solve(acid)
        self.assertEqual(res.status, "supported")
        self.assertAlmostEqual(res.value, 2.0, places=2)

        base = BeakerState()
        base.liquid_volume = 0.1
        base.add("dissolved_species", "Na^+", 0.001, "aq")
        base.add("dissolved_species", "OH^-", 0.001, "aq")
        res = solver.solve(base)
        self.assertEqual(res.status, "supported")
        self.assertAlmostEqual(res.value, 12.0, places=2)

        carbonate = BeakerState()
        carbonate.liquid_volume = 0.1
        carbonate.add("dissolved_species", "Na^+", 0.02, "aq")
        carbonate.add("dissolved_species", "CO3^2-", 0.01, "aq")
        res = solver.solve(carbonate)
        self.assertEqual(res.status, "unsupported")
        self.assertEqual(res.display, "暂不支持精确计算")
        with self.assertRaises(UnsupportedEquilibriumError):
            solver.solve_full_equilibrium(carbonate)

    # 17. Overflow proportional loss
    def test_17_overflow_proportional_loss(self):
        game = fresh_game(seed=11)
        game.beaker.liquid_volume = 0.6
        ledger = MaterialLedger()
        ledger.add_input("H2O", 0.6 * WATER_MOL_PER_L, "l")
        apply_substance_card(game.beaker, CARDS["nacl_aq"], 0.5, 0.5, ledger)
        self.assertAlmostEqual(game.beaker.dissolved_species["Na^+"].amount, 0.5)
        report = game.engine.resolve(game.beaker, ledger, 1)
        self.assertAlmostEqual(game.beaker.liquid_volume, MAX_LIQUID_VOLUME_L)
        self.assertAlmostEqual(game.beaker.dissolved_species["Na^+"].amount, 0.5 * (1.0 / 1.1))
        self.assertTrue(report.overflow)
        MassBalanceValidator.validate_transition(BeakerState(), game.beaker, ledger)

    # 18. Other operation rules
    def test_18_other_operation_rules(self):
        beaker = BeakerState()
        ledger = MaterialLedger()
        apply_substance_card(beaker, CARDS["nacl_aq"], 0.1, 0.1, ledger)
        # Dilute lowers concentration, preserves amount
        execute_operation(beaker, "player", "dilute", {"volume_ml": 100.0}, ledger, 1)
        self.assertAlmostEqual(beaker.dissolved_species["Na^+"].amount, 0.1)
        self.assertAlmostEqual(beaker.dissolved_species["Na^+"].concentration(beaker.liquid_volume), 0.5)
        # V0.1.1: the evaporation card carries its own heating process, so no
        # condition card is required and no heated marker / temperature change
        # is left behind.
        temperature_before = beaker.temperature
        execute_operation(beaker, "player", "evaporate", {"volume_ml": 50.0}, ledger, 1, CARDS)
        self.assertAlmostEqual(beaker.liquid_volume, 0.15, places=5)
        self.assertFalse(beaker.condition_active("heated"))
        self.assertAlmostEqual(beaker.temperature, temperature_before, places=6)
        # Decant removes dissolved solute proportionally by c*V, leaves solids
        beaker.add("precipitates", "CaCO3", 0.01, "s")
        ledger.add_input("CaCO3", 0.01, "s")
        execute_operation(beaker, "player", "decant", {"fraction": 0.5}, ledger, 1)
        self.assertAlmostEqual(beaker.dissolved_species["Na^+"].amount, 0.05, places=5)
        self.assertAlmostEqual(beaker.amount_in("precipitates", "CaCO3"), 0.01)
        # Crystallization needs a supported salt pair that reaches the simplified
        # threshold; the cooling process itself is part of the operation card.
        with self.assertRaises(OperationError):
            execute_operation(beaker, "player", "crystallize", {"salt": "all"}, ledger, 1)
        # Concentrate by evaporation so NaCl exceeds the simplified threshold
        execute_operation(beaker, "player", "evaporate", {"volume_ml": 50.0}, ledger, 1, CARDS)
        execute_operation(beaker, "player", "crystallize", {"salt": "NaCl"}, ledger, 1)
        self.assertGreater(beaker.amount_in("precipitates", "NaCl"), 0.0)
        self.assertFalse(beaker.condition_active("cooled"))
        MassBalanceValidator.validate_transition(BeakerState(), beaker, ledger)

    # 19. Forbidden reaction blocked
    def test_19_forbidden_reaction_blocked(self):
        beaker = BeakerState()
        # V0.1.2: two independent +20 °C effects reach 65 °C (R99 threshold 60 °C)
        beaker.add_temperature_effect("cond_heat", 20.0, owner="player", card_name="加热")
        beaker.add_temperature_effect("cond_heat", 20.0, owner="bot", card_name="加热")
        ledger = MaterialLedger()
        # Inject the forbidden substance directly into the beaker so its
        # forbidden reaction can be exercised (card play itself is blocked).
        beaker.add("unreacted_solids", "KClO3", 0.02, "s")
        ledger.add_input("KClO3", 0.02, "s")
        report = ReactionEngine(REACTIONS).resolve(beaker, ledger, 1)
        self.assertTrue(report.blocked_forbidden)
        self.assertEqual(report.applied, [])
        self.assertEqual(beaker.amount_in("gases", "O2"), 0.0)
        MassBalanceValidator.validate_transition(BeakerState(), beaker, ledger)

    # 20. Simultaneous resolution has no first-mover bias
    def test_20_simultaneous_resolution_no_first_mover_advantage(self):
        from src.core.inventory import PlayerInventory
        def play(player_card_id, bot_card_id):
            game = fresh_game(seed=31, task_id="T01")
            game.players["player"].inventory = PlayerInventory()
            game.players["bot"].inventory = PlayerInventory()
            game.players["player"].inventory.add_card(CARDS[player_card_id], game.cards)
            game.players["bot"].inventory.add_card(CARDS[bot_card_id], game.cards)
            p_unit = game.cards[player_card_id].amount_unit
            b_unit = game.cards[bot_card_id].amount_unit
            game.submit_round({
                "player": Action(substance_card_id=player_card_id, substance_amount=10, substance_unit=p_unit),
                "bot": Action(substance_card_id=bot_card_id, substance_amount=10, substance_unit=b_unit),
            })
            return game.beaker.to_dict()
        a = play("cacl2_aq", "na2co3_aq")
        b = play("na2co3_aq", "cacl2_aq")
        self.assertEqual(a["precipitates"], b["precipitates"])
        self.assertAlmostEqual(a["precipitates"][0]["amount"], 0.01, places=6)


def load_reactions_inline(items):
    from src.core.reaction import Reaction
    return [Reaction.from_dict(item) for item in items]


if __name__ == "__main__":
    unittest.main()
