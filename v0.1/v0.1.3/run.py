"""Launch the local Beaker Project V0.1 game server (no external dependencies).

Usage:
    python run.py [port]
Then open http://127.0.0.1:8765 in a browser.
"""

from __future__ import annotations

import sys
import webbrowser

from src.web.server import DEFAULT_PORT, start_server


def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_PORT
    url = f"http://127.0.0.1:{port}"
    start_server(port=port)
    print(f"《烧杯计划》V0.1 已启动：{url}")
    print("在浏览器打开上述地址开始游戏；按 Ctrl+C 停止。")
    try:
        webbrowser.open(url)
    except Exception:
        pass
    try:
        import time
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n已停止服务器。")


if __name__ == "__main__":
    main()
