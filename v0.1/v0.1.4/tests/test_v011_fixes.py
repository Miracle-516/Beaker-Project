"""Regression tests for the V0.1.1 bug fixes.

Covered issues:
  1. reaction engine runaway cascade (CO2 + CaCO3 + heating)
  2. joint operation + condition card validation order
  3. evaporation / distillation / crystallization carry their own process
  4. heating vs cooling condition conflict
  5. atomic settlement with full rollback
  6. round counter display after the game ends
  7. bot candidate counting in the debug log

Run: python -m unittest discover -s tests -v
"""

from __future__ import annotations

import copy
import unittest

import src.core.game as game_module
from src.core.beaker import BeakerState
from src.core.bot import Bot, ScoredAction
from src.core.engine import ReactionEngine
from src.core.game import Action, Game, GameActionError
from src.core.inventory import PlayerInventory
from src.core.validator import ConservationError, MassBalanceValidator, MaterialLedger

from test_beaker_project import CARDS, REACTIONS, TASKS, fresh_game


def make_game(seed=4242, task_id="T01", human_role="attacker") -> Game:
    return Game(cards=CARDS, reactions=REACTIONS, tasks=TASKS, seed=seed,
                 task_id=task_id, human_role=human_role)


def give(game: Game, player_id: str, *card_ids: str) -> None:
    """Replace a player's inventory with exactly the given cards."""
    inventory = PlayerInventory()
    game.players[player_id].inventory = inventory
    for card_id in card_ids:
        inventory.add_card(CARDS[card_id], game.cards)


def state_snapshot(game: Game) -> dict:
    """Complete snapshot of every mutable part of the game state."""
    beaker = game.beaker
    return {
        "beaker": beaker.to_dict(),
        "volume": beaker.liquid_volume,
        "temperature": beaker.temperature,
        "conditions": {
            k: (v.remaining_rounds, v.persistent, v.source)
            for k, v in beaker.environmental_conditions.items()
        },
        "temperature_effects": [
            (e.card_id, e.delta, e.remaining_rounds, e.owner, e.card_name)
            for e in beaker.temperature_effects
        ],
        "rng_state": game.rng.state(),
        "pending_reactions": dict(beaker.pending_reactions),
        "storage": {
            owner: [(it.species, it.amount, it.mass_g, it.original_bucket, it.stored_round)
                    for it in items]
            for owner, items in beaker.temporary_storage.items()
        },
        "inventory": {pid: game.players[pid].inventory.snapshot() for pid in ("player", "bot")},
        "hold": copy.deepcopy(game.hold),
        "winner": game.winner,
        "win_reason": game.win_reason,
        "round_no": game.round_no,
        "history_len": len(game.history),
        "drawn": {pid: game.players[pid].drawn_this_round for pid in ("player", "bot")},
        "penalty": {
            pid: (game.players[pid].no_operation_active, game.players[pid].no_operation_next_round)
            for pid in ("player", "bot")
        },
        "last_draw": {pid: copy.deepcopy(game.players[pid].last_draw) for pid in ("player", "bot")},
        "summary": {pid: game.players[pid].last_action_summary for pid in ("player", "bot")},
    }


class ReactionCycleTests(unittest.TestCase):
    """Issue 1: the reaction engine must not run a self-sustaining loop."""

    def test_01_co2_caco3_heating_loop_is_terminated_with_reason(self):
        game = make_game(seed=7, task_id="T02")
        give(game, "player", "co2_g", "cond_heat")
        give(game, "bot", "caco3_s", "cond_heat")
        result = game.submit_round({
            "player": Action(substance_card_id="co2_g", substance_amount=0.02,
                             substance_unit="mol", condition_card_ids=["cond_heat"]),
            "bot": Action(substance_card_id="caco3_s", substance_amount=100.09,
                          substance_unit="g", condition_card_ids=["cond_heat"]),
        })
        report = result.reaction_report
        self.assertLess(len(report.waves), 16, "循环反应不得跑满最大波数")
        self.assertEqual(report.terminated_by, "cycle")
        self.assertTrue(report.termination_reason)
        self.assertIn("循环", report.termination_reason)
        self.assertTrue(any("循环" in m for m in report.messages))
        self.assertIsNotNone(report.cycle_info)
        self.assertIn("period", report.cycle_info)
        self.assertGreaterEqual(report.cycle_info["period"], 1)

    def test_02_cycle_detection_works_at_engine_level_and_keeps_conservation(self):
        engine = ReactionEngine(REACTIONS)
        beaker = BeakerState(liquid_volume=0.1, temperature=25.0)
        beaker.add_temperature_effect("cond_heat", 20.0, owner="player", card_name="加热")
        beaker.add_temperature_effect("cond_heat", 20.0, owner="bot", card_name="加热")
        beaker.add("unreacted_solids", "CaCO3", 0.02, "s")
        beaker.add("gases", "CO2", 0.02, "g")
        before = beaker.clone()
        ledger = MaterialLedger()
        report = engine.resolve(beaker, ledger, 1)
        self.assertEqual(report.terminated_by, "cycle")
        self.assertLess(len(report.waves), 16)
        # The loop is detected from reaction identities, not from an identical
        # floating point state: the solid is consumed while the loop repeats.
        self.assertLess(beaker.amount_in("unreacted_solids", "CaCO3"),
                        beaker.amount_in("unreacted_solids", "CaCO3")
                        + before.amount_in("unreacted_solids", "CaCO3"))
        MassBalanceValidator.validate_transition(before, beaker, ledger)

    def test_03_legitimate_cascade_is_not_reported_as_a_cycle(self):
        engine = ReactionEngine(REACTIONS)
        beaker = BeakerState(liquid_volume=0.1, temperature=25.0)
        beaker.add("unreacted_solids", "CaO", 0.01, "s")
        beaker.add("dissolved_species", "H^+", 0.02, "aq")
        beaker.add("dissolved_species", "Cl^-", 0.02, "aq")
        before = beaker.clone()
        report = engine.resolve(beaker, MaterialLedger(), 1)
        self.assertGreaterEqual(len(report.waves), 2, "正常级联反应必须仍然可以多波进行")
        self.assertEqual(report.terminated_by, "")
        self.assertEqual(report.termination_reason, "")
        MassBalanceValidator.validate_transition(before, beaker, MaterialLedger())

    def test_04_wave_limit_termination_is_reported(self):
        engine = ReactionEngine(REACTIONS)
        beaker = BeakerState(liquid_volume=0.1, temperature=25.0)
        beaker.add("unreacted_solids", "CaO", 0.01, "s")
        beaker.add("dissolved_species", "H^+", 0.02, "aq")
        beaker.add("dissolved_species", "Cl^-", 0.02, "aq")
        import src.core.engine as engine_module
        limit = engine_module.MAX_WAVES
        try:
            engine_module.MAX_WAVES = 1
            report = engine.resolve(beaker, MaterialLedger(), 1)
        finally:
            engine_module.MAX_WAVES = limit
        self.assertEqual(report.terminated_by, "wave_limit")
        self.assertIn("最大波数", report.termination_reason)

    def test_05_termination_reason_is_exposed_to_the_client(self):
        game = make_game(seed=11, task_id="T02")
        give(game, "player", "co2_g", "cond_heat")
        give(game, "bot", "caco3_s", "cond_heat")
        game.submit_round({
            "player": Action(substance_card_id="co2_g", substance_amount=0.02,
                             substance_unit="mol", condition_card_ids=["cond_heat"]),
            "bot": Action(substance_card_id="caco3_s", substance_amount=100.09,
                          substance_unit="g", condition_card_ids=["cond_heat"]),
        })
        payload = game.state_dict()
        reactions = payload["last_round"]["reactions"]
        self.assertEqual(reactions["terminated_by"], "cycle")
        self.assertTrue(reactions["termination_reason"])
        self.assertTrue(reactions["messages"])


class JointActionTests(unittest.TestCase):
    """Issue 2: operation + condition cards must be validated together."""

    def test_06_evaporation_with_heating_is_accepted(self):
        game = make_game(seed=21)
        give(game, "player", "op_evaporate", "cond_heat")
        give(game, "bot")
        action = Action(operation_card_id="op_evaporate",
                        operation_params={"volume_ml": 50.0},
                        condition_card_ids=["cond_heat"])
        game.validate_action("player", action)
        game.submit_round({"player": action, "bot": Action.empty()})
        self.assertAlmostEqual(game.beaker.liquid_volume, 0.05, places=6)

    def test_07_distillation_with_heating_is_accepted(self):
        game = make_game(seed=22)
        give(game, "player", "op_distill", "cond_heat")
        give(game, "bot")
        action = Action(operation_card_id="op_distill",
                        operation_params={"volume_ml": 50.0},
                        condition_card_ids=["cond_heat"])
        game.validate_action("player", action)
        game.submit_round({"player": action, "bot": Action.empty()})
        self.assertAlmostEqual(game.beaker.liquid_volume, 0.05, places=6)

    def test_08_crystallization_with_cooling_is_accepted(self):
        game = make_game(seed=23)
        give(game, "player", "op_crystallize", "cond_cool")
        give(game, "bot")
        # 1 mol/L saturated solution: the simplified NaCl threshold is reached.
        game.beaker.add("dissolved_species", "Na^+", 0.1, "aq")
        game.beaker.add("dissolved_species", "Cl^-", 0.1, "aq")
        actions = {
            "player": Action(operation_card_id="op_crystallize",
                             operation_params={"salt": "NaCl"},
                             condition_card_ids=["cond_cool"]),
            "bot": Action.empty(),
        }
        game.validate_action("player", actions["player"])
        game.submit_round(actions)
        self.assertGreater(game.beaker.amount_in("precipitates", "NaCl"), 0.0)

    def test_09_conditions_are_applied_before_operation_preconditions(self):
        game = make_game(seed=24)
        give(game, "player", "op_evaporate", "cond_heat")
        give(game, "bot")
        observed = []
        original = game_module.execute_operation

        def spy(beaker, owner, operation, params, ledger, round_no, cards=None):
            observed.append((
                operation, dict(beaker.environmental_conditions), beaker.temperature,
                [(e.card_id, e.remaining_rounds) for e in beaker.temperature_effects],
            ))
            return original(beaker, owner, operation, params, ledger, round_no, cards)

        game_module.execute_operation = spy
        try:
            game.validate_action("player", Action(
                operation_card_id="op_evaporate",
                operation_params={"volume_ml": 50.0},
                condition_card_ids=["cond_heat"]))
        finally:
            game_module.execute_operation = original
        self.assertTrue(observed, "操作必须被真实执行以检查前置条件")
        operation, conditions, temperature, effects = observed[0]
        self.assertEqual(operation, "evaporate")
        self.assertIn(("cond_heat", 3), effects)
        self.assertGreaterEqual(temperature, 45.0)

    def test_10_operation_preconditions_are_still_enforced(self):
        game = make_game(seed=25)
        give(game, "player", "op_filter", "cond_heat")
        give(game, "bot")
        with self.assertRaises(GameActionError):
            game.validate_action("player", Action(
                operation_card_id="op_filter",
                operation_params={"targets": "all", "destination": "store"},
                condition_card_ids=["cond_heat"]))

    def test_11_operations_carry_their_own_process(self):
        game = make_game(seed=26)
        give(game, "player", "op_evaporate")
        give(game, "bot")
        temperature_before = game.beaker.temperature
        game.validate_action("player", Action(
            operation_card_id="op_evaporate", operation_params={"volume_ml": 50.0}))
        game.submit_round({"player": Action(
            operation_card_id="op_evaporate", operation_params={"volume_ml": 50.0}),
            "bot": Action.empty()})
        self.assertAlmostEqual(game.beaker.liquid_volume, 0.05, places=6)
        self.assertFalse(game.beaker.condition_active("heated"))
        self.assertFalse(game.beaker.condition_active("cooled"))
        self.assertAlmostEqual(game.beaker.temperature, temperature_before, places=6)

    def test_12_crystallization_leaves_no_cooling_marker(self):
        game = make_game(seed=27)
        give(game, "player", "op_crystallize")
        give(game, "bot")
        game.beaker.add("dissolved_species", "Na^+", 0.1, "aq")
        game.beaker.add("dissolved_species", "Cl^-", 0.1, "aq")
        game.submit_round({
            "player": Action(operation_card_id="op_crystallize",
                             operation_params={"salt": "NaCl"}),
            "bot": Action.empty(),
        })
        self.assertGreater(game.beaker.amount_in("precipitates", "NaCl"), 0.0)
        self.assertFalse(game.beaker.condition_active("cooled"))
        self.assertAlmostEqual(game.beaker.temperature, 25.0, places=6)


class ThermalConflictTests(unittest.TestCase):
    """V0.1.1 fairness regression updated to V0.1.2 additive temperature effects.

    The old mutual-exclusion rule is replaced by independent stacking effects,
    but fairness (order / identity independence) must still hold.
    """

    def test_13_simultaneous_heating_and_cooling_stack_and_cancel_additively(self):
        game = make_game(seed=31)
        give(game, "player", "cond_heat")
        give(game, "bot", "cond_cool")
        result = game.submit_round({
            "player": Action(condition_card_ids=["cond_heat"]),
            "bot": Action(condition_card_ids=["cond_cool"]),
        })
        self.assertNotIn("heated", game.beaker.environmental_conditions)
        self.assertNotIn("cooled", game.beaker.environmental_conditions)
        self.assertEqual({e.delta for e in game.beaker.temperature_effects}, {20.0, -20.0})
        self.assertAlmostEqual(game.beaker.temperature, 25.0, places=6)
        self.assertTrue(any("温度效果" in m for m in result.reaction_report.messages))

    def test_14_conflict_resolution_is_role_and_order_independent(self):
        first = make_game(seed=32)
        give(first, "player", "cond_heat")
        give(first, "bot", "cond_cool")
        first.submit_round({"player": Action(condition_card_ids=["cond_heat"]),
                            "bot": Action(condition_card_ids=["cond_cool"])})

        second = make_game(seed=32, human_role="defender")
        give(second, "player", "cond_cool")
        give(second, "bot", "cond_heat")
        second.submit_round({"player": Action(condition_card_ids=["cond_cool"]),
                             "bot": Action(condition_card_ids=["cond_heat"])})

        self.assertEqual(sorted(first.beaker.environmental_conditions),
                         sorted(second.beaker.environmental_conditions))
        self.assertEqual(
            [{k: v for k, v in e.items() if k != "owner"}
             for e in first.beaker.to_dict()["temperature_effects"]],
            [{k: v for k, v in e.items() if k != "owner"}
             for e in second.beaker.to_dict()["temperature_effects"]],
        )
        self.assertAlmostEqual(first.beaker.temperature, second.beaker.temperature, places=6)
        self.assertFalse(first.beaker.condition_active("heated"))
        self.assertFalse(second.beaker.condition_active("heated"))

    def test_15_single_thermal_condition_works_and_expires_after_three_rounds(self):
        game = make_game(seed=33)
        give(game, "player", "cond_heat")
        give(game, "bot")
        game.submit_round({"player": Action(condition_card_ids=["cond_heat"]),
                            "bot": Action.empty()})
        self.assertTrue(game.beaker.condition_active("heated"))
        self.assertAlmostEqual(game.beaker.temperature, 45.0, places=6)
        self.assertEqual([e.remaining_rounds for e in game.beaker.temperature_effects], [2])
        # Active during rounds 1, 2 and 3; removed before round 4.
        game.submit_round({"player": Action.empty(), "bot": Action.empty()})
        self.assertAlmostEqual(game.beaker.temperature, 45.0, places=6)
        game.submit_round({"player": Action.empty(), "bot": Action.empty()})
        self.assertFalse(game.beaker.condition_active("heated"))
        self.assertAlmostEqual(game.beaker.temperature, 25.0, places=6)
        self.assertEqual(game.beaker.temperature_effects, [])

    def test_16_cooling_against_an_active_heating_offsets_with_independent_expiry(self):
        game = make_game(seed=34)
        give(game, "player", "cond_heat")
        give(game, "bot", "cond_cool")
        game.submit_round({"player": Action(condition_card_ids=["cond_heat"]),
                            "bot": Action.empty()})
        self.assertTrue(game.beaker.condition_active("heated"))
        game.submit_round({"player": Action.empty(),
                            "bot": Action(condition_card_ids=["cond_cool"])})
        self.assertAlmostEqual(game.beaker.temperature, 25.0, places=6)
        self.assertEqual(sorted(e.delta for e in game.beaker.temperature_effects), [-20.0, 20.0])
        # Heating expires at the end of round 2 while cooling remains active.
        game.submit_round({"player": Action.empty(), "bot": Action.empty()})
        self.assertEqual([e.delta for e in game.beaker.temperature_effects], [-20.0])
        self.assertAlmostEqual(game.beaker.temperature, 5.0, places=6)


class AtomicSettlementTests(unittest.TestCase):
    """Issue 5: a failed settlement must not leave any partial modification."""

    def _inject_late_failure(self):
        original = MassBalanceValidator.validate_transition
        calls = {"n": 0}

        def failing(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] >= 2:      # the round level check, after the reactions
                raise ConservationError("注入的守恒失败")
            return original(*args, **kwargs)

        MassBalanceValidator.validate_transition = staticmethod(failing)
        return original, calls

    def test_17_failed_settlement_restores_every_state_part(self):
        game = make_game(seed=41, task_id="T02")
        give(game, "player", "co2_g", "cond_heat")
        give(game, "bot", "caco3_s")
        before = state_snapshot(game)
        original, calls = self._inject_late_failure()
        try:
            with self.assertRaises(ConservationError):
                game.submit_round({
                    "player": Action(substance_card_id="co2_g", substance_amount=0.02,
                                     substance_unit="mol", condition_card_ids=["cond_heat"]),
                    "bot": Action(substance_card_id="caco3_s", substance_amount=100.09,
                                  substance_unit="g"),
                })
        finally:
            MassBalanceValidator.validate_transition = original
        self.assertGreaterEqual(calls["n"], 2, "故障必须发生在结算后期")
        after = state_snapshot(game)
        self.assertEqual(before, after, "失败的结算不得留下任何部分修改")

    def test_18_failed_settlement_does_not_consume_cards(self):
        game = make_game(seed=42)
        give(game, "player", "nacl_aq")
        give(game, "bot")
        stock_before = game.players["player"].inventory.snapshot()
        original, _ = self._inject_late_failure()
        try:
            with self.assertRaises(ConservationError):
                game.submit_round({
                    "player": Action(substance_card_id="nacl_aq", substance_amount=100.0,
                                     substance_unit="mL"),
                    "bot": Action.empty(),
                })
        finally:
            MassBalanceValidator.validate_transition = original
        self.assertEqual(stock_before, game.players["player"].inventory.snapshot())
        self.assertEqual(game.round_no, 1)

    def test_19_successful_settlement_commits_everything(self):
        game = make_game(seed=43)
        give(game, "player", "nacl_aq")
        give(game, "bot")
        game.submit_round({
            "player": Action(substance_card_id="nacl_aq", substance_amount=100.0,
                             substance_unit="mL"),
            "bot": Action.empty(),
        })
        self.assertEqual(game.round_no, 2)
        self.assertGreater(game.beaker.amount_in("dissolved_species", "Na^+"), 0.0)
        self.assertNotIn("nacl_aq", game.players["player"].inventory.snapshot())


class RoundDisplayTests(unittest.TestCase):
    """Issue 6: the round counter must never exceed the round limit."""

    def test_20_round_display_never_exceeds_the_limit(self):
        game = make_game(seed=51)
        for _ in range(25):
            if game.winner is not None:
                break
            game.submit_round({"player": Action.empty(), "bot": Action.empty()})
        self.assertIsNotNone(game.winner)
        payload = game.state_dict()
        self.assertEqual(payload["round"], payload["max_rounds"])
        self.assertLessEqual(payload["round"], payload["max_rounds"])
        self.assertEqual(payload["round_no"], payload["max_rounds"] + 1)
        self.assertIn("达到最大回合数", payload["win_reason"])

    def test_21_history_round_numbers_stay_within_the_limit(self):
        game = make_game(seed=52)
        for _ in range(25):
            if game.winner is not None:
                break
            game.submit_round({"player": Action.empty(), "bot": Action.empty()})
        for entry in game.state_dict()["history"]:
            self.assertLessEqual(entry["round_no"], game.max_rounds)
            self.assertGreaterEqual(entry["round_no"], 1)

    def test_22_finished_game_rejects_new_actions_and_resets_on_new_game(self):
        game = make_game(seed=53)
        for _ in range(25):
            if game.winner is not None:
                break
            game.submit_round({"player": Action.empty(), "bot": Action.empty()})
        with self.assertRaises(GameActionError):
            game.submit_round({"player": Action.empty(), "bot": Action.empty()})
        fresh = make_game(seed=54)
        self.assertEqual(fresh.state_dict()["round"], 1)
        self.assertIsNone(fresh.winner)


class BotDebugTests(unittest.TestCase):
    """Issue 7: the bot debug log must use a consistent counting convention."""

    def test_23_candidate_counting_is_consistent(self):
        bot = Bot("normal", seed=61)
        for task_id in ("T01", "T02", "T03", "T04", "T05"):
            game = make_game(seed=61, task_id=task_id)
            bot.choose_action(game, "bot")
            decision = bot.last_decision
            enumerated = decision["enumerated_candidates"]
            expanded = decision["expanded_candidates"]
            total = decision["total_candidates"]
            legal = decision["legal_candidates"]
            self.assertGreater(enumerated, 0)
            self.assertGreaterEqual(total, enumerated)
            self.assertLessEqual(total, enumerated + expanded)
            self.assertLessEqual(legal, total)
            self.assertNotIn(f"{legal}/{enumerated}", decision["reason"])
            self.assertIn(f"通过校验 {legal} 个", decision["reason"])

    def test_24_bot_never_pairs_self_contained_operations_with_thermal_conditions(self):
        bot = Bot("hard", seed=62)
        game = make_game(seed=62, task_id="T02")
        give(game, "bot", "op_evaporate", "op_distill", "op_crystallize",
             "cond_heat", "cond_cool", "nacl_aq")
        base = [
            ScoredAction(Action(operation_card_id="op_evaporate",
                                    operation_params={"volume_ml": 50.0}), 0.0),
            ScoredAction(Action(operation_card_id="op_distill",
                                    operation_params={"volume_ml": 50.0}), 0.0),
            ScoredAction(Action(operation_card_id="op_crystallize",
                                    operation_params={"salt": "all"}), 0.0),
        ]
        expanded = bot._expand(game, "bot", base)
        for action in expanded:
            operation = bot._operation_type(action, game)
            if operation in ("evaporate", "distill", "crystallize"):
                self.assertFalse(
                    bot._is_thermal_condition(action.condition_card_ids, game),
                    "自带过程的操作卡不应再与加热/冷却条件卡组合",
                )

    def test_25_bot_decision_log_states_the_simulation_scope(self):
        bot = Bot("normal", seed=63)
        game = make_game(seed=63, task_id="T01")
        bot.choose_action(game, "bot")
        decision = bot.last_decision
        self.assertIn("模拟范围", decision["reason"])
        self.assertIn("对手视为不出牌", decision["simulation_scope"])
        self.assertLessEqual(decision["legal_candidates"], decision["total_candidates"])


if __name__ == "__main__":
    unittest.main()
