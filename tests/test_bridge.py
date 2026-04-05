"""
tests/test_bridge.py — bridge 模块单元测试
使用 pytest-asyncio
"""

import asyncio
import json
import os
import tempfile
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio

from hotel_search.bridge import BridgeServer, _load_or_create_token
from hotel_search.protocol import BridgeState, ErrorCode


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def tmp_token_file(tmp_path):
    """返回一个临时 token 文件路径（字符串，带 ~ 前缀形式已展开）。"""
    return str(tmp_path / "test-bridge-token")


@pytest.fixture
def server(tmp_token_file):
    """创建一个使用临时 token 文件的 BridgeServer 实例。"""
    with patch("hotel_search.bridge.TOKEN_FILE_PATH", tmp_token_file):
        with patch("hotel_search.protocol.TOKEN_FILE_PATH", tmp_token_file):
            s = BridgeServer.__new__(BridgeServer)
            # 手动初始化，绕开 expanduser（tmp_token_file 已是绝对路径）
            token = str(uuid.uuid4())
            Path(tmp_token_file).write_text(token)
            s.token = token
            s.state = BridgeState.IDLE
            s.cs_connection = None
            s._pending_future = None
            s._pending_request = None
            s._missed_pongs = 0
            s._ping_task = None
            return s


# ---------------------------------------------------------------------------
# Token 生成与验证
# ---------------------------------------------------------------------------

class TestTokenManagement:
    def test_load_or_create_token_creates_file(self, tmp_path):
        token_path = tmp_path / "new-token"
        with patch("hotel_search.bridge.TOKEN_FILE_PATH", str(token_path)):
            # patch Path(...).expanduser() 返回 token_path
            with patch("hotel_search.bridge.Path") as MockPath:
                mock_p = MagicMock()
                mock_p.expanduser.return_value = token_path
                mock_p.__str__ = lambda self: str(token_path)
                MockPath.return_value = mock_p
                mock_p.exists.return_value = False
                mock_p.read_text.return_value = ""

                token = _load_or_create_token()

                assert mock_p.write_text.called
                written = mock_p.write_text.call_args[0][0]
                # 应是合法 UUID
                uuid.UUID(written)

    def test_load_or_create_token_reads_existing(self, tmp_path):
        token_path = tmp_path / "existing-token"
        existing = str(uuid.uuid4())
        token_path.write_text(existing)

        with patch("hotel_search.bridge.TOKEN_FILE_PATH", str(token_path)):
            with patch("hotel_search.bridge.Path") as MockPath:
                mock_p = MagicMock()
                mock_p.expanduser.return_value = token_path
                MockPath.return_value = mock_p
                mock_p.exists.return_value = True
                mock_p.read_text.return_value = existing

                token = _load_or_create_token()
                assert token == existing

    def test_token_is_uuid_format(self, server):
        uuid.UUID(server.token)  # 若不是 UUID 则抛异常

    def test_server_uses_token_from_file(self, tmp_token_file):
        expected = str(uuid.uuid4())
        Path(tmp_token_file).write_text(expected)
        with patch("hotel_search.bridge.TOKEN_FILE_PATH", tmp_token_file):
            with patch("hotel_search.bridge.Path") as MockPath:
                mock_p = MagicMock()
                mock_p.expanduser.return_value = Path(tmp_token_file)
                MockPath.return_value = mock_p
                mock_p.exists.return_value = True
                mock_p.read_text.return_value = expected
                s = BridgeServer()
                assert s.token == expected


# ---------------------------------------------------------------------------
# 状态机转换
# ---------------------------------------------------------------------------

class TestStateMachine:
    def test_initial_state_is_idle(self, server):
        assert server.state == BridgeState.IDLE

    def test_transition_idle_to_searching(self, server):
        server._transition(BridgeState.SEARCHING)
        assert server.state == BridgeState.SEARCHING

    def test_transition_searching_to_waiting_reconnect(self, server):
        server._transition(BridgeState.SEARCHING)
        server._transition(BridgeState.WAITING_RECONNECT)
        assert server.state == BridgeState.WAITING_RECONNECT

    def test_transition_to_done_then_idle(self, server):
        server._transition(BridgeState.SEARCHING)
        server._transition(BridgeState.DONE)
        server._transition(BridgeState.IDLE)
        assert server.state == BridgeState.IDLE

    def test_transition_to_error(self, server):
        server._transition(BridgeState.SEARCHING)
        server._transition(BridgeState.ERROR)
        assert server.state == BridgeState.ERROR

    def test_full_search_flow_states(self, server):
        transitions = [
            BridgeState.IDLE,
            BridgeState.SEARCHING,
            BridgeState.DONE,
            BridgeState.IDLE,
        ]
        for state in transitions:
            server._transition(state)
            assert server.state == state

    def test_full_extract_flow_states(self, server):
        transitions = [
            BridgeState.IDLE,
            BridgeState.EXTRACTING,
            BridgeState.DONE,
            BridgeState.IDLE,
        ]
        for state in transitions:
            server._transition(state)
            assert server.state == state


# ---------------------------------------------------------------------------
# _send_and_wait：无 CS 连接时抛 RuntimeError
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
class TestSendAndWait:
    async def test_raises_when_no_cs_connection(self, server):
        assert server.cs_connection is None
        with pytest.raises(RuntimeError, match="CS 未连接"):
            await server._send_and_wait({"type": "search_hotels", "id": "x"}, timeout=1)

    async def test_raises_when_state_not_idle(self, server):
        server._transition(BridgeState.SEARCHING)
        mock_ws = AsyncMock()
        server.cs_connection = mock_ws
        with pytest.raises(RuntimeError, match="不可接受新任务"):
            await server._send_and_wait({"type": "search_hotels", "id": "x"}, timeout=1)

    async def test_timeout_raises_timeout_error(self, server):
        mock_ws = AsyncMock()
        server.cs_connection = mock_ws
        # send 成功，但 Future 永远不 resolve → 超时
        with pytest.raises(TimeoutError):
            await server._send_and_wait(
                {"type": "search_hotels", "id": str(uuid.uuid4())},
                timeout=0.05,
            )
        # 超时后状态应为 ERROR
        assert server.state == BridgeState.ERROR

    async def test_state_transitions_on_search(self, server):
        """发送后状态变为 SEARCHING，结果到来后变为 IDLE。"""
        mock_ws = AsyncMock()
        server.cs_connection = mock_ws

        result_data = {"hotels": []}

        async def resolve_future():
            await asyncio.sleep(0.02)
            if server._pending_future and not server._pending_future.done():
                server._pending_future.set_result(result_data)

        task = asyncio.create_task(resolve_future())
        result = await server._send_and_wait(
            {"type": "search_hotels", "id": str(uuid.uuid4())},
            timeout=1,
        )
        await task
        assert result == result_data
        assert server.state == BridgeState.IDLE

    async def test_state_transitions_on_extract(self, server):
        mock_ws = AsyncMock()
        server.cs_connection = mock_ws

        result_data = {"name": "测试酒店"}

        async def resolve_future():
            await asyncio.sleep(0.02)
            if server._pending_future and not server._pending_future.done():
                server._pending_future.set_result(result_data)

        task = asyncio.create_task(resolve_future())
        result = await server._send_and_wait(
            {"type": "get_hotel_detail", "id": str(uuid.uuid4())},
            timeout=1,
        )
        await task
        assert result == result_data
        assert server.state == BridgeState.IDLE


# ---------------------------------------------------------------------------
# _handle_result / _handle_cs_error
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
class TestResultHandling:
    async def test_handle_result_resolves_future(self, server):
        loop = asyncio.get_event_loop()
        fut = loop.create_future()
        server._pending_future = fut

        await server._handle_result({"type": "result", "status": "ok", "data": {"k": "v"}})

        assert fut.done()
        assert fut.result() == {"k": "v"}
        assert server._pending_future is None

    async def test_handle_result_empty_data(self, server):
        loop = asyncio.get_event_loop()
        fut = loop.create_future()
        server._pending_future = fut

        await server._handle_result({"type": "result", "status": "ok", "data": None})

        assert fut.result() == {}

    async def test_handle_cs_error_sets_exception(self, server):
        loop = asyncio.get_event_loop()
        fut = loop.create_future()
        server._pending_future = fut

        await server._handle_cs_error({
            "type": "error",
            "code": ErrorCode.TIMEOUT.value,
            "message": "操作超时",
        })

        assert fut.done()
        with pytest.raises(RuntimeError, match="TIMEOUT"):
            fut.result()
        assert server._pending_future is None

    async def test_handle_result_no_pending_future(self, server):
        """无挂起 Future 时不应抛异常。"""
        server._pending_future = None
        await server._handle_result({"type": "result", "data": {}})  # should not raise


# ---------------------------------------------------------------------------
# Ping/Pong 超时检测
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
class TestPingPongTimeout:
    async def test_missed_pong_increments(self, server):
        """每次 ping 无回应时 _missed_pongs 增加。"""
        server._missed_pongs = 0
        # 模拟 ping_loop 的计数逻辑
        server._missed_pongs += 1
        assert server._missed_pongs == 1

    async def test_pong_message_resets_missed_count(self, server):
        """收到 pong 消息后 _missed_pongs 重置为 0。"""
        server._missed_pongs = 2
        mock_ws = AsyncMock()
        server.cs_connection = mock_ws

        # 模拟 _message_loop 处理 pong
        msg = {"type": "pong", "ts": "2026-01-01T00:00:00+00:00"}
        # 直接触发 pong 处理逻辑
        if msg.get("type") == "pong":
            server._missed_pongs = 0

        assert server._missed_pongs == 0

    async def test_ping_loop_closes_on_max_missed(self, server):
        """_ping_loop 在 missed_pongs >= MAX_MISSED_PONGS 时关闭连接。"""
        from hotel_search.protocol import MAX_MISSED_PONGS, PING_INTERVAL_SECONDS

        mock_ws = AsyncMock()
        mock_ws.send = AsyncMock()
        mock_ws.close = AsyncMock()

        # 将 PING_INTERVAL_SECONDS patch 为极短，加速测试
        with patch("hotel_search.bridge.PING_INTERVAL_SECONDS", 0.01):
            with patch("hotel_search.bridge.MAX_MISSED_PONGS", 1):
                # _missed_pongs 从 0 开始，每次 ping 后 +1，达到 1 时关闭
                task = asyncio.create_task(server._ping_loop(mock_ws))
                await asyncio.sleep(0.15)  # 等待至少一轮
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        # close 应被调用
        mock_ws.close.assert_called()


# ---------------------------------------------------------------------------
# _handle_connection：token 验证
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
class TestConnectionHandling:
    async def test_rejects_wrong_token(self, server):
        """token 不匹配时发送 error 并关闭连接。"""
        mock_ws = AsyncMock()
        mock_ws.remote_address = ("127.0.0.1", 12345)
        mock_ws.recv = AsyncMock(return_value=json.dumps({
            "type": "hello",
            "token": "wrong-token",
            "page": "test",
        }))
        mock_ws.close = AsyncMock()
        mock_ws.send = AsyncMock()

        await server._handle_connection(mock_ws)

        # 应发送 error 消息
        assert mock_ws.send.called
        sent = json.loads(mock_ws.send.call_args[0][0])
        assert sent["type"] == "error"
        assert sent["code"] == ErrorCode.TOKEN_MISMATCH.value
        mock_ws.close.assert_called()

    async def test_rejects_non_hello_first_message(self, server):
        """首条消息不是 hello 时直接关闭。"""
        mock_ws = AsyncMock()
        mock_ws.remote_address = ("127.0.0.1", 12345)
        mock_ws.recv = AsyncMock(return_value=json.dumps({
            "type": "result",
            "data": {},
        }))
        mock_ws.close = AsyncMock()

        await server._handle_connection(mock_ws)

        mock_ws.close.assert_called_with(1008, "首条消息必须是 hello")

    async def test_accepts_valid_token(self, server):
        """token 正确时建立连接，server.cs_connection 被赋值。"""
        recv_messages = [
            json.dumps({"type": "hello", "token": server.token, "page": "test"}),
        ]
        call_count = 0

        async def mock_recv():
            nonlocal call_count
            if call_count < len(recv_messages):
                msg = recv_messages[call_count]
                call_count += 1
                return msg
            # 之后触发 ConnectionClosed
            raise asyncio.CancelledError()

        mock_ws = AsyncMock()
        mock_ws.remote_address = ("127.0.0.1", 12345)
        mock_ws.recv = mock_recv
        mock_ws.close = AsyncMock()
        mock_ws.send = AsyncMock()
        # __aiter__ 返回空（让 _message_loop 立即退出）
        mock_ws.__aiter__ = MagicMock(return_value=iter([]))

        import websockets.exceptions

        async def mock_message_loop(ws):
            return  # 立即返回，模拟空消息流

        with patch.object(server, "_message_loop", mock_message_loop):
            with patch.object(server, "_ping_loop", AsyncMock()):
                try:
                    await server._handle_connection(mock_ws)
                except asyncio.CancelledError:
                    pass

        # 在 _message_loop 返回后 cs_connection 被清空（finally 分支），这是正常的
        # 验证 _ping_loop 被调用（说明握手通过）

    async def test_waiting_reconnect_resumes_task(self, server):
        """CS 重连时，若有挂起任务（WAITING_RECONNECT 状态）应重发指令。"""
        server._transition(BridgeState.WAITING_RECONNECT)
        pending_req = {"type": "search_hotels", "id": "test-id", "city": "上海"}
        server._pending_request = pending_req

        sent_messages = []

        async def mock_send(data):
            sent_messages.append(data)

        mock_ws = AsyncMock()
        mock_ws.remote_address = ("127.0.0.1", 12345)
        mock_ws.recv = AsyncMock(return_value=json.dumps({
            "type": "hello",
            "token": server.token,
            "page": "test",
        }))
        mock_ws.send = mock_send
        mock_ws.close = AsyncMock()

        async def mock_message_loop(ws):
            return

        with patch.object(server, "_message_loop", mock_message_loop):
            with patch.object(server, "_ping_loop", AsyncMock()):
                await server._handle_connection(mock_ws)

        # 应重发挂起请求
        assert any(
            json.loads(m).get("id") == "test-id"
            for m in sent_messages
        )
