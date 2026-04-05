# hotel-search-bridge

通过 Chrome 插件桥接携程酒店搜索，返回结构化 JSON 结果。依赖用户已登录的 Chrome 浏览器，无需额外 API Key。

## 触发条件

用户提到：搜索酒店、找酒店、查酒店价格、酒店性价比、推荐酒店、携程酒店、订酒店。

## 前置条件

### 1. Bridge 服务必须运行

```bash
cd ~/projects/hotel-search-bridge
uv run python -m hotel_search.bridge > /tmp/bridge.log 2>&1 &
```

检查状态：
```bash
uv run python -m hotel_search.cli ping
# 返回 {"status": "ok", "bridge": "ws://127.0.0.1:9716"} 表示正常
```

### 2. Chrome 插件必须加载且页面打开

- Chrome 必须以远程调试模式启动（`--remote-debugging-port=9222`）
- 插件目录：`~/projects/hotel-search-bridge/extension/`
- 用户必须在 Chrome 中打开一个携程酒店页面（任意 URL 即可，如 `https://hotels.ctrip.com`）
- 插件只在 `hotels.ctrip.com` 域名下激活

### 3. 检查连接

```bash
# 检查 bridge 是否运行
lsof -i :9716 2>/dev/null | grep LISTEN

# 检查 Chrome 插件是否连接
lsof -i :9716 2>/dev/null | grep ESTABLISHED
```

## 使用方式

### 搜索酒店

```bash
cd ~/projects/hotel-search-bridge
uv run python -m hotel_search.cli search \
  --city "城市名" \
  --checkin "YYYY-MM-DD" \
  --checkout "YYYY-MM-DD" \
  [--keyword "关键词"] \
  [--limit N]
```

**参数说明：**
- `--city`（必填）：城市名称，如"广州"、"三亚"
- `--checkin`（必填）：入住日期
- `--checkout`（必填）：退房日期
- `--keyword`（可选）：关键词筛选，如"珠江新城"、"银滩"、"海边"
- `--limit`（可选）：最多返回条数，默认全部
- `--output json`（可选）：输出格式，目前仅支持 json

**城市ID映射（精确搜索）：**
北京、上海、广州、深圳、成都、杭州、西安、三亚、大理、丽江、桂林、海口、珠海、厦门、昆明、贵阳、青岛、黄山、洛阳、苏州、扬州、绍兴、九江、武夷山、张家界、西双版纳、万宁等。

无城市ID的城市会自动退到 keyword 搜索（结果可能不够精确）。

### 获取酒店详情

```bash
uv run python -m hotel_search.cli detail --hotel-id "酒店ID"
```

酒店ID可从搜索结果的 `id` 字段获取。

## 输出格式

搜索返回 JSON：
```json
{
  "query": {
    "city": "广州",
    "checkin": "2026-04-15",
    "checkout": "2026-04-17",
    "keyword": "珠江新城"
  },
  "total": 13,
  "hotels": [
    {
      "id": "122218424",
      "name": "枫维叶·云舍高空泳池度假酒店",
      "score": 4.7,
      "rating_count": 957,
      "price": 414,
      "original_price": 638,
      "address": "景洪 · 近告庄西双景 · 景洪市大金塔寺查看地图",
      "district": "",
      "tags": [],
      "source_url": "https://hotels.ctrip.com/hotels/122218424.html"
    }
  ]
}
```

**字段说明：**
- `id`：携程酒店ID
- `name`：酒店名称
- `score`：评分（0-5）
- `rating_count`：评价数量
- `price`：当前价格（元）
- `original_price`：原价（元），0 表示无原价
- `address`：位置信息
- `source_url`：携程酒店详情页链接

## 性价比分析建议

当用户要求找"性价比最高"的酒店时，建议按以下维度分析：

1. **评分/价格比**：score / price，越高越好
2. **折扣力度**：(original_price - price) / original_price，越大越好
3. **评价数量**：rating_count 越高，数据越可靠
4. **综合排序**：按 score/price 降序，取前5

## 错误处理

- `NO_CS_CONNECTION`：Chrome 插件未连接，提醒用户打开携程酒店页面
- `DOM_PARSE_FAILED`：页面未加载完成或无搜索结果
- `TIMEOUT`：搜索超时（60秒），可能需要重试
- `PARSE_ERROR`：消息格式错误，检查 content.js 是否最新

## 注意事项

- 搜索频率不要太高，每次间隔至少 30 秒，避免被携程风控
- 每次搜索会触发浏览器页面跳转，可能影响用户正在浏览的页面
- 插件更新后需要用户手动刷新 Chrome 扩展
- 原始价格（original_price）低于 10 元的视为异常值，已自动过滤
- city ID 为精确映射，keyword 为模糊搜索；优先使用有 city ID 的城市

## 项目结构

```
~/projects/hotel-search-bridge/
├── extension/          # Chrome 扩展
│   ├── manifest.json
│   ├── content.js      # DOM 解析 + WebSocket 通信
│   └── injector.js     # MAIN world 注入
├── src/hotel_search/
│   ├── bridge.py       # WebSocket 服务端
│   └── cli.py          # 命令行工具
├── data/
│   └── city_mapping.json
├── skill/
│   └── SKILL.md        # 本文档
└── pyproject.toml
```
