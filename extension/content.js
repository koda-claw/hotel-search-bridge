/**
 * content.js — 主逻辑
 * 
 * 运行在 ISOLATED world（由 manifest content_scripts 注入）
 * 职责：WebSocket通信、DOM解析、状态管理
 */

(function() {
  'use strict';

  // === 配置 ===
  const WS_URL = 'ws://127.0.0.1:9716';
const CITY_MAPPING = {
  "北京":"1","上海":"2","天津":"3","绍兴":"22","黄山":"23","九江":"24","厦门":"25","武夷山":"26",
  "张家界":"27","成都":"28","深圳":"30","珠海":"31","广州":"32","桂林":"33","昆明":"34","西双版纳":"35",
  "大理":"36","丽江":"56","贵阳":"38","海口":"42","三亚":"43","文山":"44","万宁":"45","洛阳":"350",
  "南京":"17","杭州":"15","苏州":"14","扬州":"15","青岛":"208","西安":"18"
};
  const RECONNECT_INTERVALS = [1000, 2000, 4000, 8000, 16000, 30000];
  const MAX_RECONNECT_INTERVAL = 30000;
  const DOM_READY_TIMEOUT = 10000;

  // === 状态 ===
  let ws = null;
  let reconnectAttempt = 0;
  let pendingTask = null;   // { id, type, payload }
  let localState = null;   // 'idle' | 'waiting_reconnect' | 'extracting'
  let lastRequestId = null;
  let lastPayload = null;
  let token = '';
  let domObserver = null;

  // === Token 获取 ===
  function getToken() {
    return new Promise((resolve) => {
      if (token) return resolve(token);
      // 先尝试 sendMessage
      try {
        chrome.runtime.sendMessage({ type: 'getToken' }, (response) => {
          if (response && response.token) {
            token = response.token;
            resolve(token);
          } else {
            // sendMessage 失败，直接读 storage.local
            chrome.storage.local.get('token', (result) => {
              token = result.token || '';
              resolve(token);
            });
          }
        });
      } catch (e) {
        chrome.storage.local.get('token', (result) => {
          token = result.token || '';
          resolve(token);
        });
      }
    });
  }

  // === WebSocket 管理 ===
  function connect() {
    if (ws && ws.readyState === WebSocket.OPEN) return;
    if (ws && ws.readyState === WebSocket.CONNECTING) return;

    getToken().then(t => {
      ws = new WebSocket(WS_URL);

      ws.onopen = function() {
        console.log('[hotel-bridge] WebSocket connected');
        reconnectAttempt = 0;
        sendHello();
      };

      ws.onmessage = function(event) {
        try {
          const msg = JSON.parse(event.data);
          handleDownstreamMessage(msg);
        } catch (e) {
          console.error('[hotel-bridge] Failed to parse message:', e);
          sendError('PARSE_ERROR', 'Failed to parse message: ' + e.message);
        }
      };

      ws.onclose = function(event) {
        console.log('[hotel-bridge] WebSocket closed:', event.code, event.reason);
        ws = null;
        // 如果有未完成任务，标记为等待重连
        if (pendingTask && localState === 'extracting') {
          localState = 'waiting_reconnect';
          console.log('[hotel-bridge] Task pending, state -> waiting_reconnect');
        }
        scheduleReconnect();
      };

      ws.onerror = function(error) {
        console.error('[hotel-bridge] WebSocket error');
      };
    });
  }

  function sendHello() {
    send({
      type: 'hello',
      token: token,
      page: window.location.href
    });
  }

  function send(msg) {
    if (!ws || ws.readyState !== WebSocket.OPEN) {
      console.warn('[hotel-bridge] Cannot send, WebSocket not connected');
      return;
    }
    ws.send(JSON.stringify(msg));
  }

  function scheduleReconnect() {
    if (!pendingTask && localState !== 'waiting_reconnect') {
      console.log('[hotel-bridge] No pending task, skipping reconnect');
      localState = 'idle';
      return;
    }
    const delay = RECONNECT_INTERVALS[Math.min(reconnectAttempt, RECONNECT_INTERVALS.length - 1)];
    reconnectAttempt++;
    console.log('[hotel-bridge] Reconnecting in ' + delay + 'ms (attempt ' + reconnectAttempt + ')');
    setTimeout(connect, delay);
  }

  // === 下行消息处理 ===
  function handleDownstreamMessage(msg) {
    switch (msg.type) {
      case 'ping':
        send({ type: 'pong', ts: new Date().toISOString() });
        break;
      case 'search_hotels':
        handleSearchHotels(msg);
        break;
      case 'get_hotel_detail':
        handleGetHotelDetail(msg);
        break;
      default:
        console.warn('[hotel-bridge] Unknown message type:', msg.type);
    }
  }

  // === 搜索酒店 ===
  function handleSearchHotels(msg) {
    if (msg.id) lastRequestId = msg.id;
    lastPayload = msg;

    // 保存任务
    pendingTask = { id: msg.id, type: 'search_hotels', payload: msg };

    // 构造搜索URL
    const city = msg.payload.city || '';
    const checkin = msg.payload.checkin || '';
    const checkout = msg.payload.checkout || '';
    const keyword = msg.payload.keyword || '';
    const searchQuery = keyword ? (city + ' ' + keyword) : city;
    const targetUrl = 'https://hotels.ctrip.com/hotels/list?checkin=' + checkin + '&checkout=' + checkout;
    const fullUrl = searchQuery ? targetUrl + '&keyword=' + encodeURIComponent(searchQuery) : targetUrl;

    // 检查是否已经在目标页面上（避免重连后无限循环跳转）
    // 任何 /hotels/list 页面都算已到达搜索结果页
    if (window.location.href.includes('/hotels/list')) {
      console.log('[hotel-bridge] Already on search page, skipping navigation. Waiting for page load...');
      localState = 'extracting';
      // 等待页面完全加载后再开始提取（新页面可能还在渲染）
      if (document.readyState === 'complete') {
        // 页面已加载完，等1秒让动态内容渲染
        setTimeout(() => waitForDomAndExtract(), 1000);
      } else {
        window.addEventListener('load', () => {
          setTimeout(() => waitForDomAndExtract(), 1000);
        });
      }
      return;
    }

    // 需要跳转到搜索页
    localState = 'searching';
    console.log('[hotel-bridge] Navigating to:', fullUrl);
    window.location.href = fullUrl;
  }

  // === 酒店详情 ===
  function handleGetHotelDetail(msg) {
    if (msg.id) lastRequestId = msg.id;
    lastPayload = msg;

    pendingTask = { id: msg.id, type: 'get_hotel_detail', payload: msg };
    localState = 'searching';

    const hotelId = msg.payload.hotel_id || '';
    const url = 'https://hotels.ctrip.com/hotels/' + hotelId + '.html';
    console.log('[hotel-bridge] Navigating to hotel detail:', url);
    window.location.href = url;
  }

  // === DOM 解析 ===
  function extractHotelData() {
    console.log('[hotel-bridge] Starting DOM extraction...');

    // 携程2026年实际DOM结构：
    // 容器: .hotel-list > .list-item > .hotel-card
    // 酒店ID: .hotel-card id属性
    // 名称: .hotelName
    // 评分: .comment-score .score
    // 评价数: .comment-num
    // 当前价格: .price-line .sale
    // 原价: .price-line .delete
    // 位置: .hotel-position
    // 房型: .room-name
    const cards = document.querySelectorAll('.hotel-list .list-item .hotel-card');

    if (!cards || cards.length === 0) {
      sendError('DOM_PARSE_FAILED', 'No hotel cards found on page');
      return;
    }

    console.log('[hotel-bridge] Found ' + cards.length + ' hotel cards');

    const hotels = [];
    cards.forEach(card => {
      const id = card.id || '';
      const nameEl = card.querySelector('.hotelName');
      const scoreEl = card.querySelector('.comment-score .score');
      const ratingEl = card.querySelector('.comment-num');
      const salePriceEl = card.querySelector('.price-line .sale');
      const origPriceEl = card.querySelector('.price-line .delete');
      const positionEl = card.querySelector('.hotel-position');
      const roomEl = card.querySelector('.room-name');

      // 提取评分
      let score = 0;
      if (scoreEl) {
        score = parseFloat(scoreEl.textContent.trim());
      }

      // 提取评价数 ("1,050条点评" -> 1050)
      let ratingCount = 0;
      if (ratingEl) {
        const match = ratingEl.textContent.match(/([\d,]+)\s*条/);
        if (match) ratingCount = parseInt(match[1].replace(/,/g, ''));
      }

      // 提取价格 ("¥220" -> 220)
      let price = 0;
      if (salePriceEl) {
        const match = salePriceEl.textContent.match(/\d+/);
        if (match) price = parseInt(match[0]);
      }

      let originalPrice = 0;
      if (origPriceEl) {
        const match = origPriceEl.textContent.match(/\d+/);
        if (match) {
          const val = parseInt(match[0]);
          // 只接受合理的价格（>= 10）
          if (val >= 10) originalPrice = val;
        }
      }

      const hotel = {
        id: id,
        name: nameEl ? nameEl.textContent.trim() : '',
        score: score,
        rating_count: ratingCount,
        price: price,
        original_price: originalPrice,
        address: positionEl ? positionEl.textContent.trim() : '',
        district: '',
        tags: [],
        source_url: 'https://hotels.ctrip.com/hotels/' + id + '.html'
      };

      if (hotel.name && hotel.id) {
        hotels.push(hotel);
      }
    });

    console.log('[hotel-bridge] Extracted ' + hotels.length + ' hotels');

    const result = {
      id: lastRequestId || '',
      type: 'result',
      status: 'ok',
      data: {
        query: lastPayload ? lastPayload.payload : {},
        total: hotels.length,
        hotels: hotels
      }
    };

    send(result);
    pendingTask = null;
    lastRequestId = null;
    lastPayload = null;
    localState = 'idle';
  }

  // === 等待 DOM 就绪 ===
  function waitForDomAndExtract() {
    localState = 'extracting';
    cleanupDomObserver();

    let elapsed = 0;
    const checkInterval = 500;
    const timer = setInterval(() => {
      elapsed += checkInterval;
      // 检查是否有酒店列表DOM
      const cards = document.querySelectorAll('.hotel_item, .hotel-list-item, [id^="hotel"]');
      if (cards.length > 0) {
        clearInterval(timer);
        extractHotelData();
      } else if (elapsed >= DOM_READY_TIMEOUT) {
        clearInterval(timer);
        console.warn('[hotel-bridge] DOM ready timeout after ' + DOM_READY_TIMEOUT + 'ms');
        sendError('DOM_PARSE_FAILED', 'Timeout waiting for hotel list DOM (' + DOM_READY_TIMEOUT + 'ms)');
        pendingTask = null;
        localState = 'idle';
      }
    }, checkInterval);
  }

  // === MutationObserver（备用） ===
  function setupDomObserver() {
    cleanupDomObserver();
    domObserver = new MutationObserver(() => {
      if (document.querySelector('.hotel_item, .hotel-list-item, [id^="hotel"]')) {
        cleanupDomObserver();
        clearTimeout(domObserverTimer);
        extractHotelData();
      }
    });
    domObserver.observe(document.body, { childList: true, subtree: true });
    domObserverTimer = setTimeout(() => {
      cleanupDomObserver();
      sendError('DOM_PARSE_FAILED', 'MutationObserver timeout');
    }, DOM_READY_TIMEOUT);
  }

  let domObserverTimer = null;
  function cleanupDomObserver() {
    if (domObserver) {
      domObserver.disconnect();
      domObserver = null;
    }
    if (domObserverTimer) {
      clearTimeout(domObserverTimer);
      domObserverTimer = null;
    }
  }

  // === 错误处理 ===
  function sendError(code, message) {
    send({
      id: lastRequestId || '',
      type: 'error',
      code: code,
      error: message,
      message: message
    });
    pendingTask = null;
    lastRequestId = null;
    lastPayload = null;
    localState = 'idle';
  }

  // === 恢复任务（重连后） ===
  function resumePendingTask() {
    if (!pendingTask) return;

    console.log('[hotel-bridge] Resuming pending task:', pendingTask.type);

    if (pendingTask.type === 'search_hotels') {
      // 搜索任务：等DOM出现后提取
      waitForDomAndExtract();
    } else if (pendingTask.type === 'get_hotel_detail') {
      // 详情任务：等页面加载后提取
      setTimeout(() => {
        extractHotelData();
      }, 2000);
    }
  }

  // === 初始化 ===
  function init() {
    // 监听 injector.js 的 hook 安装通知
    window.addEventListener('hotel-search-bridge:hooks-installed', () => {
      console.log('[hotel-bridge] Hooks installed in MAIN world');
    });

    // 如果页面已经加载完成（SPA内翻页），直接提取
    if (document.readyState === 'complete' || document.readyState === 'interactive') {
      if (document.querySelector('.hotel_item, .hotel-list-item, [id^="hotel"]')) {
        // 已有酒店列表DOM，直接提取
        if (localState === 'waiting_reconnect') {
          resumePendingTask();
        }
      }
    }

    connect();
  }

  // document_start 时立即执行
  init();
})();
