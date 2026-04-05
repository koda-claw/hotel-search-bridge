"""
hotel-search-bridge 协议定义
v1.1 — Chrome Extension ↔ Python Bridge 通信协议

本文件是 WebSocket 消息格式的唯一真相来源（Single Source of Truth）。
Chrome 插件和 Python Bridge 的实现都必须严格遵循此定义。
"""

from enum import Enum
from typing import Optional
from dataclasses import dataclass, field


# ============================================================
# 1. 消息方向
# ============================================================
# CS → Bridge（上行）: hello, result, error, pong
# Bridge → CS（下行）: search_hotels, get_hotel_detail, ping

# ============================================================
# 2. Bridge 状态机
# ============================================================

class BridgeState(str, Enum):
    IDLE = "idle"
    SEARCHING = "searching"
    WAITING_RECONNECT = "waiting_reconnect"
    EXTRACTING = "extracting"
    DONE = "done"
    ERROR = "error"


# ============================================================
# 3. CS → Bridge（上行消息）
# ============================================================

@dataclass
class HelloMessage:
    """CS注入后立即发送"""
    type: str = "hello"
    token: str = ""
    page: str = ""


@dataclass
class ResultMessage:
    """任务结果"""
    id: str = ""
    type: str = "result"
    status: str = "ok"
    data: Optional[dict] = None
    error: str = ""
    code: str = ""


@dataclass
class PongMessage:
    """健康检查响应"""
    type: str = "pong"
    ts: str = ""


# ============================================================
# 4. Bridge → CS（下行消息）
# ============================================================

@dataclass
class SearchHotelsRequest:
    """搜索酒店列表"""
    id: str = ""
    type: str = "search_hotels"
    city: str = ""
    checkin: str = ""
    checkout: str = ""
    keyword: str = ""


@dataclass
class GetHotelDetailRequest:
    """获取酒店详情"""
    id: str = ""
    type: str = "get_hotel_detail"
    hotel_id: str = ""


@dataclass
class PingMessage:
    """健康检查请求"""
    type: str = "ping"
    ts: str = ""


# ============================================================
# 5. 搜索结果数据格式
# ============================================================

@dataclass
class HotelItem:
    """单个酒店数据"""
    id: str = ""
    name: str = ""
    score: float = 0.0
    rating_count: int = 0
    price: int = 0
    original_price: int = 0
    address: str = ""
    district: str = ""
    tags: list = field(default_factory=list)
    source_url: str = ""


@dataclass
class SearchResult:
    """搜索结果"""
    query: dict = field(default_factory=dict)
    total: int = 0
    hotels: list = field(default_factory=list)


# ============================================================
# 6. 错误码定义
# ============================================================

class ErrorCode(str, Enum):
    PAGE_NOT_READY = "PAGE_NOT_READY"
    DOM_PARSE_FAILED = "DOM_PARSE_FAILED"
    TIMEOUT = "TIMEOUT"
    TOKEN_MISMATCH = "TOKEN_MISMATCH"
    NOT_CTRIP_PAGE = "NOT_CTRIP_PAGE"
    BRIDGE_ERROR = "BRIDGE_ERROR"


# ============================================================
# 7. 常量
# ============================================================

WS_HOST = "127.0.0.1"
WS_PORT = 9716
TOKEN_FILE_PATH = "~/.hotel-bridge-token"

PING_INTERVAL_SECONDS = 30
PONG_TIMEOUT_SECONDS = 2
MAX_MISSED_PONGS = 2

RECONNECT_INTERVALS = [1, 2, 4, 8, 16, 30]
RECONNECT_MAX_INTERVAL = 30

SEARCH_TIMEOUT_SECONDS = 60
EXTRACT_TIMEOUT_SECONDS = 30

MIN_SEARCH_INTERVAL_SECONDS = 30
DOM_READY_TIMEOUT_SECONDS = 10
