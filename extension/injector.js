/**
 * injector.js — MAIN world 注入器
 * 
 * 此文件运行在 ISOLATED world（由 manifest content_scripts 注入）
 * 职责：把 hook 代码注入到 MAIN world
 * 
 * 为什么需要 MAIN world：
 * MV3 content script 默认运行在 ISOLATED world，
 * 直接覆盖 window.fetch 只覆盖一个对页面无效的副本。
 * 必须通过 <script> 标签注入到 MAIN world 才能真正 hook 页面的请求。
 */

(function() {
  'use strict';

  // MAIN world 中要注入的代码
  const mainWorldCode = `
    // === fetch hook 框架（Phase 2 填充逻辑） ===
    (function() {
      const originalFetch = window.fetch;
      window.fetch = function(...args) {
        console.log('[hotel-bridge] fetch intercepted:', args[0]?.url || args[0], args[1]?.method);
        return originalFetch.apply(this, args);
      };
    })();

    // === XMLHttpRequest hook 框架（Phase 2 填充逻辑） ===
    (function() {
      const originalOpen = XMLHttpRequest.prototype.open;
      const originalSend = XMLHttpRequest.prototype.send;
      XMLHttpRequest.prototype.open = function(method, url, ...rest) {
        this._hbMethod = method;
        this._hbUrl = url;
        console.log('[hotel-bridge] XHR open:', method, url);
        return originalOpen.call(this, method, url, ...rest);
      };
      XMLHttpRequest.prototype.send = function(body) {
        console.log('[hotel-bridge] XHR send:', this._hbMethod, this._hbUrl);
        return originalSend.call(this, body);
      };
    })();

    // 通知 content.js hook 已安装
    window.dispatchEvent(new CustomEvent('hotel-search-bridge:hooks-installed'));
  `;

  // 创建 script 标签注入到 MAIN world
  const script = document.createElement('script');
  script.textContent = mainWorldCode;
  (document.head || document.documentElement).appendChild(script);
  script.remove(); // 注入后立即移除 script 标签，代码已执行
})();
