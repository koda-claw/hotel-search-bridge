/**
 * background.js — Service Worker
 */
const FIXED_TOKEN = '51bfbed7-4c8e-48c8-9fec-585a8dffd125';

chrome.runtime.onInstalled.addListener((details) => {
  if (details.reason === 'install' || details.reason === 'update') {
    chrome.storage.local.set({ token: FIXED_TOKEN }, () => {
      console.log('[hotel-search-bridge] Token saved');
    });
  }
});

chrome.runtime.onMessage.addListener((request, sender, sendResponse) => {
  if (request && request.type === 'getToken') {
    chrome.storage.local.get('token', (result) => {
      sendResponse({ token: result.token || FIXED_TOKEN });
    });
    return true;
  }
});
