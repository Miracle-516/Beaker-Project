"""V0.1.4 stage two overflow regression tests.

All four tests exercise the official Game.submit_round() flow with official
cards and data; they only verify existing overflow behaviour and do not modify
production logic.

Run: python -B -m unittest discover -s tests -v
"""

from __future__ import annotations

import unittest
from pathlib import Path

from src.core.cards import load_cards
from src.core.game import Action, Game
from src.core.inventory import InventoryEntry
from src.core.reaction import load_reactions
from src.core.tasks import load_tasks
from src.core.units import MAX_LIQUID_VOLUME_L, WATER_MOL_PER_L
from src.core.validator import MassBalanceValidator

DATA = Path(__file__).resolve().parent.parent / "src" / "data"
CARDS = load_cards(DATA / "cards.json")
REACTIONS = load_reactions(DATA / "reactions.json")
TASKS = load_tasks(DATA / "tasks.json")


def make_game(seed: int) -> Game:
    return Game(cards=CARDS, reactions=REACTIONS, tasks=TASKS, seed=seed, task_id="T01")


def give(game: Game, player_id: str, card_id: str, amount: float | None = None) -> None:
    card = CARDS[card_id]
    game.players[player_id].inventory.entries[card_id] = InventoryEntry.from_card(
        card, card.draw_amount if amount is None else amount
    )


def sub(card_id: str, amount: float, unit: str | None = None) -> Action:
    return Action(
        substance_card_id=card_id,
        substance_amount=amount,
        substance_unit=unit or CARDS[card_id].amount_unit,
    )


def losses_by_species(overflow: dict) -> dict[str, float]:
    return {loss["species"]: loss["amount"] for loss in overflow["losses"]}


class OverflowRegressionTests(unittest.TestCase):
    def test_historical_reaction_water_overflow_exact_scenario(self):
        """Three official rounds produce 0.28 mol water at ~1.0 L, reproducing
        the historical intermediate volume ~1.0050443179361532 L."""
        game = make_game(seed=7)
        give(game, "player", "hcl_aq", 1000.0)
        give(game, "player", "op_dilute", 10.0)
        give(game, "player", "h2so4_aq", 1000.0)
        give(game, "bot", "naoh_s", 100.0)

        # Round 1: 80 mL HCl -> 0.18 L liquid, 0.08 mol H+/Cl-.
        game.submit_round({
            "player": sub("hcl_aq", 80.0, "mL"),
            "bot": Action.empty(),
        })
        self.assertAlmostEqual(game.beaker.liquid_volume, 0.18, places=12)

        # Round 2: dilute with 720 mL pure water -> ~0.9 L, same ions.
        game.submit_round({
            "player": Action(operation_card_id="op_dilute",
                             operation_params={"volume_ml": 720.0}),
            "bot": Action.empty(),
        })
        self.assertAlmostEqual(game.beaker.liquid_volume, 0.9, places=9)

        # Round 3: 100 mL H2SO4 + 11.2 g solid NaOH -> volume was ~1.0 L;
        # R10 neutralises 0.28 mol H+ with OH-, producing 0.28 mol water.
        player_action = sub("h2so4_aq", 100.0, "mL")
        bot_action = sub("naoh_s", 11.2, "g")
        game.validate_action("player", player_action)
        game.validate_action("bot", bot_action)
        result = game.submit_round({"player": player_action, "bot": bot_action})

        report = result.reaction_report
        applied = {entry["reaction_id"]: entry for entry in report.applied}
        self.assertIn("R10", applied)
        extent = applied["R10"]["extent"]
        self.assertAlmostEqual(extent, 0.28, places=9)

        self.assertTrue(report.overflow)
        overflow = report.overflow[0]
        self.assertAlmostEqual(overflow["volume_L"], 0.0050443179361532, places=10)
        self.assertEqual(overflow["round"], result.round_no)
        self.assertEqual(len(game.beaker.overflow_log), 1)
        self.assertEqual(game.beaker.overflow_log[0], overflow)

        # Pre-overflow dissolved amounts from the official card stoichiometry.
        naoh_moles = 11.2 / CARDS["naoh_s"].substance.molar_mass
        before = {
            "Cl^-": 0.08,
            "SO4^2-": 0.10,
            "Na^+": naoh_moles,
            "OH^-": naoh_moles - extent,
        }
        fraction = overflow["volume_L"] / (1.0 + overflow["volume_L"])
        losses = losses_by_species(overflow)
        for species, amount_before in before.items():
            self.assertAlmostEqual(losses[species], amount_before * fraction, places=12)
            remaining = game.beaker.amount_in("dissolved_species", species)
            self.assertAlmostEqual(remaining, amount_before * (1.0 - fraction), places=12)

        self.assertAlmostEqual(game.beaker.liquid_volume, MAX_LIQUID_VOLUME_L, places=12)
        self.assertEqual(result.conservation, "通过")
        MassBalanceValidator.validate_state(game.beaker)

    def test_both_sides_solution_inputs_overflow(self):
        """Both sides add 100 mL solutions in the same round at 0.95 L."""
        game = make_game(seed=11)
        game.beaker.liquid_volume = 0.95
        give(game, "player", "nacl_aq", 1000.0)
        give(game, "bot", "hcl_aq", 1000.0)

        player_action = sub("nacl_aq", 100.0, "mL")
        bot_action = sub("hcl_aq", 100.0, "mL")
        game.validate_action("player", player_action)
        game.validate_action("bot", bot_action)
        result = game.submit_round({"player": player_action, "bot": bot_action})

        report = result.reaction_report
        self.assertTrue(report.overflow)
        overflow = report.overflow[0]
        self.assertAlmostEqual(overflow["volume_L"], 0.15, places=10)
        self.assertEqual(overflow["round"], result.round_no)
        self.assertEqual(len(game.beaker.overflow_log), 1)
        self.assertEqual(game.beaker.overflow_log[0], overflow)

        before = {"Na^+": 0.10, "Cl^-": 0.20, "H^+": 0.10}
        fraction = overflow["volume_L"] / (1.0 + overflow["volume_L"])
        losses = losses_by_species(overflow)
        for species, amount_before in before.items():
            self.assertAlmostEqual(losses[species], amount_before * fraction, places=12)
            remaining = game.beaker.amount_in("dissolved_species", species)
            self.assertAlmostEqual(remaining, amount_before * (1.0 - fraction), places=12)

        self.assertAlmostEqual(game.beaker.liquid_volume, MAX_LIQUID_VOLUME_L, places=12)
        self.assertEqual(result.conservation, "通过")
        MassBalanceValidator.validate_state(game.beaker)

    def test_dilute_operation_overflow(self):
        """Diluting at 0.95 L pushes the volume to 1.05 L and overflows."""
        game = make_game(seed=13)
        game.beaker.liquid_volume = 0.95
        game.beaker.add("dissolved_species", "Na^+", 0.10, "aq")
        game.beaker.add("dissolved_species", "Cl^-", 0.10, "aq")
        # Inert precipitate: must stay in the beaker during liquid overflow.
        game.beaker.add("precipitates", "CaCO3", 0.01, "s")
        give(game, "player", "op_dilute", 10.0)

        action = Action(operation_card_id="op_dilute",
                        operation_params={"volume_ml": 100.0})
        game.validate_action("player", action)
        result = game.submit_round({"player": action, "bot": Action.empty()})

        self.assertTrue(any("稀释" in message for message in result.operation_results))
        report = result.reaction_report
        self.assertTrue(report.overflow)
        overflow = report.overflow[0]
        self.assertAlmostEqual(overflow["volume_L"], 0.05, places=10)
        self.assertEqual(overflow["round"], result.round_no)
        self.assertEqual(len(game.beaker.overflow_log), 1)
        self.assertEqual(game.beaker.overflow_log[0], overflow)

        before = {"Na^+": 0.10, "Cl^-": 0.10}
        fraction = overflow["volume_L"] / (1.0 + overflow["volume_L"])
        losses = losses_by_species(overflow)
        self.assertNotIn("CaCO3", losses)
        for species, amount_before in before.items():
            self.assertAlmostEqual(losses[species], amount_before * fraction, places=12)
            remaining = game.beaker.amount_in("dissolved_species", species)
            self.assertAlmostEqual(remaining, amount_before * (1.0 - fraction), places=12)
        self.assertAlmostEqual(
            game.beaker.amount_in("precipitates", "CaCO3"), 0.01, places=12
        )

        self.assertAlmostEqual(game.beaker.liquid_volume, MAX_LIQUID_VOLUME_L, places=12)
        self.assertEqual(result.conservation, "通过")
        MassBalanceValidator.validate_state(game.beaker)

    def test_gas_escape_and_overflow_same_round(self):
        """R11 produces CO2 gas and water in the same round at ~1.0 L."""
        game = make_game(seed=17)
        game.beaker.liquid_volume = 0.9
        give(game, "player", "hcl_aq", 1000.0)
        give(game, "bot", "nahco3_s", 100.0)

        player_action = sub("hcl_aq", 100.0, "mL")
        bot_action = sub("nahco3_s", 8.4, "g")
        game.validate_action("player", player_action)
        game.validate_action("bot", bot_action)
        result = game.submit_round({"player": player_action, "bot": bot_action})

        report = result.reaction_report
        applied = {entry["reaction_id"]: entry for entry in report.applied}
        self.assertIn("R11", applied)
        extent = applied["R11"]["extent"]

        self.assertTrue(report.gas_escapes)
        self.assertEqual(report.gas_escapes[0]["species"], "CO2")
        self.assertAlmostEqual(report.gas_escapes[0]["amount"], extent, places=10)
        self.assertTrue(game.beaker.escaped_gases)
        self.assertFalse(game.beaker.gases)

        self.assertTrue(report.overflow)
        overflow = report.overflow[0]
        self.assertAlmostEqual(overflow["volume_L"], extent / WATER_MOL_PER_L, places=10)
        self.assertEqual(overflow["round"], result.round_no)
        self.assertEqual(len(game.beaker.overflow_log), 1)
        self.assertEqual(game.beaker.overflow_log[0], overflow)

        # Before overflow: excess H+, spectator Cl-, and Na+ from NaHCO3.
        before = {
            "H^+": 0.10 - extent,
            "Cl^-": 0.10,
            "Na^+": extent,
        }
        fraction = overflow["volume_L"] / (1.0 + overflow["volume_L"])
        losses = losses_by_species(overflow)
        for species, amount_before in before.items():
            self.assertAlmostEqual(losses[species], amount_before * fraction, places=12)
            remaining = game.beaker.amount_in("dissolved_species", species)
            self.assertAlmostEqual(remaining, amount_before * (1.0 - fraction), places=12)

        self.assertAlmostEqual(game.beaker.liquid_volume, MAX_LIQUID_VOLUME_L, places=12)
        self.assertEqual(result.conservation, "通过")
        MassBalanceValidator.validate_state(game.beaker)


if __name__ == "__main__":
    unittest.main()
