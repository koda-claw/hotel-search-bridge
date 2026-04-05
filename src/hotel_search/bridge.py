"""
hotel-search-bridge — WebSocket Bridge Server
状态机: IDLE → SEARCHING → WAITING_RECONNECT → EXTRACTING → DONE → IDLE
"""

import asyncio
import json
import logging
import os
import uuid
from asyncio import Future
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import websockets
from websockets.asyncio.server import ServerConnection, serve

from hotel_search.protocol import (
    BridgeState,
    ErrorCode,
    GetHotelDetailRequest,
    HelloMessage,
    PingMessage,
    ResultMessage,
    SearchHotelsRequest,
    WS_HOST,
    WS_PORT,
    TOKEN_FILE_PATH,
    PING_INTERVAL_SECONDS,
    MAX_MISSED_PONGS,
    SEARCH_TIMEOUT_SECONDS,
    EXTRACT_TIMEOUT_SECONDS,
)

logger = logging.getLogger(__name__)


def _load_or_create_token() -> str:
    """从 TOKEN_FILE_PATH 加载 token，不存在则生成并写入。"""
    token_path = Path(TOKEN_FILE_PATH).expanduser()
    if token_path.exists():
        token = token_path.read_text().strip()
        if token:
            return token
    token = str(uuid.uuid4())
    token_path.write_text(token)
    logger.info("生成新 token 并写入 %s", token_path)
    return token


class BridgeServer:
    """WebSocket Bridge 服务器，包含状态机和健康检查。"""

    def __init__(self) -> None:
        self.token: str = _load_or_create_token()
        self.state: BridgeState = BridgeState.IDLE
        self.cs_connection: Optional[ServerConnection] = None

        # 当前任务信息
        self._pending_future: Optional[Future] = None
        self._pending_request: Optional[dict] = None

        # Ping/Pong 健康检查
        self._missed_pongs: int = 0
        self._ping_task: Optional[asyncio.Task] = None

    # ------------------------------------------------------------------
    # 状态转换
    # ------------------------------------------------------------------

    def _transition(self, new_state: BridgeState) -> None:
        logger.info("状态转换: %s → %s", self.state.value, new_state.value)
        self.state = new_state

    # ------------------------------------------------------------------
    # 对外接口：由 CLI 调用
    # ------------------------------------------------------------------

    async def search_hotels(
        self,
        city: str,
        checkin: str,
        checkout: str,
        keyword: str = "",
        timeout: float = SEARCH_TIMEOUT_SECONDS,
    ) -> dict:
        """发送搜索请求，等待结果，返回 result.data。"""
        req = SearchHotelsRequest(
            id=str(uuid.uuid4()),
            city=city,
            checkin=checkin,
            checkout=checkout,
            keyword=keyword,
        )
        return await self._send_and_wait(asdict(req), timeout)

    async def get_hotel_detail(
        self,
        hotel_id: str,
        timeout: float = EXTRACT_TIMEOUT_SECONDS,
    ) -> dict:
        """发送详情请求，等待结果，返回 result.data。"""
        req = GetHotelDetailRequest(
            id=str(uuid.uuid4()),
            hotel_id=hotel_id,
        )
        return await self._send_and_wait(asdict(req), timeout)

    async def ping_check(self) -> bool:
        """单次 ping 验证（供 CLI 探活用）。返回 True 表示 bridge 在线。"""
        if self.cs_connection is None:
            return False
        try:
            await asyncio.wait_for(self.cs_connection.ping(), timeout=5)
            return True
        except Exception:
            return False

    # ------------------------------------------------------------------
    # 内部：发送指令并等待 result
    # ------------------------------------------------------------------

    async def _send_and_wait(self, payload: dict, timeout: float) -> dict:
        if self.cs_connection is None:
            raise RuntimeError("CS 未连接")
        if self.state not in (BridgeState.IDLE,):
            raise RuntimeError(f"Bridge 当前状态 {self.state.value} 不可接受新任务")

        loop = asyncio.get_event_loop()
        fut: Future = loop.create_future()
        self._pending_future = fut
        self._pending_request = payload

        msg_type = payload.get("type", "")
        if msg_type == "search_hotels":
            self._transition(BridgeState.SEARCHING)
        else:
            self._transition(BridgeState.EXTRACTING)

        await self.cs_connection.send(json.dumps(payload))

        try:
            result = await asyncio.wait_for(fut, timeout=timeout)
            self._transition(BridgeState.DONE)
            self._transition(BridgeState.IDLE)
            return result
        except asyncio.TimeoutError:
            self._transition(BridgeState.ERROR)
            self._pending_future = None
            self._pending_request = None
            raise TimeoutError(f"等待 CS 响应超时（{timeout}s）")

    # ------------------------------------------------------------------
    # WebSocket 连接处理
    # ------------------------------------------------------------------

    async def _handle_connection(self, ws: ServerConnection) -> None:
        """处理每个 CS WebSocket 连接。"""
        logger.info("新连接: %s", ws.remote_address)
        try:
            # 等待 hello 消息
            raw = await asyncio.wait_for(ws.recv(), timeout=10)
            msg = json.loads(raw)
            if msg.get("type") != "hello":
                await ws.close(1008, "首条消息必须是 hello")
                return
            if msg.get("token") != self.token:
                logger.warning("token 不匹配，拒绝连接")
                await ws.send(json.dumps({
                    "type": "error",
                    "code": ErrorCode.TOKEN_MISMATCH.value,
                    "message": "token 不匹配",
                }))
                await ws.close(1008, "TOKEN_MISMATCH")
                return

            logger.info("CS 已验证连接，页面: %s", msg.get("page", ""))
            self.cs_connection = ws

            # 若之前有 WAITING_RECONNECT 的挂起任务，重发指令
            if (
                self.state == BridgeState.WAITING_RECONNECT
                and self._pending_request is not None
            ):
                logger.info("CS 重连，恢复挂起任务")
                await ws.send(json.dumps(self._pending_request))

            # 启动 ping 任务
            self._missed_pongs = 0
            self._ping_task = asyncio.create_task(self._ping_loop(ws))

            # 消息循环
            await self._message_loop(ws)

        except asyncio.TimeoutError:
            logger.warning("等待 hello 超时")
        except websockets.exceptions.ConnectionClosed as exc:
            logger.info("连接关闭: %s", exc)
        finally:
            if self.cs_connection is ws:
                self.cs_connection = None
                if self._ping_task:
                    self._ping_task.cancel()
                # 若有挂起任务则进入等待重连
                if self._pending_future and not self._pending_future.done():
                    self._transition(BridgeState.WAITING_RECONNECT)

    async def _message_loop(self, ws: ServerConnection) -> None:
        async for raw in ws:
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                logger.warning("无效 JSON: %s", raw)
                continue

            msg_type = msg.get("type")
            if msg_type == "pong":
                self._missed_pongs = 0
            elif msg_type == "result":
                await self._handle_result(msg)
            elif msg_type == "error":
                await self._handle_cs_error(msg)
            else:
                logger.debug("忽略未知消息类型: %s", msg_type)

    async def _handle_result(self, msg: dict) -> None:
        if self._pending_future and not self._pending_future.done():
            self._pending_future.set_result(msg.get("data") or {})
            self._pending_future = None
            self._pending_request = None

    async def _handle_cs_error(self, msg: dict) -> None:
        logger.error("CS 返回错误: code=%s msg=%s", msg.get("code"), msg.get("message"))
        if self._pending_future and not self._pending_future.done():
            self._pending_future.set_exception(
                RuntimeError(f"CS error {msg.get('code')}: {msg.get('message')}")
            )
            self._pending_future = None
            self._pending_request = None

    # ------------------------------------------------------------------
    # Ping/Pong 健康检查
    # ------------------------------------------------------------------

    async def _ping_loop(self, ws: ServerConnection) -> None:
        while True:
            await asyncio.sleep(PING_INTERVAL_SECONDS)
            ts = datetime.now(timezone.utc).isoformat()
            ping_msg = PingMessage(ts=ts)
            try:
                await ws.send(json.dumps(asdict(ping_msg)))
                # 等待 pong（通过 _message_loop 重置 _missed_pongs）
                await asyncio.sleep(PING_INTERVAL_SECONDS * 0.1)  # 宽松窗口
                # 检查是否有 pong 回来（由 _message_loop 中 pong 处理重置）
                # 这里采用计数法：每发一次 ping 若没收到 pong 则 missed+1
                self._missed_pongs += 1
                if self._missed_pongs >= MAX_MISSED_PONGS:
                    logger.warning("CS 失活（连续 %d 次无 pong）", self._missed_pongs)
                    await ws.close(1001, "ping timeout")
                    return
            except Exception as exc:
                logger.warning("ping 失败: %s", exc)
                return

    # ------------------------------------------------------------------
    # 启动服务器
    # ------------------------------------------------------------------

    async def run(self) -> None:
        logger.info("Bridge 启动，监听 %s:%d", WS_HOST, WS_PORT)
        async with serve(self._handle_connection, WS_HOST, WS_PORT) as server:
            logger.info("Bridge 就绪，token=%s", self.token)
            await server.serve_forever()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    server = BridgeServer()
    asyncio.run(server.run())


if __name__ == "__main__":
    main()
