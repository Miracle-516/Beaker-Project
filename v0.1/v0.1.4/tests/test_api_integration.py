"""HTTP API integration tests for V0.1.2 (self-contained: starts a local server).

Run: python -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import unittest
import urllib.error
import urllib.request

from src.web.server import start_server


class ApiIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = start_server(host="127.0.0.1", port=0)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def get(self, path: str):
        with urllib.request.urlopen(self.base + path) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def post(self, path: str, payload=None):
        data = json.dumps(payload or {}).encode("utf-8")
        req = urllib.request.Request(
            self.base + path, data=data, headers={"Content-Type": "application/json"}, method="POST"
        )
        try:
            with urllib.request.urlopen(req) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def new_game(self, **kwargs):
        payload = {"task_id": "T01", "difficulty": "normal", "human_role": "attacker", "seed": 2026}
        payload.update(kwargs)
        status, data = self.post("/api/new", payload)
        self.assertEqual(status, 200, data)
        return data

    def test_01_new_game_auto_draw_and_repeated_state_reads(self):
        state = self.new_game()
        self.assertEqual(state["round"], 1)
        self.assertEqual(state["players"]["player"]["last_draw"]["round"], 1)
        self.assertEqual(state["players"]["bot"]["last_draw"], {"message": "摸牌 1 张", "round": 1})
        for _ in range(5):
            status, again = self.get("/api/state")
            self.assertEqual(status, 200)
            self.assertEqual(again["players"]["player"]["inventory"], state["players"]["player"]["inventory"])
            self.assertEqual(again["players"]["bot"]["card_count"], state["players"]["bot"]["card_count"])

        status, rejected = self.post("/api/draw", {})
        self.assertEqual(status, 400)
        self.assertIn("自动获得", rejected["error"])
        _, after = self.get("/api/state")
        self.assertEqual(after["players"]["player"]["inventory"], state["players"]["player"]["inventory"])

    def test_02_each_submit_auto_draws_both_sides_even_on_empty_pass(self):
        state = self.new_game()
        for round_no in range(1, 5):
            self.assertEqual(state["round"], round_no)
            status, state = self.post("/api/submit", {"condition_card_ids": [], "operation_params": {}})
            self.assertEqual(status, 200, state)
            if state["winner"] is None:
                self.assertEqual(state["players"]["player"]["last_draw"]["round"], round_no + 1)
                self.assertEqual(state["players"]["bot"]["last_draw"]["round"], round_no + 1)

    def test_03_temperature_effects_exposed_consistently_via_api(self):
        seed = next(
            s for s in range(1, 100)
            if "cond_heat" in [
                c["card_id"] for c in self.new_game(seed=s)["players"]["player"]["inventory"]
            ]
        )
        state = self.new_game(seed=seed)
        status, state = self.post("/api/submit", {
            "condition_card_ids": ["cond_heat"],
            "operation_params": {},
        })
        self.assertEqual(status, 200, state)
        self.assertEqual(state["beaker"]["temperature_C"], 45.0)
        effects = state["beaker"]["temperature_effects"]
        self.assertEqual(len(effects), 1)
        self.assertEqual(effects[0]["card_id"], "cond_heat")
        self.assertEqual(effects[0]["delta"], 20.0)
        self.assertEqual(effects[0]["remaining_rounds"], 2)
        self.assertEqual(effects[0]["owner"], "player")
        self.assertNotIn("heated", state["beaker"]["environmental_conditions"])

    def test_04_terminal_round_stops_auto_draw_and_rejects_submit(self):
        state = self.new_game(task_id="T01")
        for _ in range(25):
            if state["winner"]:
                break
            status, state = self.post("/api/submit", {"condition_card_ids": [], "operation_params": {}})
            self.assertEqual(status, 200, state)
        self.assertEqual(state["round"], 20)
        self.assertEqual(state["round_no"], 21)
        self.assertEqual(state["players"]["player"]["last_draw"]["round"], 20)
        status, payload = self.post("/api/submit", {})
        self.assertEqual(status, 400)
        self.assertIn("对局已结束", payload["error"])
        status, _ = self.post("/api/draw", {})
        self.assertEqual(status, 400)

    def test_05_bot_debug_and_invalid_operation_rollback(self):
        state = self.new_game()
        status, state = self.post("/api/submit", {"condition_card_ids": [], "operation_params": {}})
        self.assertEqual(status, 200)
        debug = state["bot_debug"]
        self.assertLessEqual(debug["legal_candidates"], debug["total_candidates"])
        self.assertIn("模拟范围", debug["reason"])
        status, payload = self.post("/api/submit", {
            "operation_card_id": "op_filter",
            "operation_params": {"targets": "all", "destination": "store"},
            "condition_card_ids": [],
        })
        # Either the card is not held, or the operation precondition fails;
        # in both cases the round must not advance.
        self.assertEqual(status, 400)
        self.assertTrue(payload["error"])
        _, after = self.get("/api/state")
        self.assertEqual(after["round"], state["round"])
        self.assertEqual(after["players"]["player"]["inventory"], state["players"]["player"]["inventory"])

    def test_06_difficulty_fixed_to_normal_and_seed_reproducible(self):
        a = self.new_game(seed=2026, difficulty="hard")
        b = self.new_game(seed=2026, difficulty="easy")
        self.assertEqual(a, b)
        _, a1 = self.post("/api/submit", {"condition_card_ids": [], "operation_params": {}})
        c = self.new_game(seed=2026, difficulty="hard")
        self.assertEqual(c, a)
        _, c1 = self.post("/api/submit", {"condition_card_ids": [], "operation_params": {}})
        self.assertEqual(a1, c1)
        self.assertEqual(a1["bot_debug"]["difficulty"], "normal")


if __name__ == "__main__":
    unittest.main()
