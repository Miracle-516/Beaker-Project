"""Local HTTP API and static file server for Beaker Project V0.1."""

from __future__ import annotations

import json
import logging
import mimetypes
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, Optional
from urllib.parse import urlparse

from src.core.bot import Bot
from src.core.game import Action, Game, GameActionError

STATIC_DIR = Path(__file__).resolve().parent / "static"
DEFAULT_PORT = 8765

_server_lock = threading.Lock()
_game: Optional[Game] = None
_bot: Optional[Bot] = None

# 本地规则机器人决策日志输出到服务控制台（无网络、无外部 API）
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logging.getLogger("beaker.bot").setLevel(logging.DEBUG)


def state_payload() -> Dict:
    """State snapshot plus local bot decision debug info (no hidden hand contents)."""
    payload = get_game().state_dict()
    payload["bot_debug"] = _bot.last_decision if _bot else None
    return payload


def get_game() -> Game:
    global _game, _bot
    if _game is None:
        _game = Game(seed=2026, task_id="T01")
        _bot = Bot("normal", seed=2026)
    return _game


class BeakerHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        # Keep server console quiet except errors
        pass

    def _send_json(self, status: int, payload: Dict) -> None:
        body = json.dumps(payload, ensure_ascii=False, indent=None).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> Dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def _send_file(self, name: str) -> None:
        path = (STATIC_DIR / name).resolve()
        if not path.is_file() or STATIC_DIR not in path.parents:
            self._send_json(404, {"error": "文件不存在"})
            return
        data = path.read_bytes()
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if mime.startswith("text/") or mime == "application/javascript":
            mime += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = urlparse(self.path).path
        with _server_lock:
            if path in ("/api/state", "/api/new"):
                self._send_json(200, state_payload())
                return
            if path == "/api/catalog":
                game = get_game()
                self._send_json(200, {
                    "tasks": [t.to_dict() for t in game.tasks.values()],
                    "reactions": [r.display_equation() for r in game.reactions],
                    "card_count": len(game.cards),
                    "difficulties": ["easy", "normal", "hard"],
                })
                return
        if path in ("/", "/index.html"):
            self._send_file("index.html")
        elif path == "/style.css":
            self._send_file("style.css")
        elif path == "/app.js":
            self._send_file("app.js")
        else:
            self._send_json(404, {"error": "未知路径"})

    def do_POST(self):
        global _game, _bot
        path = urlparse(self.path).path
        try:
            data = self._read_json()
        except Exception as exc:
            self._send_json(400, {"error": f"请求 JSON 无效: {exc}"})
            return
        with _server_lock:
            try:
                if path == "/api/new":
                    seed_raw = data.get("seed")
                    seed = int(seed_raw) if seed_raw not in (None, "") else None
                    difficulty = data.get("difficulty", "normal")
                    task_id = data.get("task_id", "T01")
                    human_role = data.get("human_role", "attacker")
                    _game = Game(seed=seed, task_id=task_id, human_role=human_role)
                    _bot = Bot(difficulty, seed=seed)
                    self._send_json(200, state_payload())
                    return
                if path == "/api/draw":
                    game = get_game()
                    game.draw("player")
                    self._send_json(200, state_payload())
                    return
                if path == "/api/submit":
                    game = get_game()
                    if game.winner is not None:
                        self._send_json(400, {"error": "对局已结束，请开始新对局"})
                        return
                    human_action = Action(
                        substance_card_id=data.get("substance_card_id") or None,
                        substance_amount=data.get("substance_amount"),
                        substance_unit=data.get("substance_unit") or None,
                        operation_card_id=data.get("operation_card_id") or None,
                        operation_type=data.get("operation_type") or None,
                        operation_params=data.get("operation_params") or {},
                        condition_card_ids=list(data.get("condition_card_ids") or []),
                    )
                    # Validate the human action before bot computation for a clear error message.
                    game.validate_action("player", human_action)
                    # Bot obeys the same active-draw limit (max 1 per round).
                    if _bot.choose_draw(game, "bot"):
                        game.draw("bot")
                    bot_action = _bot.choose_action(game, "bot")
                    game.submit_round({"player": human_action, "bot": bot_action})
                    self._send_json(200, state_payload())
                    return
                self._send_json(404, {"error": "未知接口"})
            except GameActionError as exc:
                self._send_json(400, {"error": str(exc)})
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
            except Exception as exc:
                self._send_json(500, {"error": f"结算异常: {type(exc).__name__}: {exc}"})


def start_server(host: str = "127.0.0.1", port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), BeakerHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


if __name__ == "__main__":
    import sys
    port = int(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_PORT
    start_server(port=port)
    print(f"烧杯计划 V0.1 已启动: http://127.0.0.1:{port}")
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
