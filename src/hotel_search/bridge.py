"""
hotel-search-bridge WebSocket server
接收 CLI 命令，转发给 Chrome Extension (CS)，收集结果返回给 CLI。
"""

import asyncio
import json
import logging
import uuid
from pathlib import Path
from typing import Optional

import websockets
from websockets.asyncio.server import ServerConnection, serve

from hotel_search.protocol import (
    BridgeState,
    ErrorCode,
    WS_HOST,
    WS_PORT,
    TOKEN_FILE_PATH,
    PING_INTERVAL_SECONDS,
    PONG_TIMEOUT_SECONDS,
    MAX_MISSED_PONGS,
    SEARCH_TIMEOUT_SECONDS,
)

logger = logging.getLogger("hotel_search.bridge")


class BridgeServer:
    def __init__(self):
        self.state = BridgeState.IDLE
        self.token: str = ""
        self.cs_connection: Optional[ServerConnection] = None
        self.client_connection: Optional[ServerConnection] = None
        self._pending_request: Optional[dict] = None
        self._pending_future: Optional[asyncio.Future] = None
        self._missed_pongs: int = 0
        self._ping_task: Optional[asyncio.Task] = None

    def _ensure_token(self) -> str:
        token_path = Path(TOKEN_FILE_PATH).expanduser()
        if token_path.exists():
            self.token = token_path.read_text().strip()
        if not self.token:
            self.token = str(uuid.uuid4())
            token_path.parent.mkdir(parents=True, exist_ok=True)
            token_path.write_text(self.token)
            logger.info("Generated new token: %s", self.token)
        return self.token

    def _transition(self, new_state: BridgeState) -> None:
        logger.info("State: %s -> %s", self.state.value, new_state.value)
        self.state = new_state

    async def _ping_loop(self, ws: ServerConnection) -> None:
        while True:
            await asyncio.sleep(PING_INTERVAL_SECONDS)
            try:
                await ws.send(json.dumps({
                    "type": "ping",
                    "ts": "",
                }))
                # 等待 pong
                try:
                    await asyncio.wait_for(
                        self._wait_pong(ws),
                        timeout=PONG_TIMEOUT_SECONDS,
                    )
                    self._missed_pongs = 0
                except asyncio.TimeoutError:
                    self._missed_pongs += 1
                    if self._missed_pongs >= MAX_MISSED_PONGS:
                        logger.warning("CS missed %d pongs, closing", self._missed_pongs)
                        await ws.close(1008, "Health check failed")
                        return
            except Exception:
                return

    async def _wait_pong(self, ws: ServerConnection) -> None:
        """Wait for a pong message (used inside _ping_loop)."""
        # This is handled in _message_loop, no need for separate wait
        pass

    async def _handle_connection(self, ws: ServerConnection) -> None:
        logger.info("New connection from %s", ws.remote_address)
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=10)
            msg = json.loads(raw)
            msg_type = msg.get("type", "")

            if msg_type == "hello":
                # === Content Script 连接 ===
                if msg.get("token") != self.token:
                    logger.warning("Token mismatch, rejecting CS")
                    await ws.send(json.dumps({
                        "type": "error",
                        "code": ErrorCode.TOKEN_MISMATCH.value,
                        "message": "Token mismatch",
                    }))
                    await ws.close(1008, "TOKEN_MISMATCH")
                    return

                # 如果已有 CS 连接，关闭旧的
                if self.cs_connection and self.cs_connection != ws:
                    logger.info("Replacing existing CS connection")
                    try:
                        await self.cs_connection.close(1008, "Replaced")
                    except Exception:
                        pass

                self.cs_connection = ws
                logger.info("CS connected, page: %s, state: %s", msg.get("page", ""), self.state.value)

                # 恢复挂起任务
                if self.state == BridgeState.WAITING_RECONNECT and self._pending_request:
                    logger.info("CS reconnected, resuming pending task")
                    await ws.send(json.dumps(self._pending_request))
                    self._transition(BridgeState.SEARCHING)

                # 启动 ping
                self._missed_pongs = 0
                self._ping_task = asyncio.create_task(self._ping_loop(ws))
                await self._cs_message_loop(ws)

            elif msg_type == "client_connect":
                # === CLI 客户端连接 ===
                if msg.get("token") != self.token:
                    logger.warning("Token mismatch, rejecting CLI")
                    await ws.send(json.dumps({
                        "type": "error",
                        "code": ErrorCode.TOKEN_MISMATCH.value,
                        "message": "Token mismatch",
                    }))
                    await ws.close(1008, "TOKEN_MISMATCH")
                    return

                if self.client_connection and self.client_connection != ws:
                    try:
                        await self.client_connection.close(1008, "Replaced")
                    except Exception:
                        pass

                self.client_connection = ws
                logger.info("CLI client connected")
                await self._client_message_loop(ws)

            else:
                await ws.close(1008, "First message must be 'hello' or 'client_connect'")

        except asyncio.TimeoutError:
            logger.warning("Waiting for handshake timeout")
        except websockets.exceptions.ConnectionClosed as exc:
            logger.info("Connection closed: %s", exc)
        finally:
            if self.cs_connection is ws:
                self.cs_connection = None
                if self._ping_task:
                    self._ping_task.cancel()
                    self._ping_task = None
                # CS disconnected during search -> wait for reconnect
                if self.state == BridgeState.SEARCHING and self._pending_request:
                    self._transition(BridgeState.WAITING_RECONNECT)
            if self.client_connection is ws:
                self.client_connection = None

    async def _cs_message_loop(self, ws: ServerConnection) -> None:
        """处理来自 Content Script 的消息。"""
        async for raw in ws:
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue

            msg_type = msg.get("type", "")

            if msg_type == "pong":
                self._missed_pongs = 0

            elif msg_type == "result":
                # CS 返回搜索结果
                result_msg = msg
                # 通知 CLI 客户端
                if self.client_connection:
                    try:
                        await self.client_connection.send(json.dumps(result_msg))
                    except Exception:
                        pass
                # 通知等待的 future
                if self._pending_future and not self._pending_future.done():
                    if msg.get("status") == "ok":
                        self._pending_future.set_result(msg.get("data", {}))
                    else:
                        self._pending_future.set_exception(
                            RuntimeError(f"Task failed: {msg.get('error')} ({msg.get('code')})")
                        )
                self._pending_request = None
                self._transition(BridgeState.IDLE)

            elif msg_type == "error":
                # CS 返回错误
                if self.client_connection:
                    try:
                        await self.client_connection.send(json.dumps(msg))
                    except Exception:
                        pass
                if self._pending_future and not self._pending_future.done():
                    self._pending_future.set_exception(
                        RuntimeError(f"CS error: {msg.get('error')} ({msg.get('code')})")
                    )
                self._pending_request = None
                self._transition(BridgeState.IDLE)

    async def _client_message_loop(self, ws: ServerConnection) -> None:
        """处理来自 CLI 的命令。"""
        async for raw in ws:
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue

            msg_type = msg.get("type", "")

            if msg_type == "ping":
                await ws.send(json.dumps({"type": "pong", "ts": ""}))

            elif msg_type in ("search_hotels", "get_hotel_detail"):
                await self._handle_search_command(msg)

    async def _handle_search_command(self, msg: dict) -> None:
        """处理搜索命令：转发给 CS。"""
        if self.cs_connection is None:
            error_msg = {
                "id": msg.get("id", ""),
                "type": "result",
                "status": "error",
                "error": "Chrome extension not connected. Please open hotels.ctrip.com in Chrome.",
                "code": "NO_CS_CONNECTION",
            }
            if self.client_connection:
                try:
                    await self.client_connection.send(json.dumps(error_msg))
                except Exception:
                    pass
            return

        self._pending_request = msg
        self._pending_future = asyncio.get_event_loop().create_future()
        self._transition(BridgeState.SEARCHING)

        # 转发给 CS
        try:
            await self.cs_connection.send(json.dumps(msg))
        except Exception as exc:
            self._pending_future.set_exception(exc)
            self._transition(BridgeState.IDLE)
            return

        # 等待结果或超时
        try:
            await asyncio.wait_for(self._pending_future, timeout=SEARCH_TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            logger.warning("Search timeout after %ds", SEARCH_TIMEOUT_SECONDS)
            self._transition(BridgeState.WAITING_RECONNECT)
            error_msg = {
                "id": msg.get("id", ""),
                "type": "result",
                "status": "error",
                "error": f"Search timeout ({SEARCH_TIMEOUT_SECONDS}s)",
                "code": ErrorCode.TIMEOUT.value,
            }
            if self.client_connection:
                try:
                    await self.client_connection.send(json.dumps(error_msg))
                except Exception:
                    pass

    async def run(self) -> None:
        self._ensure_token()
        logger.info("Bridge starting on %s:%d (token: %s)", WS_HOST, WS_PORT, self.token[:8] + "...")
        async with serve(self._handle_connection, WS_HOST, WS_PORT) as server:
            logger.info("Bridge ready")
            await server.serve_forever()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s")
    server = BridgeServer()
    asyncio.run(server.run())
