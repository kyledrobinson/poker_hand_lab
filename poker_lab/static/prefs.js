'use strict';
// Remembered selections: one localStorage entry, `phl-prefs`, holding a JSON object. Private mode or a
// full disk must never break the page, so every access is wrapped and falls back to the default.
(function () {
  const KEY = 'phl-prefs';
  const read = () => {
    try {
      const value = JSON.parse(localStorage.getItem(KEY) || '{}');
      return value !== null && typeof value === 'object' && !Array.isArray(value) ? value : {};
    } catch (e) { return {}; }
  };
  window.prefs = {
    get(key, fallback) {
      const all = read();
      return Object.prototype.hasOwnProperty.call(all, key) ? all[key] : fallback;
    },
    set(key, value) {
      try {
        const all = read();
        all[key] = value;
        localStorage.setItem(KEY, JSON.stringify(all));
      } catch (e) { /* storage unavailable */ }
    },
    clear() {
      try { localStorage.removeItem(KEY); } catch (e) { /* storage unavailable */ }
    },
  };
})();
