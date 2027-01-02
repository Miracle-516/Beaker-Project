"""V0.1.4 stage one fixes: liquid water yield must be recorded in the
material ledger exactly once while keeping its liquid volume contribution.

Run: python -m unittest discover -s tests -v
"""

from __future__ import annotations

import unittest
from pathlib import Path

from src.core.beaker import BeakerState
from src.core.cards import load_cards, load_cards_from_data
from src.core.game import Action, Game
from src.core.inventory import InventoryEntry
from src.core.operations import OperationError, apply_substance_card
from src.core.reaction import load_reactions
from src.core.substance import YieldEntry
from src.core.tasks import load_tasks
from src.core.units import WATER_MOL_PER_L
from src.core.validator import MassBalanceValidator, MaterialLedger

DATA = Path(__file__).resolve().parent.parent / "src" / "data"
CARDS = load_cards(DATA / "cards.json")
REACTIONS = load_reactions(DATA / "reactions.json")
TASKS = load_tasks(DATA / "tasks.json")


def _liquid_water_card_payload(card_id: str, card_phase: str, concentration):
    """Test-only substance card whose dissolution yield is liquid water."""
    return {
        "cards": [
            {
                "id": card_id,
                "name": "测试液态水产物卡",
                "card_type": "substance",
                "element_label": "测试",
                "formula": "H2O",
                "category": "其他",
                "phase": card_phase,
                "molar_mass": 18.015,
                "concentration": concentration,
                "dissolution_behavior": "liquid",
                "ionization_behavior": "none",
                "risk_level": "normal",
                "supported_conditions": [],
                "description": "仅用于回归测试，不进入正式卡牌数据",
                "yields": [{"species": "H2O", "coefficient": 1, "phase": "l"}],
                "amount_unit": "mL" if card_phase == "aq" else "mol",
                "default_amount": 100 if card_phase == "aq" else 1,
                "draw_weight": 0,
                "minimum_increment": 1 if card_phase == "aq" else 0.01,
            }
        ]
    }


def _h2o_additions(ledger: MaterialLedger):
    return [entry for entry in ledger.additions if entry.species == "H2O"]


class LiquidWaterYieldLedgerTests(unittest.TestCase):
    def test_01_liquid_water_yield_recorded_once_and_adds_volume(self):
        card = load_cards_from_data(
            _liquid_water_card_payload("test_water_liquid", "l", None)
        )["test_water_liquid"]
        beaker = BeakerState(liquid_volume=0.100, temperature=25.0)
        before = beaker.clone()
        ledger = MaterialLedger()

        apply_substance_card(beaker, card, card_moles=2.0, volume_l=0.0, ledger=ledger)

        water_entries = _h2o_additions(ledger)
        self.assertEqual(len(water_entries), 1)
        self.assertEqual(water_entries[0].phase, "l")
        self.assertAlmostEqual(water_entries[0].amount, 2.0, places=12)
        self.assertAlmostEqual(ledger.water_additions, 2.0, places=12)
        self.assertAlmostEqual(
            beaker.liquid_volume, 0.100 + 2.0 / WATER_MOL_PER_L, places=12
        )
        MassBalanceValidator.validate_state(beaker)
        MassBalanceValidator.validate_transition(before, beaker, ledger)

    def test_02_liquid_water_yield_with_solvent_keeps_both_legitimate_inputs(self):
        card = load_cards_from_data(
            _liquid_water_card_payload("test_water_liquid", "l", None)
        )["test_water_liquid"]
        beaker = BeakerState(liquid_volume=0.100, temperature=25.0)
        before = beaker.clone()
        ledger = MaterialLedger()

        apply_substance_card(beaker, card, card_moles=0.5, volume_l=0.050, ledger=ledger)

        water_entries = _h2o_additions(ledger)
        # Two legitimate inputs: 50 mL solvent water + 0.5 mol yielded liquid water.
        self.assertEqual(len(water_entries), 2)
        self.assertAlmostEqual(
            ledger.water_additions, 0.050 * WATER_MOL_PER_L + 0.5, places=10
        )
        self.assertAlmostEqual(
            beaker.liquid_volume, 0.100 + 0.050 + 0.5 / WATER_MOL_PER_L, places=12
        )
        MassBalanceValidator.validate_state(beaker)
        MassBalanceValidator.validate_transition(before, beaker, ledger)

    def test_03_liquid_water_yield_settles_through_game_round(self):
        water_card = load_cards_from_data(
            _liquid_water_card_payload("test_water_solution", "aq", 1.0)
        )["test_water_solution"]
        cards = dict(CARDS)
        cards[water_card.id] = water_card
        game = Game(cards=cards, reactions=REACTIONS, tasks=TASKS, seed=11, task_id="T01")
        game.players["player"].inventory.entries[water_card.id] = InventoryEntry.from_card(
            water_card, 100.0
        )

        result = game.submit_round({
            "player": Action(
                substance_card_id=water_card.id,
                substance_amount=10.0,
                substance_unit="mL",
            ),
            "bot": Action.empty(),
        })

        self.assertEqual(game.round_no, 2)
        self.assertEqual(result.conservation, "通过")
        # 10 mL solvent + 0.01 mol yielded liquid water (c = 1 mol/L, V = 0.01 L).
        expected_volume = 0.100 + 0.010 + 0.010 / WATER_MOL_PER_L
        self.assertAlmostEqual(game.beaker.liquid_volume, expected_volume, places=12)
        MassBalanceValidator.validate_state(game.beaker)

    def test_04_regular_products_unchanged(self):
        beaker = BeakerState(liquid_volume=0.100, temperature=25.0)
        before = beaker.clone()
        ledger = MaterialLedger()

        apply_substance_card(beaker, CARDS["nacl_aq"], card_moles=0.01, volume_l=0.010, ledger=ledger)
        apply_substance_card(beaker, CARDS["caco3_s"], card_moles=0.02, volume_l=0.0, ledger=ledger)
        apply_substance_card(beaker, CARDS["co2_g"], card_moles=0.03, volume_l=0.0, ledger=ledger)

        self.assertAlmostEqual(
            beaker.liquid_volume, 0.100 + 0.010, places=12
        )
        self.assertAlmostEqual(beaker.amount_in("dissolved_species", "Na^+"), 0.01, places=12)
        self.assertAlmostEqual(beaker.amount_in("dissolved_species", "Cl^-"), 0.01, places=12)
        self.assertAlmostEqual(beaker.amount_in("unreacted_solids", "CaCO3"), 0.02, places=12)
        self.assertAlmostEqual(beaker.amount_in("gases", "CO2"), 0.03, places=12)

        water_entries = _h2o_additions(ledger)
        self.assertEqual(len(water_entries), 1)
        self.assertAlmostEqual(water_entries[0].amount, 0.010 * WATER_MOL_PER_L, places=10)
        nacl_entries = [e for e in ledger.additions if e.species in ("Na^+", "Cl^-")]
        self.assertEqual(len(nacl_entries), 2)
        caco3_entries = [e for e in ledger.additions if e.species == "CaCO3"]
        self.assertEqual(len(caco3_entries), 1)
        self.assertAlmostEqual(caco3_entries[0].amount, 0.02, places=12)
        co2_entries = [e for e in ledger.additions if e.species == "CO2"]
        self.assertEqual(len(co2_entries), 1)
        self.assertAlmostEqual(co2_entries[0].amount, 0.03, places=12)

        MassBalanceValidator.validate_state(beaker)
        MassBalanceValidator.validate_transition(before, beaker, ledger)

    def test_05_unsupported_liquid_yield_still_rejected(self):
        card = load_cards_from_data(
            _liquid_water_card_payload("test_water_liquid", "l", None)
        )["test_water_liquid"]
        # Replace the yield with a non-water liquid to ensure the guard remains.
        card.substance.yields[0] = YieldEntry("C2H5OH", 1.0, "l")
        beaker = BeakerState(liquid_volume=0.100, temperature=25.0)
        with self.assertRaisesRegex(OperationError, "不支持的产物相态"):
            apply_substance_card(beaker, card, card_moles=0.1, volume_l=0.0, ledger=MaterialLedger())


if __name__ == "__main__":
    unittest.main()
