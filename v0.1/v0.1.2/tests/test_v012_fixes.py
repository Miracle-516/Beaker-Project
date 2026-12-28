"""V0.1.2 feature tests: independent temperature effects, automatic round-start
draw, data-driven amount increments, and regression of core rules.

Run: python -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from src.core.beaker import BeakerState
from src.core.bot import Bot
from src.core.game import Action, Game, GameActionError
from src.core.inventory import PlayerInventory, to_canonical_amount, validate_increment
from src.core.reaction import ReactionCondition
from src.core.validator import ConservationError, MassBalanceValidator

from test_beaker_project import CARDS, REACTIONS, TASKS, fresh_game
from test_v011_fixes import give, make_game, state_snapshot

STATIC_DIR = Path(__file__).resolve().parent.parent / "src" / "web" / "static"


def effects_summary(game: Game):
    return [(e.delta, e.remaining_rounds) for e in game.beaker.temperature_effects]


class TemperatureEffectTests(unittest.TestCase):
    def test_01_single_heating_effect_immediate(self):
        game = make_game(seed=201)
        give(game, "player", "cond_heat")
        give(game, "bot")
        game.submit_round({"player": Action(condition_card_ids=["cond_heat"]), "bot": Action.empty()})
        self.assertAlmostEqual(game.beaker.temperature, 45.0)
        self.assertEqual(effects_summary(game), [(20.0, 2)])
        self.assertNotIn("heated", game.beaker.environmental_conditions)
        self.assertNotIn("cooled", game.beaker.environmental_conditions)
        self.assertTrue(game.beaker.condition_active("heated"))
        self.assertFalse(game.beaker.condition_active("cooled"))

    def test_02_single_cooling_effect_immediate(self):
        game = make_game(seed=202)
        give(game, "player", "cond_cool")
        give(game, "bot")
        game.submit_round({"player": Action(condition_card_ids=["cond_cool"]), "bot": Action.empty()})
        self.assertAlmostEqual(game.beaker.temperature, 5.0)
        self.assertEqual(effects_summary(game), [(-20.0, 2)])
        self.assertTrue(game.beaker.condition_active("cooled"))
        self.assertFalse(game.beaker.condition_active("heated"))

    def test_03_multiple_heating_effects_stack_and_expire_together(self):
        game = make_game(seed=203)
        give(game, "player", "cond_heat")
        give(game, "bot", "cond_heat")
        game.submit_round({"player": Action(condition_card_ids=["cond_heat"]),
                           "bot": Action(condition_card_ids=["cond_heat"])})
        self.assertAlmostEqual(game.beaker.temperature, 65.0)
        self.assertEqual(effects_summary(game), [(20.0, 2), (20.0, 2)])
        game.submit_round({"player": Action.empty(), "bot": Action.empty()})
        self.assertAlmostEqual(game.beaker.temperature, 65.0)
        game.submit_round({"player": Action.empty(), "bot": Action.empty()})
        self.assertAlmostEqual(game.beaker.temperature, 25.0)
        self.assertEqual(game.beaker.temperature_effects, [])

    def test_04_multiple_cooling_effects_stack_and_respect_min_bound(self):
        game = make_game(seed=204)
        give(game, "player", "cond_cool")
        give(game, "bot", "cond_cool")
        game.submit_round({"player": Action(condition_card_ids=["cond_cool"]),
                           "bot": Action(condition_card_ids=["cond_cool"])})
        self.assertAlmostEqual(game.beaker.temperature, 5.0)
        self.assertEqual(effects_summary(game), [(-20.0, 2), (-20.0, 2)])
        game.submit_round({"player": Action.empty(), "bot": Action.empty()})
        self.assertAlmostEqual(game.beaker.temperature, 5.0)
        game.submit_round({"player": Action.empty(), "bot": Action.empty()})
        self.assertAlmostEqual(game.beaker.temperature, 25.0)
        self.assertEqual(game.beaker.temperature_effects, [])

    def test_05_heating_and_cooling_cancel_additively(self):
        game = make_game(seed=205)
        give(game, "player", "cond_heat")
        give(game, "bot", "cond_cool")
        game.submit_round({"player": Action(condition_card_ids=["cond_heat"]),
                           "bot": Action(condition_card_ids=["cond_cool"])})
        self.assertAlmostEqual(game.beaker.temperature, 25.0)
        self.assertEqual(sorted(effects_summary(game)), [(-20.0, 2), (20.0, 2)])

    def test_06_spec_round_by_round_example(self):
        """Exact progression from the design spec: 5, 25, 45, 65, 45, 25 °C.

        Temperatures are observed at decision time of each round (before the
        round-end decrement), using tick=False simulation for each round.
        """
        game = make_game(seed=206)
        expected = [5.0, 25.0, 45.0, 65.0, 45.0, 25.0]
        played = ["cond_cool", "cond_heat", "cond_heat", None, None, None]
        for card_id, expect_temp in zip(played, expected):
            if card_id:
                give(game, "player", card_id)
            actions = {
                "player": Action(condition_card_ids=[card_id] if card_id else []),
                "bot": Action.empty(),
            }
            sim_game, _ = game.simulated_game(actions)
            self.assertAlmostEqual(sim_game.beaker.temperature, expect_temp)
            game.submit_round(actions)

    def test_07_bounds_clamp_only_final_temperature_not_effect_delta(self):
        beaker = BeakerState(liquid_volume=0.1, temperature=25.0)
        beaker.add_temperature_effect("cond_heat", 20.0, remaining_rounds=3)
        beaker.add_temperature_effect("cond_heat", 20.0, remaining_rounds=2)
        beaker.add_temperature_effect("cond_heat", 20.0, remaining_rounds=1)
        self.assertAlmostEqual(beaker.temperature, 65.0)
        self.assertEqual([e.delta for e in beaker.temperature_effects], [20.0, 20.0, 20.0])
        beaker.tick_temperature_effects()  # 2 effects left -> 65
        self.assertAlmostEqual(beaker.temperature, 65.0)
        beaker.tick_temperature_effects()  # 1 effect left -> 45
        self.assertAlmostEqual(beaker.temperature, 45.0)
        self.assertEqual([e.delta for e in beaker.temperature_effects], [20.0])
        beaker.tick_temperature_effects()
        self.assertAlmostEqual(beaker.temperature, 25.0)

        cold = BeakerState(liquid_volume=0.1, temperature=25.0)
        for _ in range(4):
            cold.add_temperature_effect("cond_cool", -20.0)
        self.assertAlmostEqual(cold.temperature, 5.0)
        self.assertEqual([e.delta for e in cold.temperature_effects], [-20.0] * 4)

    def test_08_simultaneous_heat_and_cool_is_order_and_role_independent(self):
        def run(human_role, order):
            game = make_game(seed=208, human_role=human_role)
            give(game, "player", "cond_heat")
            give(game, "bot", "cond_cool")
            actions = {
                "player": Action(condition_card_ids=["cond_heat"]),
                "bot": Action(condition_card_ids=["cond_cool"]),
            }
            # Pass actions in a different dict insertion order.
            ordered = {k: actions[k] for k in order}
            game.submit_round(ordered)
            data = game.beaker.to_dict()
            return data["temperature_C"], [
                {k: v for k, v in e.items() if k != "owner"} for e in data["temperature_effects"]
            ]

        self.assertEqual(run("attacker", ("player", "bot")), run("attacker", ("bot", "player")))
        self.assertEqual(run("attacker", ("player", "bot")), run("defender", ("player", "bot")))

    def test_09_ordinary_conditions_and_catalyst_keep_original_duration(self):
        game = make_game(seed=209)
        give(game, "player", "cond_light", "cat_mno2")
        give(game, "bot")
        game.submit_round({"player": Action(condition_card_ids=["cond_light", "cat_mno2"]),
                           "bot": Action.empty()})
        self.assertEqual(game.beaker.environmental_conditions["light"].remaining_rounds, 1)
        self.assertNotIn("catalyst_mno2", game.beaker.environmental_conditions)
        game.submit_round({"player": Action.empty(), "bot": Action.empty()})
        self.assertEqual(game.beaker.environmental_conditions, {})

    def test_10_operations_do_not_change_global_temperature_effects(self):
        for card_id, params in (("op_evaporate", {"volume_ml": 50.0}),
                                ("op_crystallize", {"salt": "NaCl"})):
            def setup(seed):
                game = make_game(seed=seed)
                give(game, "player", card_id)
                give(game, "bot")
                game.beaker.add_temperature_effect("cond_heat", 20.0, owner="player", card_name="加热")
                game.beaker.add_temperature_effect("cond_heat", 20.0, owner="bot", card_name="加热")
                if card_id == "op_crystallize":
                    game.beaker.add("dissolved_species", "Na^+", 0.1, "aq")
                    game.beaker.add("dissolved_species", "Cl^-", 0.1, "aq")
                return game

            with_op, without_op = setup(210), setup(210)
            with_op.submit_round({
                "player": Action(operation_card_id=card_id, operation_params=params),
                "bot": Action.empty(),
            })
            without_op.submit_round({"player": Action.empty(), "bot": Action.empty()})
            self.assertEqual(with_op.beaker.to_dict()["temperature_effects"],
                             without_op.beaker.to_dict()["temperature_effects"])
            self.assertAlmostEqual(with_op.beaker.temperature, without_op.beaker.temperature)
            self.assertAlmostEqual(with_op.beaker.compute_temperature(), with_op.beaker.temperature)
            self.assertNotIn("heated", with_op.beaker.environmental_conditions)

    def test_11_temperature_dependent_reactions_use_explicit_thresholds(self):
        r16 = next(r for r in REACTIONS if r.id == "R16")
        r18 = next(r for r in REACTIONS if r.id == "R18")
        r99 = next(r for r in REACTIONS if r.id == "R99")
        self.assertEqual(r16.conditions.temperature_min, 60.0)
        self.assertEqual(r18.conditions.temperature_min, 45.0)
        self.assertEqual(r99.conditions.temperature_min, 60.0)
        # No old heated/cooled markers in reaction conditions.
        self.assertTrue(all("heated" not in r.conditions.required and "cooled" not in r.conditions.required
                            for r in REACTIONS))

        def beaker_at(temp):
            b = BeakerState(liquid_volume=0.1, temperature=temp)
            b.add("dissolved_species", "NH4^+", 0.02, "aq")
            b.add("dissolved_species", "OH^-", 0.02, "aq")
            b.add("dissolved_species", "Na^+", 0.02, "aq")
            b.add("dissolved_species", "Cl^-", 0.02, "aq")
            return b

        for temp, expect_r18 in ((5.0, False), (25.0, False), (45.0, True), (65.0, True)):
            b = beaker_at(temp)
            self.assertEqual(r18.conditions.is_satisfied(b), expect_r18)
            self.assertEqual(r16.conditions.is_satisfied(b), temp >= 60.0)

        # End-to-end: NH4Cl + NaOH produces NH3 only at >= 45 °C (one heat card).
        game = make_game(seed=211)
        give(game, "player", "nh4cl_aq", "cond_heat")
        give(game, "bot", "naoh_aq", "cond_heat")
        result = game.submit_round({
            "player": Action(substance_card_id="nh4cl_aq", substance_amount=100.0,
                             substance_unit="mL", condition_card_ids=["cond_heat"]),
            "bot": Action(substance_card_id="naoh_aq", substance_amount=100.0,
                          substance_unit="mL", condition_card_ids=["cond_heat"]),
        })
        self.assertIn("R18", [a["reaction_id"] for a in result.reaction_report.applied])
        self.assertTrue(result.reaction_report.gas_escapes)

    def test_12_beaker_to_dict_and_state_dict_share_temperature_data(self):
        game = make_game(seed=212)
        give(game, "player", "cond_heat")
        give(game, "bot")
        game.submit_round({"player": Action(condition_card_ids=["cond_heat"]), "bot": Action.empty()})
        b1 = game.beaker.to_dict()
        b2 = game.state_dict()["beaker"]
        self.assertEqual(b1["temperature_C"], b2["temperature_C"])
        self.assertEqual(b1["temperature_effects"], b2["temperature_effects"])
        self.assertEqual(b2["temperature_effects"][0]["card_id"], "cond_heat")
        self.assertEqual(b2["temperature_effects"][0]["delta"], 20.0)
        self.assertGreaterEqual(b2["temperature_effects"][0]["remaining_rounds"], 1)


class AutomaticDrawTests(unittest.TestCase):
    def test_13_initial_ten_distinct_cards_then_one_extra_auto_card(self):
        game = make_game(seed=213)
        game.players["player"].inventory = PlayerInventory()
        game._initial_deal("player")
        self.assertEqual(game.players["player"].inventory.card_count(), 10)
        before = sum(game.players["player"].inventory.snapshot().values())
        game._pick_card = lambda: CARDS["nacl_aq"]
        result = game._auto_draw("player")
        after = sum(game.players["player"].inventory.snapshot().values())
        self.assertAlmostEqual(after - before, CARDS["nacl_aq"].draw_amount)
        self.assertEqual(game.players["player"].last_draw["round"], 1)

    def test_14_each_round_and_empty_pass_auto_draw_both_sides(self):
        game = make_game(seed=214)
        for round_no in range(1, 6):
            self.assertEqual(game.round_no, round_no)
            for pid in ("player", "bot"):
                self.assertTrue(game.players[pid].drawn_this_round)
                self.assertEqual(game.players[pid].last_draw["round"], round_no)
                self.assertTrue(game.players[pid].last_draw["auto"])
            game.submit_round({"player": Action.empty(), "bot": Action.empty()})

    def test_15_repeated_state_reads_never_draw_or_consume_rng(self):
        game = make_game(seed=215)
        inv_before = {pid: game.players[pid].inventory.snapshot() for pid in ("player", "bot")}
        rng_before = game.rng.state()
        for _ in range(12):
            payload = game.state_dict()
            self.assertEqual(payload["round"], 1)
        self.assertEqual(inv_before,
                         {pid: game.players[pid].inventory.snapshot() for pid in ("player", "bot")})
        self.assertEqual(rng_before, game.rng.state())

    def test_16_failed_settlement_does_not_draw_or_lose_cards(self):
        game = make_game(seed=216)
        give(game, "player", "nacl_aq")
        give(game, "bot")
        before = state_snapshot(game)
        original = MassBalanceValidator.validate_transition

        def failing(*args, **kwargs):
            raise ConservationError("注入的结算失败")

        MassBalanceValidator.validate_transition = staticmethod(failing)
        try:
            with self.assertRaises(ConservationError):
                game.submit_round({
                    "player": Action(substance_card_id="nacl_aq", substance_amount=100.0,
                                     substance_unit="mL"),
                    "bot": Action.empty(),
                })
        finally:
            MassBalanceValidator.validate_transition = original
        self.assertEqual(before, state_snapshot(game))

    def test_17_terminal_round_and_hold_win_do_not_draw_next_round(self):
        game = make_game(seed=217)
        for _ in range(25):
            if game.winner is not None:
                break
            game.submit_round({"player": Action.empty(), "bot": Action.empty()})
        self.assertEqual(game.round_no, 21)
        self.assertEqual(game.display_round, 20)
        self.assertEqual(game.winner, game.defender_id)
        self.assertEqual(game.players["player"].last_draw["round"], 20)
        inv_before = {pid: game.players[pid].inventory.snapshot() for pid in ("player", "bot")}
        rng_before = game.rng.state()
        for _ in range(5):
            game.state_dict()
        self.assertEqual(inv_before,
                         {pid: game.players[pid].inventory.snapshot() for pid in ("player", "bot")})
        self.assertEqual(rng_before, game.rng.state())

        win_game = make_game(seed=218, task_id="T01")
        win_game.beaker.add("precipitates", "CaCO3", 0.015, "s")
        win_game.submit_round({"player": Action.empty(), "bot": Action.empty()})
        win_game.submit_round({"player": Action.empty(), "bot": Action.empty()})
        self.assertEqual(win_game.winner, "player")
        self.assertEqual(win_game.players["player"].last_draw["round"], 2)
        inv_after_win = {pid: win_game.players[pid].inventory.snapshot() for pid in ("player", "bot")}
        rng_after_win = win_game.rng.state()
        win_game.state_dict()
        self.assertEqual(inv_after_win,
                         {pid: win_game.players[pid].inventory.snapshot() for pid in ("player", "bot")})
        self.assertEqual(rng_after_win, win_game.rng.state())

    def test_18_simulations_with_tick_false_never_draw_or_consume_rng(self):
        game = make_game(seed=219)
        give(game, "player", "nacl_aq")
        give(game, "bot")
        rng_before = game.rng.state()
        inv_before = {pid: game.players[pid].inventory.snapshot() for pid in ("player", "bot")}
        action = Action(substance_card_id="nacl_aq", substance_amount=100.0, substance_unit="mL")
        game.validate_action("player", action)
        after_game, result = game.simulated_game({"player": action, "bot": Action.empty()})
        game.simulate({"player": action, "bot": Action.empty()})
        self.assertEqual(result.conservation, "通过")
        self.assertEqual(rng_before, game.rng.state())
        self.assertEqual(rng_before, after_game.rng.state())
        self.assertEqual(after_game.players["player"].last_draw, game.players["player"].last_draw)
        self.assertEqual(after_game.round_no, game.round_no)
        self.assertEqual(inv_before,
                         {pid: game.players[pid].inventory.snapshot() for pid in ("player", "bot")})

    def test_19_fixed_seed_reproducibility(self):
        a, b = make_game(seed=2026), make_game(seed=2026)
        self.assertEqual(a.state_dict(), b.state_dict())
        for _ in range(5):
            action_a = Bot("normal", seed=2026).choose_action(a, "bot")
            action_b = Bot("normal", seed=2026).choose_action(b, "bot")
            self.assertEqual(action_a, action_b)
            a.submit_round({"player": Action.empty(), "bot": action_a})
            b.submit_round({"player": Action.empty(), "bot": action_b})
            self.assertEqual(a.state_dict(), b.state_dict())

    def test_20_adopt_syncs_rng_state_from_work_copy(self):
        game = make_game(seed=220)
        before = game.clone_for_simulation()
        game.submit_round({"player": Action.empty(), "bot": Action.empty()})
        before._auto_draw_round_start()
        self.assertEqual(game.rng.state(), before.rng.state())
        self.assertNotEqual(game.players["player"].last_draw["round"],
                            before.players["player"].last_draw["round"])

    def test_21_active_draw_and_frontend_button_removed(self):
        game = make_game(seed=221)
        with self.assertRaises(GameActionError):
            game.draw("player")
        with self.assertRaises(GameActionError):
            game.draw("bot")
        self.assertFalse(hasattr(Bot("normal"), "choose_draw"))
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
        server = (STATIC_DIR.parent / "server.py").read_text(encoding="utf-8")
        self.assertNotIn("draw-btn", html)
        self.assertNotIn("difficulty-select", html)
        self.assertNotIn("auto-draw-hint", html)
        self.assertNotIn("player-stats", html)
        self.assertNotIn("player-avatar", html)
        self.assertNotIn("/api/draw", js)
        self.assertNotIn("auto-draw-hint", js)
        self.assertIn("已取消手动摸牌", server)
        self.assertIn("amount-slider", js)


class AmountInputAndUnitTests(unittest.TestCase):
    def test_22_card_data_drives_minimum_increment_and_units(self):
        solids = [c for c in CARDS.values() if c.substance and c.substance.phase == "s"]
        solutions = [c for c in CARDS.values() if c.substance and c.substance.phase == "aq"]
        gases = [c for c in CARDS.values() if c.substance and c.substance.phase == "g"]
        self.assertTrue(solids and solutions and gases)
        for card in solids:
            self.assertEqual(card.minimum_increment, 0.01)
            self.assertEqual(card.amount_unit, "g")
        for card in solutions:
            self.assertEqual(card.minimum_increment, 1)
            self.assertEqual(card.amount_unit, "mL")
        for card in gases:
            self.assertEqual(card.minimum_increment, 0.005)
            self.assertEqual(card.amount_unit, "mol")

        solid, solution, gas = CARDS["naoh_s"], CARDS["nacl_aq"], CARDS["co2_g"]
        self.assertAlmostEqual(to_canonical_amount(solid, 0.01, "g"), 0.01)
        self.assertAlmostEqual(to_canonical_amount(solid, 0.1, "mol"), 0.1 * solid.substance.molar_mass)
        self.assertAlmostEqual(to_canonical_amount(solution, 0.25, "L"), 250.0)
        self.assertAlmostEqual(to_canonical_amount(gas, 0.015, "mol"), 0.015)
        validate_increment(gas, 0.015)
        with self.assertRaises(Exception):
            validate_increment(gas, 0.0123)

    def test_23_server_rejects_invalid_amounts_without_mutating_state(self):
        game = make_game(seed=223)
        give(game, "player", "naoh_s", "nacl_aq", "co2_g")
        give(game, "bot")
        before = state_snapshot(game)
        bad_cases = [
            ("naoh_s", 0.0, "g"), ("naoh_s", -1.0, "g"),
            ("naoh_s", float("nan"), "g"), ("naoh_s", float("inf"), "g"),
            ("naoh_s", 0.305, "g"), ("naoh_s", 1000.0, "g"), ("naoh_s", 10.0, "mL"),
            ("nacl_aq", 0.5, "mL"), ("nacl_aq", 1001.0, "mL"), ("nacl_aq", 10.0, "g"),
            ("co2_g", 0.0123, "mol"), ("co2_g", 0.1, "mol"), ("co2_g", 1.0, "mL"),
        ]
        for card_id, amount, unit in bad_cases:
            with self.subTest(card_id=card_id, amount=amount, unit=unit):
                with self.assertRaises(GameActionError):
                    game.validate_action("player", Action(
                        substance_card_id=card_id, substance_amount=amount, substance_unit=unit
                    ))
        self.assertEqual(before, state_snapshot(game))

    def test_24_valid_solid_solution_gas_amounts_accepted(self):
        game = make_game(seed=224)
        give(game, "player", "naoh_s", "nacl_aq", "co2_g")
        give(game, "bot")
        for card_id, amount, unit in (("naoh_s", 0.01, "g"),
                                      ("nacl_aq", 1, "mL"),
                                      ("nacl_aq", 0.05, "L"),
                                      ("co2_g", 0.005, "mol")):
            game.validate_action("player", Action(
                substance_card_id=card_id, substance_amount=amount, substance_unit=unit
            ))


if __name__ == "__main__":
    unittest.main()
