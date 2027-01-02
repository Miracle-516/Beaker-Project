"""V0.1.3 content expansion: Fe / S substance cards, reactions, oxidizing
condition and four new tasks, all built on the existing engine.

Run: python -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from src.core.beaker import BeakerState
from src.core.cards import load_cards, load_cards_from_data
from src.core.engine import ReactionEngine
from src.core.game import Action, Game
from src.core.inventory import InventoryEntry
from src.core.reaction import load_reactions, load_reactions_from_data
from src.core.tasks import load_tasks, load_tasks_from_data
from src.core.units import MAX_LIQUID_VOLUME_L, WATER_MOL_PER_L
from src.core.validator import MassBalanceValidator, MaterialLedger

DATA = Path(__file__).resolve().parent.parent / "src" / "data"
CARDS = load_cards(DATA / "cards.json")
REACTIONS = load_reactions(DATA / "reactions.json")
TASKS = load_tasks(DATA / "tasks.json")

NEW_CARD_IDS = (
    "fecl2_aq", "fecl3_aq", "feoh3_s", "fe2o3_s",
    "na2so4_aq", "so2_g", "na2so3_aq", "cond_oxidizing",
)
NEW_REACTION_IDS = ("R24", "R25", "R26", "R27")
NEW_TASK_IDS = ("T06", "T07", "T08", "T09")


def give(game: Game, pid: str, card_id: str, amount: float | None = None) -> None:
    card = CARDS[card_id]
    game.players[pid].inventory.entries[card_id] = InventoryEntry.from_card(
        card, card.draw_amount if amount is None else amount
    )


def make_game(seed: int = 100, task_id: str = "T01") -> Game:
    return Game(cards=CARDS, reactions=REACTIONS, tasks=TASKS, seed=seed, task_id=task_id)


def sub(card_id: str, amount: float, unit: str | None = None, condition_card_ids=None) -> Action:
    return Action(
        substance_card_id=card_id,
        substance_amount=amount,
        substance_unit=unit or CARDS[card_id].amount_unit,
        condition_card_ids=list(condition_card_ids or []),
    )


class CatalogTests(unittest.TestCase):
    def test_01_all_new_cards_reactions_tasks_load(self):
        self.assertEqual(len(CARDS), 52)
        self.assertEqual(len(REACTIONS), 28)
        self.assertEqual(len(TASKS), 9)
        for cid in NEW_CARD_IDS:
            self.assertIn(cid, CARDS)
        for rid in NEW_REACTION_IDS:
            self.assertIn(rid, {r.id for r in REACTIONS})
        for tid in NEW_TASK_IDS:
            self.assertIn(tid, TASKS)

        self.assertEqual(CARDS["cond_oxidizing"].condition_name, "oxidizing")
        expected_yields = {
            "fecl2_aq": (("Fe^2+", 1, "aq"), ("Cl^-", 2, "aq")),
            "fecl3_aq": (("Fe^3+", 1, "aq"), ("Cl^-", 3, "aq")),
            "feoh3_s": (("Fe(OH)3", 1, "s"),),
            "fe2o3_s": (("Fe2O3", 1, "s"),),
            "na2so4_aq": (("Na^+", 2, "aq"), ("SO4^2-", 1, "aq")),
            "so2_g": (("SO2", 1, "g"),),
            "na2so3_aq": (("Na^+", 2, "aq"), ("SO3^2-", 1, "aq")),
        }
        for cid, expected in expected_yields.items():
            actual = tuple((y.species, y.coefficient, y.phase) for y in CARDS[cid].substance.yields)
            self.assertEqual(actual, expected, cid)
            self.assertEqual(CARDS[cid].substance.max_aq_concentration, 5.0, cid)

        # File and in-memory loaders agree on the expanded official data.
        self.assertEqual(len(load_cards_from_data(json.loads((DATA / "cards.json").read_text(encoding="utf-8")))), 52)
        self.assertEqual(len(load_reactions_from_data(json.loads((DATA / "reactions.json").read_text(encoding="utf-8")))), 28)
        self.assertEqual(len(load_tasks_from_data(json.loads((DATA / "tasks.json").read_text(encoding="utf-8")))), 9)


class NewReactionTests(unittest.TestCase):
    def test_02_fecl2_feeds_existing_feoh2_precipitation(self):
        game = make_game()
        give(game, "player", "fecl2_aq")
        give(game, "bot", "naoh_aq")
        result = game.submit_round({
            "player": sub("fecl2_aq", 10.0),
            "bot": sub("naoh_aq", 20.0),
        })
        self.assertIn("R19", [a["reaction_id"] for a in result.reaction_report.applied])
        self.assertAlmostEqual(game.beaker.amount_in("precipitates", "Fe(OH)2"), 0.010, places=8)
        self.assertAlmostEqual(game.beaker.amount_in("dissolved_species", "Fe^2+"), 0.0, places=8)
        self.assertEqual(result.conservation, "通过")

    def test_03_fecl3_produces_feoh3_via_r24(self):
        game = make_game()
        give(game, "player", "fecl3_aq")
        give(game, "bot", "naoh_aq")
        result = game.submit_round({
            "player": sub("fecl3_aq", 10.0),
            "bot": sub("naoh_aq", 30.0),
        })
        self.assertIn("R24", [a["reaction_id"] for a in result.reaction_report.applied])
        self.assertAlmostEqual(game.beaker.amount_in("precipitates", "Fe(OH)3"), 0.010, places=8)
        self.assertAlmostEqual(game.beaker.amount_in("dissolved_species", "Fe^3+"), 0.0, places=8)
        self.assertAlmostEqual(game.beaker.amount_in("dissolved_species", "OH^-"), 0.0, places=8)
        self.assertEqual(result.conservation, "通过")

    def test_04_feoh3_acid_dissolution_r25_conservation(self):
        game = make_game()
        give(game, "player", "feoh3_s")
        give(game, "bot", "hcl_aq", 100.0)
        result = game.submit_round({
            "player": sub("feoh3_s", 1.07),
            "bot": sub("hcl_aq", 31.0),
        })
        self.assertIn("R25", [a["reaction_id"] for a in result.reaction_report.applied])
        extent = next(a["extent"] for a in result.reaction_report.applied if a["reaction_id"] == "R25")
        solid_moles = 1.07 / CARDS["feoh3_s"].substance.molar_mass
        self.assertAlmostEqual(extent, solid_moles, places=8)
        self.assertAlmostEqual(game.beaker.amount_in("dissolved_species", "Fe^3+"), extent, places=8)
        self.assertAlmostEqual(game.beaker.amount_in("dissolved_species", "H^+"), 0.031 - 3.0 * extent, places=8)
        self.assertAlmostEqual(game.beaker.amount_in("precipitates", "Fe(OH)3")
                               + game.beaker.amount_in("unreacted_solids", "Fe(OH)3"), 0.0, places=8)
        self.assertAlmostEqual(game.beaker.liquid_volume, 0.100 + 0.031 + 3.0 * extent / WATER_MOL_PER_L, places=8)
        self.assertLessEqual(game.beaker.liquid_volume, MAX_LIQUID_VOLUME_L)
        self.assertEqual(result.conservation, "通过")

    def test_05_fe2o3_acid_dissolution_r26_conservation(self):
        game = make_game()
        give(game, "player", "fe2o3_s")
        give(game, "bot", "hcl_aq")
        result = game.submit_round({
            "player": sub("fe2o3_s", 1.60),
            "bot": sub("hcl_aq", 60.0),
        })
        self.assertIn("R26", [a["reaction_id"] for a in result.reaction_report.applied])
        extent = next(a["extent"] for a in result.reaction_report.applied if a["reaction_id"] == "R26")
        self.assertAlmostEqual(extent, 0.060 / 6.0, places=8)
        self.assertAlmostEqual(game.beaker.amount_in("dissolved_species", "Fe^3+"), 2.0 * extent, places=8)
        self.assertAlmostEqual(game.beaker.amount_in("dissolved_species", "H^+"), 0.0, places=8)
        self.assertAlmostEqual(game.beaker.amount_in("unreacted_solids", "Fe2O3"),
                               1.60 / CARDS["fe2o3_s"].substance.molar_mass - extent, places=8)
        self.assertEqual(result.conservation, "通过")

    def test_06_na2so4_feeds_existing_sulfate_precipitation(self):
        for partner_id, amount_ml, precipitate in (
            ("bacl2_aq", 20.0, "BaSO4"),
            ("cacl2_aq", 20.0, "CaSO4"),
        ):
            with self.subTest(partner=partner_id):
                game = make_game()
                give(game, "player", "na2so4_aq")
                give(game, "bot", partner_id)
                result = game.submit_round({
                    "player": sub("na2so4_aq", 10.0),
                    "bot": sub(partner_id, amount_ml),
                })
                expected_rid = "R08" if partner_id == "bacl2_aq" else "R21"
                self.assertIn(expected_rid, [a["reaction_id"] for a in result.reaction_report.applied])
                self.assertAlmostEqual(game.beaker.amount_in("precipitates", precipitate), 0.010, places=8)
                self.assertAlmostEqual(game.beaker.amount_in("dissolved_species", "SO4^2-"), 0.0, places=8)
                self.assertEqual(result.conservation, "通过")

    def test_07_na2so3_provides_sulfite(self):
        game = make_game()
        give(game, "player", "na2so3_aq")
        result = game.submit_round({"player": sub("na2so3_aq", 10.0), "bot": Action.empty()})
        self.assertEqual(result.reaction_report.applied, [])
        self.assertAlmostEqual(game.beaker.amount_in("dissolved_species", "SO3^2-"), 0.010, places=8)
        self.assertAlmostEqual(game.beaker.amount_in("dissolved_species", "Na^+"), 0.020, places=8)
        self.assertEqual(result.conservation, "通过")

    def test_08_r27_requires_both_o2_and_oxidizing_environment(self):
        # Both present -> full oxidation, excess O2 escapes.
        both = make_game()
        give(both, "player", "na2so3_aq")
        give(both, "bot", "o2_g")
        give(both, "bot", "cond_oxidizing")
        res_both = both.submit_round({
            "player": sub("na2so3_aq", 10.0),
            "bot": sub("o2_g", 0.02, "mol", ["cond_oxidizing"]),
        })
        self.assertIn("R27", [a["reaction_id"] for a in res_both.reaction_report.applied])
        self.assertAlmostEqual(both.beaker.amount_in("dissolved_species", "SO4^2-"), 0.010, places=8)
        self.assertAlmostEqual(both.beaker.amount_in("dissolved_species", "SO3^2-"), 0.0, places=8)
        escaped_o2 = [e for e in res_both.reaction_report.gas_escapes if e["species"] == "O2"]
        self.assertEqual(len(escaped_o2), 1)
        self.assertAlmostEqual(escaped_o2[0]["amount"], 0.015, places=8)
        self.assertEqual(res_both.conservation, "通过")

        # Missing O2 -> oxidizing condition alone cannot substitute for O2.
        no_o2 = make_game()
        give(no_o2, "player", "na2so3_aq")
        give(no_o2, "player", "cond_oxidizing")
        res_no_o2 = no_o2.submit_round({
            "player": sub("na2so3_aq", 10.0, condition_card_ids=["cond_oxidizing"]),
            "bot": Action.empty(),
        })
        self.assertEqual(res_no_o2.reaction_report.applied, [])
        self.assertAlmostEqual(no_o2.beaker.amount_in("dissolved_species", "SO3^2-"), 0.010, places=8)
        self.assertAlmostEqual(no_o2.beaker.amount_in("dissolved_species", "SO4^2-"), 0.0, places=8)

        # Missing oxidizing condition -> O2 alone does not trigger R27.
        no_cond = make_game()
        give(no_cond, "player", "na2so3_aq")
        give(no_cond, "bot", "o2_g")
        res_no_cond = no_cond.submit_round({
            "player": sub("na2so3_aq", 10.0),
            "bot": sub("o2_g", 0.02),
        })
        self.assertEqual(res_no_cond.reaction_report.applied, [])
        self.assertAlmostEqual(no_cond.beaker.amount_in("dissolved_species", "SO3^2-"), 0.010, places=8)
        self.assertAlmostEqual(no_cond.beaker.amount_in("dissolved_species", "SO4^2-"), 0.0, places=8)

        # Only R27 declares the oxidizing condition: it is not a universal trigger.
        oxidizing_reactions = [r.id for r in REACTIONS if "oxidizing" in r.conditions.required]
        self.assertEqual(oxidizing_reactions, ["R27"])

    def test_09_r27_conservation_and_stoichiometry(self):
        engine = ReactionEngine(REACTIONS)
        before = BeakerState(liquid_volume=0.0, temperature=25.0)
        beaker = BeakerState(liquid_volume=0.0, temperature=25.0)
        ledger = MaterialLedger()
        beaker.liquid_volume = 0.1
        ledger.add_input("H2O", 0.1 * WATER_MOL_PER_L, "l")
        for key, amount, phase in (("Na^+", 0.020, "aq"), ("SO3^2-", 0.010, "aq"), ("O2", 0.020, "g")):
            bucket = {"aq": "dissolved_species", "g": "gases"}[phase]
            beaker.add(bucket, key, amount, phase)
            ledger.add_input(key, amount, phase)
        beaker.set_condition("oxidizing", 2)

        report = engine.resolve(beaker, ledger, 1)
        self.assertEqual([(a["reaction_id"], a["extent"]) for a in report.applied], [("R27", 0.005)])
        self.assertAlmostEqual(beaker.amount_in("dissolved_species", "SO3^2-"), 0.0, places=8)
        self.assertAlmostEqual(beaker.amount_in("dissolved_species", "SO4^2-"), 0.010, places=8)
        self.assertAlmostEqual(beaker.amount_in("gases", "O2"), 0.0, places=8)
        self.assertEqual(len(report.gas_escapes), 1)
        self.assertAlmostEqual(report.gas_escapes[0]["amount"], 0.015, places=8)
        # engine.resolve() already recorded the gas escape in the shared ledger.
        MassBalanceValidator.validate_transition(before, beaker, ledger)

    def test_10_so2_card_inert_without_unimplemented_reactions(self):
        self.assertFalse(any(
            "SO2" in [e.species for e in r.reactants] or "SO2" in [e.species for e in r.products]
            for r in REACTIONS
        ))
        game = make_game()
        give(game, "player", "so2_g")
        give(game, "bot", "naoh_aq")
        result = game.submit_round({
            "player": sub("so2_g", 0.02),
            "bot": sub("naoh_aq", 50.0),
        })
        self.assertEqual(result.reaction_report.applied, [])
        escaped = [e for e in result.reaction_report.gas_escapes if e["species"] == "SO2"]
        self.assertEqual(len(escaped), 1)
        self.assertAlmostEqual(escaped[0]["amount"], 0.02, places=8)
        self.assertFalse(beaker_has_anions(game.beaker, ("SO3^2-", "HSO3^-", "SO4^2-")))
        self.assertAlmostEqual(game.beaker.amount_in("dissolved_species", "OH^-"), 0.050, places=8)
        self.assertEqual(result.conservation, "通过")


def beaker_has_anions(beaker: BeakerState, species) -> bool:
    return any(key in beaker.dissolved_species for key in species)


class NewTaskTests(unittest.TestCase):
    def test_11_all_new_tasks_load_and_instantiate(self):
        for tid in NEW_TASK_IDS:
            with self.subTest(task=tid):
                self.assertIn(tid, TASKS)
                self.assertGreater(len(TASKS[tid].targets), 0)
                self.assertEqual(TASKS[tid].hold_rounds, 1)
                game = make_game(task_id=tid)
                self.assertEqual(game.task.task_id, tid)

    def test_12_new_tasks_completion_via_game_settlement(self):
        # T06: FeCl3 + NaOH -> Fe(OH)3(s)
        t06 = make_game(task_id="T06")
        give(t06, "player", "fecl3_aq")
        give(t06, "bot", "naoh_aq")
        res06 = t06.submit_round({"player": sub("fecl3_aq", 10.0), "bot": sub("naoh_aq", 30.0)})
        self.assertTrue(res06.task_status["met_now"], res06.task_status["reasons"])
        self.assertEqual(res06.task_status["state"], "achieved")

        # T07: Na2SO3 + O2 + oxidizing condition -> SO4^2-
        t07 = make_game(task_id="T07")
        give(t07, "player", "na2so3_aq")
        give(t07, "bot", "o2_g")
        give(t07, "bot", "cond_oxidizing")
        res07 = t07.submit_round({
            "player": sub("na2so3_aq", 10.0),
            "bot": sub("o2_g", 0.02, "mol", ["cond_oxidizing"]),
        })
        self.assertTrue(res07.task_status["met_now"], res07.task_status["reasons"])
        self.assertEqual(res07.task_status["state"], "achieved")

        # T08: FeCl2 + NaOH -> Fe(OH)2(s), Fe^2+ cleared
        t08 = make_game(task_id="T08")
        give(t08, "player", "fecl2_aq")
        give(t08, "bot", "naoh_aq")
        res08 = t08.submit_round({"player": sub("fecl2_aq", 10.0), "bot": sub("naoh_aq", 20.0)})
        self.assertTrue(res08.task_status["met_now"], res08.task_status["reasons"])
        self.assertEqual(res08.task_status["state"], "achieved")

        # T09: Na2SO4 + BaCl2 -> BaSO4(s), avoiding CaSO4 route
        t09 = make_game(task_id="T09")
        give(t09, "player", "na2so4_aq")
        give(t09, "bot", "bacl2_aq")
        res09 = t09.submit_round({"player": sub("na2so4_aq", 10.0), "bot": sub("bacl2_aq", 20.0)})
        self.assertTrue(res09.task_status["met_now"], res09.task_status["reasons"])
        self.assertEqual(res09.task_status["state"], "achieved")

    def test_13_competing_sulfate_precipitation_is_evaluated_by_task(self):
        engine = ReactionEngine(REACTIONS)
        beaker = BeakerState(liquid_volume=0.1, temperature=25.0)
        ledger = MaterialLedger()
        ledger.add_input("H2O", beaker.liquid_volume * WATER_MOL_PER_L, "l")
        for key, amount in (("SO4^2-", 0.010), ("Ba^2+", 0.010), ("Ca^2+", 0.010),
                            ("Na^+", 0.020), ("Cl^-", 0.040)):
            beaker.add("dissolved_species", key, amount, "aq")
            ledger.add_input(key, amount, "aq")
        report = engine.resolve(beaker, ledger, 1)
        self.assertEqual({a["reaction_id"] for a in report.applied}, {"R08", "R21"})
        self.assertAlmostEqual(beaker.amount_in("precipitates", "BaSO4"), 0.005, places=8)
        self.assertAlmostEqual(beaker.amount_in("precipitates", "CaSO4"), 0.005, places=8)
        met, reasons, _ = TASKS["T09"].evaluate(beaker)
        self.assertFalse(met)
        self.assertTrue(reasons)


if __name__ == "__main__":
    unittest.main()
