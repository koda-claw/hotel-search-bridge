"""
hotel-search-bridge CLI 入口
命令: search / detail / ping
"""

import argparse
import asyncio
import json
import socket
import subprocess
import sys
import time
from pathlib import Path

import websockets

from hotel_search.protocol import (
    WS_HOST,
    WS_PORT,
    TOKEN_FILE_PATH,
    SEARCH_TIMEOUT_SECONDS,
)

_BRIDGE_MODULE = Path(__file__).parent / "bridge.py"
_STARTUP_TIMEOUT = 15  # 等待 bridge 就绪的最大秒数
_CLI_TIMEOUT = SEARCH_TIMEOUT_SECONDS


# ---------------------------------------------------------------------------
# 端口/Bridge 探活
# ---------------------------------------------------------------------------

def _port_open() -> bool:
    """检测 9716 端口是否有进程在监听。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(1)
        try:
            s.connect((WS_HOST, WS_PORT))
            return True
        except OSError:
            return False


async def _ws_ping(token: str) -> bool:
    """
    尝试 WebSocket 连接并发送 hello，验证对端确实是我们的 bridge。
    返回 True 表示真 bridge 在线且 token 匹配。
    """
    uri = f"ws://{WS_HOST}:{WS_PORT}"
    try:
        async with websockets.connect(uri, open_timeout=3) as ws:
            await ws.send(json.dumps({"type": "client_connect", "token": token}))
            # 等待回应：bridge 不会主动回 hello，但若 token 错误会发 error 后关闭
            # 若连接正常保持则说明 token 匹配
            try:
                msg = await asyncio.wait_for(ws.recv(), timeout=3)
                data = json.loads(msg)
                if data.get("type") == "error" and data.get("code") == "TOKEN_MISMATCH":
                    return False
            except asyncio.TimeoutError:
                # 未收到 error 说明 token OK，bridge 在等待指令
                pass
            return True
    except Exception:
        return False


def _read_token() -> str:
    token_path = Path(TOKEN_FILE_PATH).expanduser()
    if token_path.exists():
        return token_path.read_text().strip()
    return ""


def _start_bridge() -> subprocess.Popen:
    """用 sys.executable 启动 bridge.py，避免 uv run 冷启动延迟。"""
    proc = subprocess.Popen(
        [sys.executable, str(_BRIDGE_MODULE)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return proc


async def _wait_bridge_ready(token: str) -> bool:
    """轮询直到 bridge 就绪或超时。"""
    deadline = time.monotonic() + _STARTUP_TIMEOUT
    while time.monotonic() < deadline:
        if _port_open():
            if await _ws_ping(token):
                return True
        await asyncio.sleep(0.5)
    return False


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

async def _ensure_bridge() -> str:
    """
    确保 bridge 正在运行并返回 token。
    - 端口已占用 + ping 通 → 复用
    - 端口已占用 + ping 不通 → 报错（可能是其他进程）
    - 端口空闲 → 启动 bridge，等待就绪
    """
    token = _read_token()

    if _port_open():
        if token and await _ws_ping(token):
            return token
        _fatal("端口 9716 已被其他进程占用，或 token 不匹配，请手动停止该进程后重试。")

    # 启动 bridge
    _start_bridge()
    # bridge 启动后会生成/加载 token，需重新读取
    # 先等一小段让进程起来写文件
    await asyncio.sleep(0.3)
    token = _read_token()

    if not await _wait_bridge_ready(token):
        _fatal(f"Bridge 启动超时（{_STARTUP_TIMEOUT}s），请检查 bridge.py 日志。")

    # 再次读取以防进程生成了新 token
    token = _read_token()
    return token


def _fatal(msg: str) -> None:
    print(json.dumps({"error": msg}), file=sys.stdout)
    sys.exit(1)


# ---------------------------------------------------------------------------
# 命令实现
# ---------------------------------------------------------------------------

async def cmd_ping(_args: argparse.Namespace) -> None:
    token = _read_token()
    if not token:
        _fatal("未找到 token 文件，bridge 可能从未启动。")
    if _port_open() and await _ws_ping(token):
        print(json.dumps({"status": "ok", "bridge": f"ws://{WS_HOST}:{WS_PORT}"}))
    else:
        print(json.dumps({"status": "offline"}))


async def cmd_search(args: argparse.Namespace) -> None:
    token = await _ensure_bridge()
    uri = f"ws://{WS_HOST}:{WS_PORT}"

    try:
        async with websockets.connect(uri, open_timeout=10) as ws:
            # 握手
            await ws.send(json.dumps({"type": "client_connect", "token": token}))

            # 发送搜索请求
            import uuid
            req_id = str(uuid.uuid4())
            payload = {
                "id": req_id,
                "type": "search_hotels",
                "payload": {
                    "city": args.city,
                    "checkin": args.checkin,
                    "checkout": args.checkout,
                    "keyword": args.keyword or "",
                },
            }
            await ws.send(json.dumps(payload))

            # 等待结果
            result = await asyncio.wait_for(
                _wait_result(ws, req_id),
                timeout=_CLI_TIMEOUT,
            )

        if args.limit and isinstance(result.get("hotels"), list):
            result["hotels"] = result["hotels"][: args.limit]

        print(json.dumps(result, ensure_ascii=False, indent=2))

    except asyncio.TimeoutError:
        _fatal(f"等待搜索结果超时（{_CLI_TIMEOUT}s）")
    except Exception as exc:
        _fatal(str(exc))


async def cmd_detail(args: argparse.Namespace) -> None:
    token = await _ensure_bridge()
    uri = f"ws://{WS_HOST}:{WS_PORT}"

    try:
        async with websockets.connect(uri, open_timeout=10) as ws:
            await ws.send(json.dumps({"type": "client_connect", "token": token}))

            import uuid
            req_id = str(uuid.uuid4())
            payload = {
                "id": req_id,
                "type": "get_hotel_detail",
                "payload": {
                    "hotel_id": args.hotel_id,
                },
            }
            await ws.send(json.dumps(payload))

            result = await asyncio.wait_for(
                _wait_result(ws, req_id),
                timeout=_CLI_TIMEOUT,
            )

        print(json.dumps(result, ensure_ascii=False, indent=2))

    except asyncio.TimeoutError:
        _fatal(f"等待详情结果超时（{_CLI_TIMEOUT}s）")
    except Exception as exc:
        _fatal(str(exc))


async def _wait_result(ws, req_id: str) -> dict:
    """从 ws 消息流中找到匹配 req_id 的 result 消息。"""
    async for raw in ws:
        msg = json.loads(raw)
        if msg.get("type") == "ping":
            # 回 pong
            await ws.send(json.dumps({"type": "pong", "ts": msg.get("ts", "")}))
            continue
        if msg.get("type") == "error":
            raise RuntimeError(f"Bridge 返回错误: {msg.get('code')} {msg.get('message')}")
        if msg.get("type") == "result" and msg.get("id") == req_id:
            if msg.get("status") != "ok":
                raise RuntimeError(f"任务失败: {msg.get('error')} ({msg.get('code')})")
            return msg.get("data") or {}
    raise RuntimeError("连接关闭，未收到结果")


# ---------------------------------------------------------------------------
# argparse
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hotel-search",
        description="Hotel Search Bridge CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # search
    p_search = sub.add_parser("search", help="搜索酒店列表")
    p_search.add_argument("--city", required=True, help="城市名称")
    p_search.add_argument("--checkin", required=True, help="入住日期 YYYY-MM-DD")
    p_search.add_argument("--checkout", required=True, help="退房日期 YYYY-MM-DD")
    p_search.add_argument("--keyword", default="", help="关键词（可选）")
    p_search.add_argument("--limit", type=int, default=None, help="最多返回 N 条结果")
    p_search.add_argument("--output", default="json", choices=["json"], help="输出格式（目前仅支持 json）")

    # detail
    p_detail = sub.add_parser("detail", help="获取酒店详情")
    p_detail.add_argument("--hotel-id", required=True, dest="hotel_id", help="酒店 ID")

    # ping
    sub.add_parser("ping", help="检测 bridge 是否在线")

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    handlers = {
        "search": cmd_search,
        "detail": cmd_detail,
        "ping": cmd_ping,
    }
    coro = handlers[args.command](args)
    asyncio.run(coro)


if __name__ == "__main__":
    main()
