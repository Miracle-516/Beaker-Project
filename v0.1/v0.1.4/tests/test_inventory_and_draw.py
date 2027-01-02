"""Inventory, automatic round-start draw and initial-beaker interaction tests."""

from __future__ import annotations

import math
import unittest

from src.core.bot import Bot
from src.core.game import Action, Game, GameActionError
from src.core.inventory import InventoryError, PlayerInventory, to_canonical_amount, validate_increment
from src.core.validator import ConservationError, MassBalanceValidator

from test_beaker_project import CARDS, REACTIONS, TASKS, fresh_game


class InventoryAndDrawTests(unittest.TestCase):
    def test_01_automatic_draw_at_round_start(self):
        g = fresh_game(seed=101)
        # 10 distinct initial cards + 1 automatic round-1 card (may merge into
        # an existing stack, so distinct card_count stays >= 10).
        self.assertEqual(g.round_no, 1)
        self.assertGreaterEqual(g.players["player"].inventory.card_count(), 10)
        self.assertGreaterEqual(g.players["bot"].inventory.card_count(), 10)
        self.assertTrue(g.players["player"].drawn_this_round)
        self.assertTrue(g.players["bot"].drawn_this_round)
        self.assertEqual(g.players["player"].last_draw["round"], 1)
        self.assertTrue(g.players["player"].last_draw["message"])
        self.assertEqual(g.players["bot"].last_draw["round"], 1)

    def test_02_active_draw_is_rejected(self):
        g = fresh_game(seed=102)
        before = g.players["player"].inventory.snapshot()
        with self.assertRaises(GameActionError):
            g.draw("player")
        self.assertEqual(before, g.players["player"].inventory.snapshot())

    def test_03_each_new_round_deals_one_automatic_card(self):
        g = fresh_game(seed=103)
        before = g.players["player"].inventory.card_count()
        g.submit_round({"player": Action.empty(), "bot": Action.empty()})
        self.assertEqual(g.round_no, 2)
        self.assertTrue(g.players["player"].drawn_this_round)
        self.assertEqual(g.players["player"].last_draw["round"], 2)
        self.assertEqual(g.players["bot"].last_draw["round"], 2)
        self.assertGreaterEqual(g.players["player"].inventory.card_count(), before)

    def test_04_automatic_draw_of_existing_substance_merges_stock(self):
        g = fresh_game(seed=104)
        inv = g.players["player"].inventory
        inv.entries.clear()
        inv.add_card(CARDS["naoh_s"], g.cards, amount=10.0)
        self.assertAlmostEqual(inv.available("naoh_s"), 10.0)
        g._pick_card = lambda: CARDS["naoh_s"]  # deterministic forced automatic draw
        result = g._auto_draw("player")
        self.assertFalse(result.is_new)
        self.assertAlmostEqual(inv.available("naoh_s"), 50.0)
        self.assertIn("+40 g", result.message)
        self.assertIn("当前库存 50 g", result.message)

    def test_05_automatic_draw_of_new_substance_creates_inventory(self):
        g = fresh_game(seed=105)
        inv = g.players["player"].inventory
        inv.entries.clear()
        g._pick_card = lambda: CARDS["cacl2_aq"]
        result = g._auto_draw("player")
        self.assertTrue(result.is_new)
        self.assertIn("获得新物质卡", result.message)
        self.assertAlmostEqual(inv.available("cacl2_aq"), 100.0)

    def test_06_remaining_stock_visible_in_state(self):
        g = fresh_game(seed=106)
        g.players["player"].inventory.entries.clear()
        g.players["player"].inventory.add_card(CARDS["naoh_s"], g.cards, amount=50.0)
        view = g.state_dict()["players"]["player"]["inventory"]
        entry = next(c for c in view if c["card_id"] == "naoh_s")
        self.assertEqual(entry["available_amount"], 50.0)
        self.assertEqual(entry["amount_unit"], "g")
        self.assertEqual(entry["minimum_increment"], 0.01)

    def test_07_amount_input_valid_modify_and_clear(self):
        g = fresh_game(seed=107)
        g.players["player"].inventory.entries.clear()
        g.players["player"].inventory.add_card(CARDS["naoh_s"], g.cards, amount=50.0)
        for value in (0.5, 10.0, 25.5):
            g.validate_action("player", Action(
                substance_card_id="naoh_s", substance_amount=value, substance_unit="g"
            ))
        with self.assertRaises(GameActionError):
            g.validate_action("player", Action(
                substance_card_id="naoh_s", substance_amount=None, substance_unit="g"
            ))

    def test_08_reject_negative_zero_nan_inf_and_bad_increment(self):
        g = fresh_game(seed=108)
        g.players["player"].inventory.entries.clear()
        g.players["player"].inventory.add_card(CARDS["naoh_s"], g.cards, amount=50.0)
        for bad in (-1.0, 0.0, float("nan"), float("inf"), -float("inf"), 0.305):
            with self.assertRaises(GameActionError):
                g.validate_action("player", Action(
                    substance_card_id="naoh_s", substance_amount=bad, substance_unit="g"
                ))
        # Wrong unit also rejected
        with self.assertRaises(GameActionError):
            g.validate_action("player", Action(
                substance_card_id="naoh_s", substance_amount=10, substance_unit="mL"
            ))

    def test_09_cannot_invest_more_than_stock(self):
        g = fresh_game(seed=109)
        g.players["player"].inventory.entries.clear()
        g.players["player"].inventory.add_card(CARDS["naoh_s"], g.cards, amount=10.0)
        with self.assertRaises(GameActionError):
            g.validate_action("player", Action(
                substance_card_id="naoh_s", substance_amount=10.5, substance_unit="g"
            ))

    def test_10_expected_remaining_calculation(self):
        g = fresh_game(seed=110)
        g.players["player"].inventory.entries.clear()
        g.players["player"].inventory.add_card(CARDS["naoh_s"], g.cards, amount=50.0)
        card = CARDS["naoh_s"]
        self.assertAlmostEqual(to_canonical_amount(card, 10.0, "g"), 10.0)
        self.assertAlmostEqual(to_canonical_amount(card, 0.25, "mol"), 0.25 * card.substance.molar_mass)
        remaining = 50.0 - to_canonical_amount(card, 10.0, "g")
        self.assertAlmostEqual(remaining, 40.0, places=4)
        validate_increment(card, 10.0)
        with self.assertRaises(InventoryError):
            validate_increment(card, 0.705)
        # 0.01 g increment also constrains mol-based input precision
        with self.assertRaises(InventoryError):
            validate_increment(card, 0.25 * card.substance.molar_mass)

    def test_11_inventory_deducted_only_after_successful_settlement(self):
        g = fresh_game(seed=111)
        g.players["player"].inventory.entries.clear()
        g.players["player"].inventory.add_card(CARDS["naoh_s"], g.cards, amount=50.0)
        action = Action(substance_card_id="naoh_s", substance_amount=20.0, substance_unit="g")
        g.validate_action("player", action)
        self.assertAlmostEqual(g.players["player"].inventory.available("naoh_s"), 50.0)
        g.submit_round({"player": action, "bot": Action.empty()})
        self.assertAlmostEqual(g.players["player"].inventory.available("naoh_s"), 30.0)

    def test_12_failed_settlement_rolls_back_inventory(self):
        g = fresh_game(seed=112)
        g.players["player"].inventory.entries.clear()
        g.players["player"].inventory.add_card(CARDS["naoh_s"], g.cards, amount=50.0)
        action = Action(substance_card_id="naoh_s", substance_amount=20.0, substance_unit="g")
        original = MassBalanceValidator.validate_transition
        def failing(*args, **kwargs):
            raise ConservationError("模拟结算失败")
        MassBalanceValidator.validate_transition = staticmethod(failing)
        try:
            with self.assertRaises(ConservationError):
                g.submit_round({"player": action, "bot": Action.empty()})
        finally:
            MassBalanceValidator.validate_transition = original
        self.assertAlmostEqual(g.players["player"].inventory.available("naoh_s"), 50.0)
        self.assertEqual(g.round_no, 1)

        # Invalid action also leaves stock untouched
        with self.assertRaises(GameActionError):
            g.submit_round({"player": Action(
                substance_card_id="naoh_s", substance_amount=60.0, substance_unit="g"
            ), "bot": Action.empty()})
        self.assertAlmostEqual(g.players["player"].inventory.available("naoh_s"), 50.0)

    def test_13_solid_and_solution_never_merge(self):
        inv = PlayerInventory()
        inv.add_card(CARDS["naoh_s"], CARDS, amount=10.0)
        inv.add_card(CARDS["naoh_aq"], CARDS, amount=20.0)
        self.assertNotEqual(CARDS["naoh_s"].id, CARDS["naoh_aq"].id)
        self.assertEqual(inv.card_count(), 2)
        self.assertAlmostEqual(inv.available("naoh_s"), 10.0)
        self.assertAlmostEqual(inv.available("naoh_aq"), 20.0)

    def test_14_initial_beaker_has_100ml_pure_water(self):
        g = fresh_game(seed=113)
        self.assertAlmostEqual(g.beaker.liquid_volume, 0.1)
        self.assertAlmostEqual(g.beaker.temperature, 25.0)
        self.assertEqual(g.beaker.ph.display, "7.00")
        self.assertEqual(g.beaker.dissolved_species, {})
        self.assertEqual(g.beaker.precipitates, {})
        self.assertEqual(g.beaker.unreacted_solids, {})
        self.assertEqual(g.beaker.gases, {})

    def test_15_opponent_hidden_hand_count_only(self):
        g = fresh_game(seed=114)
        sd = g.state_dict()
        self.assertIn("inventory", sd["players"]["player"])
        self.assertNotIn("inventory", sd["players"]["bot"])
        self.assertEqual(sd["players"]["bot"]["card_count"], g.players["bot"].inventory.card_count())
        self.assertGreater(sd["players"]["bot"]["card_count"], 0)
        self.assertNotIn("bot", sd.get("hands", {}))
        self.assertNotIn("inventory", sd["players"]["bot"])

    def test_16_bot_follows_automatic_draw_and_inventory_limits(self):
        g = fresh_game(seed=115)
        bot = Bot("normal", seed=115)
        self.assertTrue(g.players["bot"].drawn_this_round)
        with self.assertRaises(GameActionError):
            g.draw("bot")
        for _ in range(3):
            action = bot.choose_action(g, "bot")
            g.validate_action("bot", action)
            if action.substance_card_id:
                before = g.players["bot"].inventory.available(action.substance_card_id)
                canonical = to_canonical_amount(
                    g.cards[action.substance_card_id], action.substance_amount, action.substance_unit
                )
                self.assertLessEqual(canonical, before + 1e-6)
            g.submit_round({"player": Action.empty(), "bot": action})
            self.assertEqual(g.players["bot"].last_draw["round"], g.round_no)
            self.assertTrue(g.players["bot"].drawn_this_round)

    def test_17_new_game_reinitializes_everything(self):
        g1 = fresh_game(seed=116)
        action = Action.empty()
        for c in g1.state_dict()["players"]["player"]["inventory"]:
            if c["card_type"] == "substance":
                action = Action(
                    substance_card_id=c["card_id"],
                    substance_amount=c["minimum_increment"],
                    substance_unit=c["amount_unit"],
                )
                break
        g1.submit_round({"player": action, "bot": Action.empty()})
        g2 = fresh_game(seed=116)
        self.assertEqual(g2.round_no, 1)
        self.assertTrue(g2.players["player"].drawn_this_round)
        self.assertTrue(g2.players["bot"].drawn_this_round)
        self.assertAlmostEqual(g2.beaker.liquid_volume, 0.1)
        self.assertEqual(g2.beaker.dissolved_species, {})
        self.assertEqual(g2.state_dict(), fresh_game(seed=116).state_dict())


if __name__ == "__main__":
    unittest.main()
