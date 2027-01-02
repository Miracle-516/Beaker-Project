"""Regression tests for V0.1 fixes: reactions, draw pool, stock, precision, bot."""

from __future__ import annotations

import copy
import json
import random
import unittest
from pathlib import Path

from src.core.beaker import BeakerState
from src.core.bot import Bot
from src.core.cards import load_cards
from src.core.engine import ReactionEngine
from src.core.format import (
    format_amount, format_concentration, format_mass, format_volume_l, format_volume_ml,
)
from src.core.game import Action, Game, GameActionError
from src.core.inventory import InventoryError, PlayerInventory, validate_increment
from src.core.operations import apply_substance_card
from src.core.reaction import load_reactions
from src.core.species import parse_species
from src.core.tasks import load_tasks
from src.core.units import WATER_MOL_PER_L, amount_from_input
from src.core.validator import MassBalanceValidator, MaterialLedger

from test_beaker_project import CARDS, DATA, REACTIONS, TASKS, fresh_game

SAMPLE_BOT_CARDS = ("zn_s", "hcl_aq", "cacl2_aq", "na2co3_aq", "naoh_aq", "op_filter")


class ReactionFixesTests(unittest.TestCase):
    def _add(self, beaker, ledger, card_id, amount, volume_l=0.0):
        apply_substance_card(beaker, CARDS[card_id], amount, volume_l, ledger)

    def test_01_zn_displaces_cu2_and_classifies_products(self):
        beaker = BeakerState(liquid_volume=0.1, temperature=25.0)
        ledger = MaterialLedger()
        self._add(beaker, ledger, "zn_s", 0.02)
        self._add(beaker, ledger, "cuso4_aq", 0.01, 0.02)

        report = ReactionEngine(REACTIONS).resolve(beaker, ledger, 1)
        ids = [a["reaction_id"] for a in report.applied]
        self.assertIn("R22", ids)
        self.assertAlmostEqual(report.applied[ids.index("R22")]["extent"], 0.01)
        self.assertAlmostEqual(beaker.amount_in("dissolved_species", "Zn^2+"), 0.01)
        self.assertAlmostEqual(beaker.amount_in("dissolved_species", "Cu^2+"), 0.0)
        self.assertAlmostEqual(beaker.amount_in("precipitates", "Cu"), 0.01)
        self.assertAlmostEqual(beaker.amount_in("unreacted_solids", "Zn"), 0.01)
        self.assertAlmostEqual(beaker.element_inventory()["charge"], 0.0)
        MassBalanceValidator.validate_transition(BeakerState(liquid_volume=0.1, temperature=25.0), beaker, ledger)

    def test_02_cu2_carbonate_precipitation(self):
        beaker = BeakerState(liquid_volume=0.1, temperature=25.0)
        ledger = MaterialLedger()
        self._add(beaker, ledger, "cucl2_aq", 0.01, 0.02)
        self._add(beaker, ledger, "na2co3_aq", 0.02, 0.04)
        report = ReactionEngine(REACTIONS).resolve(beaker, ledger, 1)
        self.assertIn("R23", [a["reaction_id"] for a in report.applied])
        self.assertAlmostEqual(beaker.amount_in("precipitates", "CuCO3"), 0.01)
        self.assertAlmostEqual(beaker.amount_in("dissolved_species", "Cu^2+"), 0.0)
        self.assertAlmostEqual(beaker.amount_in("dissolved_species", "CO3^2-"), 0.01)
        self.assertAlmostEqual(beaker.element_inventory()["charge"], 0.0)
        MassBalanceValidator.validate_transition(BeakerState(liquid_volume=0.1, temperature=25.0), beaker, ledger)

    def test_03_cu2_competition_proportional_and_order_independent(self):
        """Cu2+ contested by R05/R23/R15/R22: unified allocation, no double consumption."""
        raw = json.loads((DATA / "reactions.json").read_text(encoding="utf-8"))
        orders = [raw["reactions"], list(reversed(raw["reactions"]))]
        orders.append(random.Random(19).sample(raw["reactions"], len(raw["reactions"])))
        snapshots = []
        for items in orders:
            reactions = [type(REACTIONS[0]).from_dict(item) for item in items]
            beaker = BeakerState(liquid_volume=0.1, temperature=25.0)
            ledger = MaterialLedger()
            self._add(beaker, ledger, "cucl2_aq", 0.01, 0.02)    # Cu2+ 0.01, Cl- 0.02
            self._add(beaker, ledger, "na2co3_aq", 0.01, 0.02)   # CO3^2- 0.01, Na+ 0.02
            self._add(beaker, ledger, "naoh_aq", 0.01, 0.01)     # OH- 0.01, Na+ 0.01
            self._add(beaker, ledger, "zn_s", 0.01)              # Zn(s) 0.01
            self._add(beaker, ledger, "fe_s", 0.01)              # Fe(s) 0.01
            report = ReactionEngine(reactions).resolve(beaker, ledger, 1)
            extents = {a["reaction_id"]: a["extent"] for a in report.applied}
            # Every Cu2+ consuming reaction must share the same 0.01 mol pool
            cu_reactions = {"R05", "R15", "R22", "R23"}
            cu_used = sum(extents.get(rid, 0.0) for rid in cu_reactions)
            self.assertLessEqual(cu_used, 0.0100001)
            self.assertAlmostEqual(cu_used, 0.01)
            self.assertAlmostEqual(beaker.amount_in("dissolved_species", "Cu^2+"), 0.0)
            self.assertAlmostEqual(beaker.element_inventory()["charge"], 0.0)
            MassBalanceValidator.validate_transition(BeakerState(liquid_volume=0.1, temperature=25.0), beaker, ledger)
            snapshots.append((beaker.to_dict(), extents))
        for other in snapshots[1:]:
            self.assertEqual(snapshots[0], other)

    def test_04_new_reactions_are_conservative_and_species_consistent(self):
        r22 = next(r for r in REACTIONS if r.id == "R22")
        r23 = next(r for r in REACTIONS if r.id == "R23")
        for reaction in (r22, r23):
            MassBalanceValidator.validate_equation(reaction.reactants, reaction.products, reaction.id)
        card_yields = {y.species for c in CARDS.values() if c.substance for y in c.substance.yields}
        for reaction in (r22, r23):
            for entry in reaction.reactants + reaction.products:
                self.assertEqual(entry.species, parse_species(entry.species).key)
        self.assertIn("Zn", card_yields)  # 反应产物物种可解析
        self.assertIn("Cu^2+", card_yields)
        self.assertIn("CO3^2-", card_yields)


class DrawPoolAndStockTests(unittest.TestCase):
    def test_05_draw_pool_excludes_only_direct_target_products(self):
        expected = {
            "T01": {"caco3_s"},
            "T02": {"nahco3_aq", "nahco3_s"},
            "T03": {"nacl_aq", "nacl_s"},
            "T04": {"cuoh2_s"},
            "T05": {"cacl2_aq", "caoh2_aq"},
        }
        kept_reactants = {
            "T01": {"cacl2_aq", "na2co3_aq"},
            "T02": {"na2co3_aq", "co2_g"},
            "T03": {"naoh_aq", "hcl_aq"},
            "T04": {"cuso4_aq", "naoh_aq"},
            "T05": {"caco3_s", "hcl_aq", "cao_s"},
        }
        for task_id, excluded in expected.items():
            g = fresh_game(seed=77, task_id=task_id)
            self.assertEqual(g._excluded_draw_card_ids, excluded)
            self.assertEqual(set(g.state_dict()["draw_pool_excluded"]), excluded)
            pool_ids = {c.id for c in g._draw_pool}
            self.assertTrue(pool_ids.isdisjoint(excluded))
            self.assertTrue(kept_reactants[task_id].issubset(pool_ids))
            # Master catalog is never deleted / permanently modified
            self.assertEqual(set(g.cards), set(CARDS))
            for _ in range(30):
                self.assertNotIn(g._pick_card().id, excluded)

    def test_06_solution_cards_unified_stock(self):
        for card in CARDS.values():
            sub = card.substance
            if not sub or sub.phase != "aq":
                continue
            self.assertEqual(sub.concentration, 1.0)
            self.assertEqual(card.default_amount, 100.0)
            self.assertEqual(card.draw_amount, 100.0)
            self.assertEqual(card.amount_unit, "mL")
            self.assertAlmostEqual(amount_from_input(100.0, "mL", sub.molar_mass, sub.concentration), 0.1)

    def test_07_solid_cards_unified_stock_and_increment(self):
        for card in CARDS.values():
            sub = card.substance
            if not sub or sub.phase != "s":
                continue
            expected_mass = round(parse_species(sub.formula).molar_mass, 2)
            self.assertEqual(card.minimum_increment, 0.01)
            self.assertAlmostEqual(card.draw_amount, expected_mass, places=2)
            self.assertAlmostEqual(card.default_amount, expected_mass, places=2)
            validate_increment(card, card.draw_amount)
            if sub.risk_level == "forbidden":
                continue
            g = fresh_game(seed=9)
            g.players["player"].inventory = PlayerInventory()
            g.players["player"].inventory.add_card(card, g.cards)
            g.validate_action("player", Action(
                substance_card_id=card.id,
                substance_amount=card.draw_amount,
                substance_unit=card.amount_unit,
            ))

    def test_08_other_card_types_unaffected(self):
        self.assertEqual(CARDS["co2_g"].draw_amount, 0.02)
        self.assertEqual(CARDS["co2_g"].minimum_increment, 0.005)
        self.assertEqual(CARDS["op_filter"].draw_amount, 1.0)
        self.assertEqual(CARDS["cond_heat"].draw_amount, 1.0)

    def test_09_automatic_draw_merge_and_active_draw_rejection(self):
        g = fresh_game(seed=44, task_id="T01")
        g.players["player"].inventory = PlayerInventory()
        g.players["player"].inventory.add_card(CARDS["naoh_s"], g.cards, amount=10.0)
        g._pick_card = lambda: CARDS["naoh_s"]
        res = g._auto_draw("player")
        self.assertFalse(res.is_new)
        self.assertAlmostEqual(g.players["player"].inventory.available("naoh_s"), 50.0)
        with self.assertRaises(GameActionError):
            g.draw("player")
        # The bot receives the same automatic round-start draw; active draw is rejected.
        self.assertTrue(g.players["bot"].drawn_this_round)
        with self.assertRaises(GameActionError):
            g.draw("bot")


class PrecisionTests(unittest.TestCase):
    def test_10_display_precision_bounds_and_internal_precision_separation(self):
        self.assertEqual(format_mass(58.4499), "58.45 g")
        self.assertEqual(format_volume_ml(100.01), "100.01 mL")
        self.assertEqual(format_volume_l(0.123456), "0.12 L")
        self.assertEqual(format_amount(0.0123456), "0.0123 mol")
        self.assertEqual(format_concentration(0.987654), "0.9877 mol/L")
        self.assertEqual(format_mass(40.0), "40 g")

        g = fresh_game(seed=55)
        g.players["player"].inventory = PlayerInventory()
        g.players["player"].inventory.add_card(CARDS["zn_s"], g.cards, amount=65.38)
        g.submit_round({"player": Action(
            substance_card_id="zn_s", substance_amount=0.01, substance_unit="g"
        ), "bot": Action.empty()})
        # 0.01 g is displayed as 0.00 g, but internal mol amount is NOT rounded away
        expected_mol = 0.01 / CARDS["zn_s"].substance.molar_mass
        self.assertAlmostEqual(g.beaker.amount_in("unreacted_solids", "Zn"), expected_mol, places=10)
        self.assertEqual(format_mass(0.01), "0.01 g")
        self.assertLessEqual(len(format_amount(expected_mol).split()[0].split(".")[1]), 4)


class BotDecisionTests(unittest.TestCase):
    def test_11_bot_acts_legally_with_decision_log_across_tasks_and_roles(self):
        for task_id in TASKS:
            for role in ("attacker", "defender"):
                g = Game(cards=CARDS, reactions=REACTIONS, tasks=TASKS, seed=2026,
                         task_id=task_id,
                         human_role="defender" if role == "attacker" else "attacker")
                bot = Bot("easy", seed=2026)
                action = bot.choose_action(g, "bot")
                g.validate_action("bot", action)
                decision = bot.last_decision
                self.assertEqual(decision["task_id"], task_id)
                self.assertEqual(decision["role"], "进攻方" if role == "attacker" else "防守方")
                self.assertIn("轮选择", decision["reason"])
                self.assertGreater(decision["legal_candidates"], 0)
                result = g.submit_round({"player": Action.empty(), "bot": action})
                self.assertEqual(result.conservation, "通过")
                self.assertEqual(result.operation_results, [])

    def test_12_bot_defender_destroys_existing_target_product(self):
        g = fresh_game(seed=7, task_id="T01")
        g.beaker.add("precipitates", "CaCO3", 0.015, "s")
        g.hold.state, g.hold.hold_progress = "achieved", 1
        g.players["bot"].inventory.add_card(CARDS["hcl_aq"], g.cards)
        bot = Bot("easy", seed=7)
        action = bot.choose_action(g, "bot")
        self.assertIn("破坏目标产物", bot.last_decision["reason"])
        self.assertAlmostEqual(g.beaker.amount_in("precipitates", "CaCO3"), 0.015)
        result = g.submit_round({"player": Action.empty(), "bot": action})
        self.assertLess(g.beaker.amount_in("precipitates", "CaCO3"), 0.015)
        self.assertEqual(g.hold.state, "pending")
        self.assertTrue(result.reaction_report.applied)

    def test_13_bot_attacker_builds_toward_task_target(self):
        g = Game(cards=CARDS, reactions=REACTIONS, tasks=TASKS, seed=13, task_id="T01", human_role="defender")
        g.players["bot"].inventory = PlayerInventory()
        g.players["bot"].inventory.add_card(CARDS["cacl2_aq"], g.cards)
        g.players["bot"].inventory.add_card(CARDS["na2co3_aq"], g.cards)
        bot = Bot("easy", seed=13)
        action = bot.choose_action(g, "bot")
        self.assertIn(action.substance_card_id, ("cacl2_aq", "na2co3_aq"))
        self.assertIn("优先完成任务", bot.last_decision["reason"])
        g.submit_round({"player": Action.empty(), "bot": action})
        # Second round introduces the complementary reactant and forms CaCO3
        bot2 = Bot("easy", seed=14)
        action2 = bot2.choose_action(g, "bot")
        g.submit_round({"player": Action.empty(), "bot": action2})
        self.assertGreaterEqual(g.beaker.amount_in("precipitates", "CaCO3"), 0.01)

    def test_14_bot_records_reason_when_no_legal_action(self):
        g = fresh_game(seed=21)
        bot = Bot("normal", seed=21)
        bot._enumerate_actions = lambda game, pid, limit=None: [
            Action(substance_card_id="cacl2_aq", substance_amount=999999, substance_unit="mL")
        ]
        action = bot.choose_action(g, "bot")
        self.assertEqual(action, Action.empty())
        self.assertIn("无合法行动", bot.last_decision["reason"])
        self.assertEqual(bot.last_decision["legal_candidates"], 0)


class KnownBugFixesTests(unittest.TestCase):
    def test_15_high_risk_penalty_applies_next_round_then_clears(self):
        g = fresh_game(seed=31, task_id="T01")
        g.players["player"].inventory = PlayerInventory()
        g.players["player"].inventory.add_card(CARDS["zn_s"], g.cards)
        g.players["player"].inventory.add_card(CARDS["hcl_aq"], g.cards)
        g.players["player"].inventory.add_card(CARDS["op_dilute"], g.cards)
        g.players["bot"].inventory.add_card(CARDS["hcl_aq"], g.cards)
        trigger = Action(substance_card_id="zn_s", substance_amount=0.65, substance_unit="g")
        acid = Action(substance_card_id="hcl_aq", substance_amount=100, substance_unit="mL")
        dilute = Action(operation_card_id="op_dilute", operation_params={"volume_ml": 50.0})
        g.submit_round({"player": trigger, "bot": acid})
        self.assertTrue(g.players["player"].no_operation_active)
        self.assertFalse(g.players["player"].no_operation_next_round)
        with self.assertRaises(GameActionError):
            g.validate_action("player", dilute)
        g.submit_round({"player": Action.empty(), "bot": Action.empty()})
        self.assertFalse(g.players["player"].no_operation_active)
        self.assertFalse(g.players["player"].no_operation_next_round)
        g.validate_action("player", dilute)

    def test_16_opponent_draw_is_anonymous(self):
        g = fresh_game(seed=41)
        g._pick_card = lambda: CARDS["naoh_s"]
        g._auto_draw("bot")
        sd = g.state_dict()
        self.assertEqual(sd["players"]["bot"]["last_draw"], {"message": "摸牌 1 张", "round": 1})
        self.assertNotIn("NaOH", json.dumps(sd["players"]["bot"], ensure_ascii=False))
        g._pick_card = lambda: CARDS["naoh_aq"]
        g._auto_draw("player")
        self.assertIn("氢氧化钠", g.state_dict()["players"]["player"]["last_draw"]["message"])
        self.assertEqual(g.state_dict()["players"]["player"]["last_draw"]["round"], 1)

    def test_17_state_beaker_sections_come_from_core(self):
        g = fresh_game(seed=51, task_id="T01")
        g.beaker.add("precipitates", "CaCO3", 0.012, "s")
        g.beaker.add("dissolved_species", "Na^+", 0.02, "aq")
        g.beaker.add("unreacted_solids", "Zn", 0.01, "s")
        b = g.state_dict()["beaker"]
        self.assertEqual({x["display"] for x in b["dissolved_species"]}, {"Na⁺"})
        self.assertEqual({x["display"] for x in b["precipitates"]}, {"CaCO3"})
        self.assertEqual({x["display"] for x in b["unreacted_solids"]}, {"Zn"})
        self.assertAlmostEqual(b["dissolved_species"][0]["concentration"], 0.2)
        self.assertAlmostEqual(b["precipitates"][0]["amount"], 0.012)


if __name__ == "__main__":
    unittest.main()
