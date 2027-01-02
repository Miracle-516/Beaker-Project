"""V0.1.3 fixes: reaction-wave intermediate volume validation and duplicate-ID
checks in the card / reaction / task data loaders.

Run: python -m unittest discover -s tests -v
"""

from __future__ import annotations

import copy
import json
import tempfile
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
from src.core.validator import ConservationError, MassBalanceValidator, MaterialLedger

DATA = Path(__file__).resolve().parent.parent / "src" / "data"
CARDS = load_cards(DATA / "cards.json")
REACTIONS = load_reactions(DATA / "reactions.json")
TASKS = load_tasks(DATA / "tasks.json")


class WaveVolumeTests(unittest.TestCase):
    def test_01_neutralization_water_overflow_settles_successfully(self):
        """R10 water puts volume just over 1 L; overflow must run, not abort the round."""
        game = Game(cards=CARDS, reactions=REACTIONS, tasks=TASKS, seed=7, task_id="T01")
        for pid in ("player", "bot"):
            for cid in ("hcl_aq", "naoh_aq"):
                game.players[pid].inventory.entries[cid] = InventoryEntry.from_card(CARDS[cid], 1000.0)
        game.beaker.liquid_volume = 0.990

        result = game.submit_round({
            "player": Action(substance_card_id="hcl_aq", substance_amount=5.0, substance_unit="mL"),
            "bot": Action(substance_card_id="naoh_aq", substance_amount=5.0, substance_unit="mL"),
        })

        self.assertEqual(game.round_no, 2)
        self.assertTrue(result.reaction_report.overflow)
        self.assertIn("R10", [a["reaction_id"] for a in result.reaction_report.applied])
        self.assertAlmostEqual(game.beaker.liquid_volume, MAX_LIQUID_VOLUME_L, places=9)

        expected_excess = (0.990 + 0.005 + 0.005 + 0.005 / WATER_MOL_PER_L) - MAX_LIQUID_VOLUME_L
        self.assertGreater(expected_excess, 0.0)
        overflow = result.reaction_report.overflow[0]
        self.assertAlmostEqual(overflow["volume_L"], expected_excess, places=9)

        fraction = expected_excess / (MAX_LIQUID_VOLUME_L + expected_excess)
        losses = {loss["species"]: loss["amount"] for loss in overflow["losses"]}
        for species in ("Na^+", "Cl^-"):
            self.assertAlmostEqual(losses[species], 0.005 * fraction, places=8)
            self.assertAlmostEqual(game.beaker.dissolved_species[species].amount, 0.005 * (1.0 - fraction), places=8)
        self.assertEqual(len(overflow["losses"]), 2)
        MassBalanceValidator.validate_state(game.beaker)
        self.assertEqual(result.conservation, "通过")

    def test_02_multiwave_transient_overshoot_without_overflow(self):
        """Wave 1 R11 temporarily exceeds 1 L; wave 2 R02 consumes water and CO2."""
        engine = ReactionEngine(REACTIONS)
        beaker = BeakerState(liquid_volume=0.9995, temperature=25.0)
        amounts = (("HCO3^-", 1.0), ("H^+", 1.0), ("CO3^2-", 1.0), ("Na^+", 2.0))
        for key, amount in amounts:
            beaker.add("dissolved_species", key, amount, "aq")
        ledger = MaterialLedger()
        ledger.add_input("H2O", beaker.liquid_volume * WATER_MOL_PER_L, "l")
        for key, amount in amounts:
            ledger.add_input(key, amount, "aq")

        # Wave 1 produces 1 mol H2O (~0.018 L), temporarily crossing the 1 L cap.
        self.assertGreater(beaker.liquid_volume + 1.0 / WATER_MOL_PER_L, MAX_LIQUID_VOLUME_L)
        report = engine.resolve(beaker, ledger, 1)

        self.assertEqual([w.wave for w in report.waves], [1, 2])
        self.assertEqual(list(report.waves[0].extents), ["R11"])
        self.assertEqual(list(report.waves[1].extents), ["R02"])
        self.assertAlmostEqual(beaker.liquid_volume, 0.9995, places=9)
        self.assertEqual(report.overflow, [])
        self.assertEqual(beaker.overflow_log, [])
        self.assertEqual(report.gas_escapes, [])
        self.assertFalse(beaker.gases)
        MassBalanceValidator.validate_state(beaker)

    def test_03_negative_amount_charge_and_stoichiometry_still_rejected(self):
        by_id = {r.id: r for r in REACTIONS}
        before = BeakerState(liquid_volume=0.99, temperature=25.0)
        for key, amount in (("H^+", 0.05), ("OH^-", 0.05), ("Na^+", 0.05), ("Cl^-", 0.05)):
            before.add("dissolved_species", key, amount, "aq")
        extent = 0.02
        after = before.clone()
        after.consume_for_reaction("H^+", "aq", extent)
        after.consume_for_reaction("OH^-", "aq", extent)
        after.produce_from_reaction("H2O", "l", extent)
        extents = {"R10": extent}

        negative = after.clone()
        negative.dissolved_species["Na^+"].amount = -0.001
        negative.dissolved_species["Cl^-"].amount = -0.001  # keep charge neutral
        with self.assertRaisesRegex(ConservationError, "负数"):
            MassBalanceValidator.validate_state(negative, check_volume=False)

        charged = after.clone()
        charged.add("dissolved_species", "Na^+", 0.01, "aq")
        with self.assertRaisesRegex(ConservationError, "电荷"):
            MassBalanceValidator.validate_state(charged, check_volume=False)

        wrong_stoich = after.clone()
        wrong_stoich.produce_from_reaction("H2O", "l", 0.01)
        with self.assertRaisesRegex(ConservationError, "化学计量"):
            MassBalanceValidator.validate_reaction_step(before, wrong_stoich, extents, by_id)

    def test_04_final_volume_cap_still_enforced(self):
        over_cap = BeakerState(liquid_volume=1.2, temperature=25.0)
        with self.assertRaisesRegex(ConservationError, "液体体积越界"):
            MassBalanceValidator.validate_state(over_cap)
        with self.assertRaisesRegex(ConservationError, "液体体积越界"):
            MassBalanceValidator.validate_transition(
                BeakerState(liquid_volume=1.0), over_cap, MaterialLedger()
            )


class DuplicateIdLoaderTests(unittest.TestCase):
    def setUp(self):
        # Keep temporary files inside the workspace so no external writes occur.
        self._tmp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.tmp_dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _duplicate_payload(self, filename: str, key: str):
        """Append a copy of the first record, producing a duplicate ID in file and memory data."""
        raw = json.loads((DATA / filename).read_text(encoding="utf-8"))
        raw[key] = list(raw[key]) + [copy.deepcopy(raw[key][0])]
        path = self.tmp_dir / filename
        path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        return raw, path

    def test_05_duplicate_card_id_rejected_by_file_and_data_loaders(self):
        raw, path = self._duplicate_payload("cards.json", "cards")
        dup_id = raw["cards"][0]["id"]
        for loader, arg in ((load_cards, path), (load_cards_from_data, raw)):
            with self.subTest(loader=loader.__name__):
                with self.assertRaises(ValueError) as ctx:
                    loader(arg)
                self.assertIn(dup_id, str(ctx.exception))

    def test_06_duplicate_reaction_id_rejected_by_file_and_data_loaders(self):
        raw, path = self._duplicate_payload("reactions.json", "reactions")
        dup_id = raw["reactions"][0]["id"]
        for loader, arg in ((load_reactions, path), (load_reactions_from_data, raw)):
            with self.subTest(loader=loader.__name__):
                with self.assertRaises(ValueError) as ctx:
                    loader(arg)
                self.assertIn(dup_id, str(ctx.exception))

    def test_07_duplicate_task_id_rejected_by_file_and_data_loaders(self):
        raw, path = self._duplicate_payload("tasks.json", "tasks")
        dup_id = raw["tasks"][0]["task_id"]
        for loader, arg in ((load_tasks, path), (load_tasks_from_data, raw)):
            with self.subTest(loader=loader.__name__):
                with self.assertRaises(ValueError) as ctx:
                    loader(arg)
                self.assertIn(dup_id, str(ctx.exception))

    def test_08_official_data_loads_with_expected_counts(self):
        cards_raw = json.loads((DATA / "cards.json").read_text(encoding="utf-8"))
        reactions_raw = json.loads((DATA / "reactions.json").read_text(encoding="utf-8"))
        tasks_raw = json.loads((DATA / "tasks.json").read_text(encoding="utf-8"))
        # V0.1.3 stage-two catalog: 44->52 cards, 24->28 reactions, 5->9 tasks.
        self.assertEqual(len(load_cards(DATA / "cards.json")), 52)
        self.assertEqual(len(load_cards_from_data(cards_raw)), 52)
        self.assertEqual(len(load_reactions(DATA / "reactions.json")), 28)
        self.assertEqual(len(load_reactions_from_data(reactions_raw)), 28)
        self.assertEqual(len(load_tasks(DATA / "tasks.json")), 9)
        self.assertEqual(len(load_tasks_from_data(tasks_raw)), 9)


if __name__ == "__main__":
    unittest.main()
