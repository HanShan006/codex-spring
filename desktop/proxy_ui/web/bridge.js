/* Unified Host Bridge adapter.
 * Business code must only use window.CodexSpring.call / on.
 * Two hosts share this exact contract:
 *   - pywebview  : window.pywebview.api.call(method, params)
 *   - browser    : POST /api/call {method, params}  (HttpOnly cookie auth)
 * A SwiftUI WKWebView host can add a third branch here without touching app.js.
 */
(function () {
  const listeners = new Map();
  let hostPromise = null;

  function httpCall(method, params) {
    return fetch("/api/call", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify({ method: method, params: params || {} }),
    }).then(function (resp) {
      if (!resp.ok) {
        if (resp.status === 401) {
          throw new Error("控制台会话未授权，请从启动脚本打开的地址访问");
        }
        throw new Error("bridge http " + resp.status);
      }
      return resp.json();
    });
  }

  function detectHost() {
    const api = window.pywebview && window.pywebview.api;
    if (api && typeof api.call === "function") {
      return function (m, p) { return api.call(m, p || {}); };
    }
    if (window.location && window.location.protocol.indexOf("http") === 0) {
      return httpCall;
    }
    return null;
  }

  function getHost() {
    if (hostPromise) return hostPromise;
    hostPromise = new Promise((resolve, reject) => {
      const started = Date.now();
      const tick = () => {
        const host = detectHost();
        if (host) {
          resolve(host);
          return;
        }
        if (Date.now() - started > 15000) {
          reject(new Error("host bridge is not ready"));
          return;
        }
        setTimeout(tick, 50);
      };
      tick();
    });
    return hostPromise;
  }

  function normalize(result) {
    if (typeof result === "string") {
      try { return JSON.parse(result); } catch (_) { return result; }
    }
    return result;
  }

  function call(method, params) {
    return getHost()
      .then((host) => host(method, params || {}))
      .then(normalize)
      .then((result) => {
        if (result && result.ok === false) {
          const err = new Error((result.error && result.error.message) || "bridge call failed");
          err.code = result.error && result.error.code;
          err.detail = result.error;
          throw err;
        }
        return result && Object.prototype.hasOwnProperty.call(result, "data") ? result.data : result;
      });
  }

  function on(eventName, callback) {
    if (!listeners.has(eventName)) listeners.set(eventName, new Set());
    listeners.get(eventName).add(callback);
    return () => listeners.get(eventName).delete(callback);
  }

  function emit(eventName, payload) {
    const set = listeners.get(eventName);
    if (!set) return;
    set.forEach((fn) => {
      try { fn(payload); } catch (_) {}
    });
  }

  window.CodexSpring = { call, on, emit };
  window.dispatchEvent(new CustomEvent("codexspring-ready"));
})();
