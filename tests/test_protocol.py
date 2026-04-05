"""
tests/test_protocol.py — protocol.py 单元测试
"""

import pytest
from dataclasses import fields

from hotel_search.protocol import (
    BridgeState,
    ErrorCode,
    HelloMessage,
    ResultMessage,
    PongMessage,
    SearchHotelsRequest,
    GetHotelDetailRequest,
    PingMessage,
    HotelItem,
    SearchResult,
    WS_HOST,
    WS_PORT,
    TOKEN_FILE_PATH,
    PING_INTERVAL_SECONDS,
    PONG_TIMEOUT_SECONDS,
    MAX_MISSED_PONGS,
    SEARCH_TIMEOUT_SECONDS,
    EXTRACT_TIMEOUT_SECONDS,
    MIN_SEARCH_INTERVAL_SECONDS,
    DOM_READY_TIMEOUT_SECONDS,
    RECONNECT_INTERVALS,
    RECONNECT_MAX_INTERVAL,
)


# ---------------------------------------------------------------------------
# BridgeState 枚举
# ---------------------------------------------------------------------------

class TestBridgeState:
    def test_all_states_exist(self):
        states = {s.value for s in BridgeState}
        assert states == {"idle", "searching", "waiting_reconnect", "extracting", "done", "error"}

    def test_is_str_enum(self):
        assert isinstance(BridgeState.IDLE, str)
        assert BridgeState.IDLE == "idle"

    def test_state_sequence(self):
        """验证典型流程中涉及的状态都存在。"""
        flow = [
            BridgeState.IDLE,
            BridgeState.SEARCHING,
            BridgeState.WAITING_RECONNECT,
            BridgeState.EXTRACTING,
            BridgeState.DONE,
            BridgeState.ERROR,
        ]
        for s in flow:
            assert s in BridgeState

    def test_value_uniqueness(self):
        values = [s.value for s in BridgeState]
        assert len(values) == len(set(values))


# ---------------------------------------------------------------------------
# ErrorCode 枚举
# ---------------------------------------------------------------------------

class TestErrorCode:
    def test_all_codes_exist(self):
        expected = {
            "PAGE_NOT_READY",
            "DOM_PARSE_FAILED",
            "TIMEOUT",
            "TOKEN_MISMATCH",
            "NOT_CTRIP_PAGE",
            "BRIDGE_ERROR",
        }
        actual = {c.value for c in ErrorCode}
        assert actual == expected

    def test_is_str_enum(self):
        assert isinstance(ErrorCode.TIMEOUT, str)
        assert ErrorCode.TOKEN_MISMATCH == "TOKEN_MISMATCH"

    def test_value_uniqueness(self):
        values = [c.value for c in ErrorCode]
        assert len(values) == len(set(values))


# ---------------------------------------------------------------------------
# 常量合理性
# ---------------------------------------------------------------------------

class TestConstants:
    def test_ws_host_is_loopback(self):
        assert WS_HOST == "127.0.0.1"

    def test_ws_port_range(self):
        assert 1024 <= WS_PORT <= 65535

    def test_ws_port_value(self):
        assert WS_PORT == 9716

    def test_token_file_path_starts_with_tilde(self):
        assert TOKEN_FILE_PATH.startswith("~")

    def test_ping_interval_positive(self):
        assert PING_INTERVAL_SECONDS > 0

    def test_pong_timeout_positive(self):
        assert PONG_TIMEOUT_SECONDS > 0

    def test_max_missed_pongs_at_least_one(self):
        assert MAX_MISSED_PONGS >= 1

    def test_search_timeout_greater_than_extract(self):
        assert SEARCH_TIMEOUT_SECONDS >= EXTRACT_TIMEOUT_SECONDS

    def test_min_search_interval_reasonable(self):
        assert MIN_SEARCH_INTERVAL_SECONDS >= 1

    def test_dom_ready_timeout_positive(self):
        assert DOM_READY_TIMEOUT_SECONDS > 0

    def test_reconnect_intervals_ascending(self):
        for i in range(len(RECONNECT_INTERVALS) - 1):
            assert RECONNECT_INTERVALS[i] <= RECONNECT_INTERVALS[i + 1]

    def test_reconnect_max_interval_matches_last(self):
        assert RECONNECT_MAX_INTERVAL == RECONNECT_INTERVALS[-1]


# ---------------------------------------------------------------------------
# 消息 dataclass 默认值
# ---------------------------------------------------------------------------

class TestMessageDefaults:
    def test_hello_message_defaults(self):
        msg = HelloMessage()
        assert msg.type == "hello"
        assert msg.token == ""
        assert msg.page == ""

    def test_result_message_defaults(self):
        msg = ResultMessage()
        assert msg.type == "result"
        assert msg.status == "ok"
        assert msg.data is None
        assert msg.error == ""
        assert msg.code == ""
        assert msg.id == ""

    def test_pong_message_defaults(self):
        msg = PongMessage()
        assert msg.type == "pong"
        assert msg.ts == ""

    def test_search_hotels_request_defaults(self):
        req = SearchHotelsRequest()
        assert req.type == "search_hotels"
        assert req.city == ""
        assert req.checkin == ""
        assert req.checkout == ""
        assert req.keyword == ""
        assert req.id == ""

    def test_get_hotel_detail_request_defaults(self):
        req = GetHotelDetailRequest()
        assert req.type == "get_hotel_detail"
        assert req.hotel_id == ""
        assert req.id == ""

    def test_ping_message_defaults(self):
        msg = PingMessage()
        assert msg.type == "ping"
        assert msg.ts == ""

    def test_hotel_item_defaults(self):
        item = HotelItem()
        assert item.id == ""
        assert item.name == ""
        assert item.score == 0.0
        assert item.rating_count == 0
        assert item.price == 0
        assert item.tags == []

    def test_hotel_item_tags_not_shared(self):
        """验证 mutable default factory 不共享同一对象。"""
        a = HotelItem()
        b = HotelItem()
        a.tags.append("tag1")
        assert b.tags == []

    def test_search_result_defaults(self):
        result = SearchResult()
        assert result.total == 0
        assert result.hotels == []
        assert result.query == {}

    def test_search_result_hotels_not_shared(self):
        a = SearchResult()
        b = SearchResult()
        a.hotels.append("hotel")
        assert b.hotels == []


# ---------------------------------------------------------------------------
# dataclass 字段存在性检查
# ---------------------------------------------------------------------------

class TestDataclassFields:
    def _field_names(self, cls):
        return {f.name for f in fields(cls)}

    def test_hello_message_fields(self):
        assert self._field_names(HelloMessage) == {"type", "token", "page"}

    def test_result_message_fields(self):
        assert self._field_names(ResultMessage) == {"id", "type", "status", "data", "error", "code"}

    def test_search_hotels_request_fields(self):
        assert self._field_names(SearchHotelsRequest) == {"id", "type", "city", "checkin", "checkout", "keyword"}

    def test_hotel_item_fields(self):
        expected = {"id", "name", "score", "rating_count", "price", "original_price",
                    "address", "district", "tags", "source_url"}
        assert self._field_names(HotelItem) == expected
