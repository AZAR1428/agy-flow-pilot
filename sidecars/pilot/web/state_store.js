/* Flow Pilot v4.1.0 — RFC 6902 JSON Patch, Auth API & Rev-Indexed SSE Data Store */

import {
  POLL_IDLE_MS,
  POLL_RUNNING_MS,
  POLL_SSE_ACTIVE_MS,
  POLL_SSE_IDLE_MS,
  POLL_STREAM_MS,
  SSE_BACKOFF_MAX_MS,
  SSE_BACKOFF_MIN_MS,
} from "./formatters.js";

const AUTH_RELOAD_COOLDOWN_MS = 15000;
const AUTH_RELOAD_TS_KEY = "__fp_auth_reload_at__";
const FORBIDDEN_KEYS = new Set(["__proto__", "constructor", "prototype"]);

function deepClone(value) {
  if (value === null || typeof value !== "object") return value;
  if (typeof structuredClone === "function") {
    try {
      return structuredClone(value);
    } catch (_) {
      // Fallback below
    }
  }
  return JSON.parse(JSON.stringify(value));
}

export function unescapeJsonPointerToken(token) {
  return String(token).replace(/~1/g, "/").replace(/~0/g, "~");
}

export function decodeJsonPointer(path) {
  if (typeof path !== "string") {
    throw new Error("JSON Pointer path must be a string");
  }
  if (path === "") return [];
  if (!path.startsWith("/")) {
    throw new Error(`Invalid JSON Pointer path: ${path}`);
  }
  return path.slice(1).split("/").map(unescapeJsonPointerToken);
}

function parseStrictArrayIndex(token) {
  if (!/^(?:0|[1-9]\d*)$/.test(token)) {
    throw new Error(`Invalid array index token: ${token}`);
  }
  return Number(token);
}

function resolveParent(root, tokens) {
  let cursor = root;
  for (let i = 0; i < tokens.length - 1; i++) {
    const key = tokens[i];
    if (cursor === null || typeof cursor !== "object") {
      throw new Error(`Cannot traverse non-object at segment '${key}'`);
    }
    if (Array.isArray(cursor)) {
      const idx = parseStrictArrayIndex(key);
      if (idx >= cursor.length) {
        throw new Error(`Array index out of range during traversal: ${idx}`);
      }
      cursor = cursor[idx];
    } else {
      if (FORBIDDEN_KEYS.has(key) || !Object.prototype.hasOwnProperty.call(cursor, key)) {
        throw new Error(`Missing object key during traversal: ${key}`);
      }
      cursor = cursor[key];
    }
  }
  return cursor;
}

function getAtPointer(root, path) {
  const tokens = decodeJsonPointer(path);
  if (tokens.length === 0) return root;
  const parent = resolveParent(root, tokens);
  const last = tokens[tokens.length - 1];
  if (Array.isArray(parent)) {
    const idx = parseStrictArrayIndex(last);
    if (idx >= parent.length) throw new Error(`Array index out of range: ${idx}`);
    return parent[idx];
  }
  if (parent === null || typeof parent !== "object" || FORBIDDEN_KEYS.has(last) || !Object.prototype.hasOwnProperty.call(parent, last)) {
    throw new Error(`Target path does not exist: ${path}`);
  }
  return parent[last];
}

function applySingleOp(root, opObj) {
  if (!opObj || typeof opObj !== "object") {
    throw new Error("Patch operation must be an object");
  }
  const op = String(opObj.op || "");
  const path = opObj.path;
  const tokens = decodeJsonPointer(path);

  if (op === "add") {
    const val = deepClone(opObj.value);
    if (tokens.length === 0) return val;
    const parent = resolveParent(root, tokens);
    const last = tokens[tokens.length - 1];
    if (parent === null || typeof parent !== "object") {
      throw new Error(`Cannot add to non-container at '${path}'`);
    }
    if (Array.isArray(parent)) {
      if (last === "-") {
        parent.push(val);
      } else {
        const idx = parseStrictArrayIndex(last);
        if (idx > parent.length) {
          throw new Error(`Array add index out of bounds: ${idx} > ${parent.length}`);
        }
        parent.splice(idx, 0, val);
      }
    } else {
      if (FORBIDDEN_KEYS.has(last)) throw new Error(`Forbidden key: ${last}`);
      parent[last] = val;
    }
    return root;
  }

  if (op === "replace") {
    const val = deepClone(opObj.value);
    if (tokens.length === 0) return val;
    const parent = resolveParent(root, tokens);
    const last = tokens[tokens.length - 1];
    if (parent === null || typeof parent !== "object") {
      throw new Error(`Cannot replace inside non-container at '${path}'`);
    }
    if (Array.isArray(parent)) {
      const idx = parseStrictArrayIndex(last);
      if (idx >= parent.length) {
        throw new Error(`Array replace index out of bounds: ${idx} >= ${parent.length}`);
      }
      parent[idx] = val;
    } else {
      if (FORBIDDEN_KEYS.has(last) || !Object.prototype.hasOwnProperty.call(parent, last)) {
        throw new Error(`Cannot replace missing key '${last}' at '${path}'`);
      }
      parent[last] = val;
    }
    return root;
  }

  if (op === "remove") {
    if (tokens.length === 0) {
      throw new Error("Cannot remove root document");
    }
    const parent = resolveParent(root, tokens);
    const last = tokens[tokens.length - 1];
    if (parent === null || typeof parent !== "object") {
      throw new Error(`Cannot remove from non-container at '${path}'`);
    }
    if (Array.isArray(parent)) {
      const idx = parseStrictArrayIndex(last);
      if (idx >= parent.length) {
        throw new Error(`Array remove index out of bounds: ${idx} >= ${parent.length}`);
      }
      parent.splice(idx, 1);
    } else {
      if (FORBIDDEN_KEYS.has(last) || !Object.prototype.hasOwnProperty.call(parent, last)) {
        throw new Error(`Cannot remove missing key '${last}' at '${path}'`);
      }
      delete parent[last];
    }
    return root;
  }

  if (op === "move") {
    const val = deepClone(getAtPointer(root, opObj.from));
    const afterRemove = applySingleOp(root, { op: "remove", path: opObj.from });
    return applySingleOp(afterRemove, { op: "add", path, value: val });
  }

  if (op === "copy") {
    const val = deepClone(getAtPointer(root, opObj.from));
    return applySingleOp(root, { op: "add", path, value: val });
  }

  if (op === "test") {
    const cur = getAtPointer(root, path);
    if (JSON.stringify(cur) !== JSON.stringify(opObj.value)) {
      throw new Error(`Test operation failed at '${path}'`);
    }
    return root;
  }

  throw new Error(`Unsupported JSON Patch operation: ${op}`);
}

/**
 * Apply RFC 6902 JSON Patch operations atomically on a cloned copy of `doc`.
 * Throws on any invalid path, missing target, or out-of-bounds array index.
 */
export function applyJsonPatch(doc, ops) {
  if (!Array.isArray(ops)) {
    throw new Error("JSON Patch ops must be an array");
  }
  let next = deepClone(doc);
  for (const op of ops) {
    next = applySingleOp(next, op);
  }
  return next;
}

/* ---------- Auth Token & HTTP Fetch Helpers ---------- */
export function getAuthToken() {
  if (typeof window === "undefined") return "";
  let stored = "";
  try {
    stored = window.sessionStorage.getItem("__fp_hud_token__") || "";
  } catch (_) {}
  let urlTok = "";
  try {
    urlTok = new URLSearchParams(window.location.search).get("token") || "";
  } catch (_) {}
  return String(window.__FP_HUD_TOKEN__ || stored || urlTok || "").trim();
}

export function hasNativeWebViewBridge() {
  return Boolean(
    typeof window !== "undefined" &&
    window.chrome &&
    window.chrome.webview &&
    typeof window.chrome.webview.postMessage === "function"
  );
}

export function tryAuthRecoveryReload(isHudMode) {
  if (typeof window === "undefined" || hasNativeWebViewBridge()) return false;
  const now = Date.now();
  let lastReloadAt = 0;
  try {
    lastReloadAt = Number(window.sessionStorage.getItem(AUTH_RELOAD_TS_KEY) || "0") || 0;
  } catch (_) {
    return false;
  }
  if (lastReloadAt > 0 && (now - lastReloadAt) < AUTH_RELOAD_COOLDOWN_MS) {
    return false;
  }
  try {
    window.sessionStorage.setItem(AUTH_RELOAD_TS_KEY, String(now));
    window.sessionStorage.removeItem("__fp_hud_token__");
  } catch (_) {
    return false;
  }
  if (isHudMode && window.location.pathname === "/ui.html") {
    window.location.replace(`/${window.location.search || "?mode=hud"}`);
  } else {
    window.location.reload();
  }
  return true;
}

export async function apiFetch(path, options = {}) {
  const headers = new Headers(options.headers || {});
  if (options.method && options.method.toUpperCase() !== "GET") {
    headers.set("Content-Type", "application/json");
  }
  const tok = getAuthToken();
  if (tok) {
    headers.set("X-Flow-Pilot-Token", tok);
  }
  const resp = await fetch(path, { ...options, headers, cache: "no-store" });
  const text = await resp.text();
  let json = {};
  try {
    json = text ? JSON.parse(text) : {};
  } catch (_) {
    json = { raw: text };
  }
  if (!resp.ok) {
    const err = new Error(json.error || json.message || `HTTP ${resp.status}`);
    err.status = resp.status;
    err.data = json;
    throw err;
  }
  return json;
}

/* ---------- Rev-Indexed SSE Snapshot/Patch + Fallback Poller ---------- */
export function createDataStore({
  isHudMode = false,
  getShouldCompact,
  getHintConversationId,
  getAdaptiveContext,
  isSleeping,
  onPayload,
  onUnchanged,
  onConnectionChange,
  onAuthExpired,
}) {
  let currentRev = null;
  let canonicalPayload = null;
  let lastPayloadCompact = false;
  let stackDomDirty = false;
  let isConnOffline = false;
  let paused = false;

  let sseSource = null;
  let sseConnected = false;
  let sseReconnectTimerId = null;
  let sseBackoffMs = SSE_BACKOFF_MIN_MS;
  let sseThrottleTimerId = null;
  let lastSseTriggerMs = 0;
  let sseParamsSig = "";

  let pollInFlight = false;
  let pollTimerId = null;
  let pollIntervalMs = POLL_IDLE_MS;
  let pollQueuedImmediate = false;
  let pollQueuedForceFull = false;
  let fastPollBoostUntil = 0;
  let lastPollCompletedAt = 0;
  let earliestRecentExpireAtMs = 0;
  let lastPayloadSig = "";

  const SSE_REV_COALESCE_MS = 250;

  function computeAdaptivePollInterval() {
    const ctx = typeof getAdaptiveContext === "function" ? getAdaptiveContext() : {};
    const hidden = typeof document !== "undefined" ? Boolean(document.hidden) : false;
    const hasLive = Boolean(ctx.hasLiveStream);
    const runningCnt = Number(ctx.runningCount || 0);
    const alertCnt = Number(ctx.alertCount || 0);

    if (sseConnected) {
      if (hidden || (!hasLive && runningCnt === 0 && alertCnt === 0)) {
        return POLL_SSE_IDLE_MS;
      }
      return POLL_SSE_ACTIVE_MS;
    }
    if (hidden) return POLL_IDLE_MS;
    if (hasLive || Date.now() < fastPollBoostUntil) return POLL_STREAM_MS;
    if (runningCnt > 0 || alertCnt > 0) return POLL_RUNNING_MS;
    return POLL_IDLE_MS;
  }

  function buildParamsQuery(includeSinceRev = false, forceFull = false) {
    const params = [];
    const wantCompact = Boolean(typeof getShouldCompact === "function" && getShouldCompact());
    const hintCid = !isHudMode && typeof getHintConversationId === "function"
      ? String(getHintConversationId() || "").trim()
      : "";
    if (hintCid) params.push(`hintConversationId=${encodeURIComponent(hintCid)}`);
    if (wantCompact) params.push("compact=1");
    else params.push("compact=0");
    if (includeSinceRev && !forceFull && currentRev !== null && canonicalPayload !== null && !stackDomDirty) {
      params.push(`sinceRev=${encodeURIComponent(String(currentRev))}`);
    }
    return { query: params.join("&"), wantCompact, hintCid };
  }

  function buildEventsUrl() {
    const { query, wantCompact, hintCid } = buildParamsQuery(false, true);
    const parts = [];
    const tok = getAuthToken();
    if (tok) parts.push(`token=${encodeURIComponent(tok)}`);
    if (query) parts.push(query);
    const curSig = `${wantCompact ? 1 : 0}:${hintCid}`;
    if (
      currentRev !== null &&
      canonicalPayload !== null &&
      lastPayloadCompact === wantCompact &&
      (!lastPayloadSig || lastPayloadSig === curSig)
    ) {
      parts.push(`sinceRev=${encodeURIComponent(String(currentRev))}`);
    }
    return {
      url: parts.length ? `/api/events?${parts.join("&")}` : "/api/events",
      sig: curSig,
      wantCompact,
      hintCid,
    };
  }

  function markOnline() {
    if (isConnOffline) {
      isConnOffline = false;
      if (typeof onConnectionChange === "function") onConnectionChange(false, "");
    }
  }

  function markOffline(err) {
    const msg = err && err.message ? String(err.message) : "连接中断";
    if (!isConnOffline) {
      isConnOffline = true;
      if (typeof onConnectionChange === "function") onConnectionChange(true, msg);
    }
  }

  function clearPollTimer() {
    if (pollTimerId !== null) {
      clearTimeout(pollTimerId);
      pollTimerId = null;
    }
  }

  function scheduleNextPoll(delayMs) {
    clearPollTimer();
    if (paused || (typeof isSleeping === "function" && isSleeping())) return;
    const wait = typeof delayMs === "number" ? delayMs : pollIntervalMs;
    pollTimerId = setTimeout(() => {
      pollTimerId = null;
      pollNow(false);
    }, wait);
  }

  function triggerSseCoalescedPoll() {
    if (paused || (typeof isSleeping === "function" && isSleeping())) return;
    const nowMs = Date.now();
    const elapsed = nowMs - lastSseTriggerMs;
    if (elapsed >= SSE_REV_COALESCE_MS) {
      if (sseThrottleTimerId !== null) {
        clearTimeout(sseThrottleTimerId);
        sseThrottleTimerId = null;
      }
      lastSseTriggerMs = nowMs;
      pollNow(true);
      return;
    }
    if (sseThrottleTimerId === null) {
      sseThrottleTimerId = setTimeout(() => {
        sseThrottleTimerId = null;
        lastSseTriggerMs = Date.now();
        pollNow(true);
      }, Math.max(16, SSE_REV_COALESCE_MS - elapsed));
    }
  }

  function closeEventStream() {
    if (sseThrottleTimerId !== null) {
      clearTimeout(sseThrottleTimerId);
      sseThrottleTimerId = null;
    }
    if (sseReconnectTimerId !== null) {
      clearTimeout(sseReconnectTimerId);
      sseReconnectTimerId = null;
    }
    if (sseSource) {
      try { sseSource.close(); } catch (_) {}
      sseSource = null;
    }
    sseConnected = false;
    sseParamsSig = "";
  }

  function scheduleSseReconnect() {
    if (paused || (typeof isSleeping === "function" && isSleeping())) return;
    if (sseReconnectTimerId !== null || typeof EventSource !== "function") return;
    const delay = sseBackoffMs;
    sseBackoffMs = Math.min(SSE_BACKOFF_MAX_MS, Math.round(sseBackoffMs * 1.8));
    sseReconnectTimerId = setTimeout(() => {
      sseReconnectTimerId = null;
      connectEventStream();
    }, delay);
  }

  function handleIncomingCanonicalPayload(data, wantCompact, source, hintCid = "") {
    if (!data || typeof data !== "object") return;
    const nextCompact = Boolean(data.compact !== undefined ? data.compact : wantCompact);
    const nextSig = `${nextCompact ? 1 : 0}:${String(hintCid || "").trim()}`;
    const prevCompact = lastPayloadCompact;
    const prevPayload = canonicalPayload;
    const prevRev = currentRev;
    const prevSig = lastPayloadSig;
    lastPayloadCompact = nextCompact;
    lastPayloadSig = nextSig;
    canonicalPayload = data;
    if (data.rev !== undefined && data.rev !== null) {
      currentRev = data.rev;
    }
    try {
      if (typeof onPayload === "function") onPayload(data, { source });
    } catch (renderErr) {
      lastPayloadCompact = prevCompact;
      lastPayloadSig = prevSig;
      canonicalPayload = prevPayload;
      currentRev = prevRev;
      throw renderErr;
    }
    stackDomDirty = false;
    lastPollCompletedAt = Date.now();
    pollIntervalMs = computeAdaptivePollInterval();
  }

  function connectEventStream() {
    if (paused || (typeof isSleeping === "function" && isSleeping())) return;
    if (typeof EventSource !== "function" || sseSource) return;
    if (sseReconnectTimerId !== null) {
      clearTimeout(sseReconnectTimerId);
      sseReconnectTimerId = null;
    }
    const { url, sig, wantCompact, hintCid } = buildEventsUrl();
    let es;
    try {
      es = new EventSource(url);
    } catch (_) {
      sseConnected = false;
      scheduleSseReconnect();
      return;
    }
    sseSource = es;
    sseParamsSig = sig;

    es.onopen = () => {
      if (sseSource !== es) return;
      sseConnected = true;
      sseBackoffMs = SSE_BACKOFF_MIN_MS;
      markOnline();
      pollIntervalMs = computeAdaptivePollInterval();
      if (!pollInFlight) scheduleNextPoll(pollIntervalMs);
    };

    es.addEventListener("snapshot", (ev) => {
      if (sseSource !== es || paused) return;
      if (!sseConnected) {
        sseConnected = true;
        sseBackoffMs = SSE_BACKOFF_MIN_MS;
      }
      markOnline();
      try {
        const parsed = ev && ev.data ? JSON.parse(ev.data) : null;
        if (parsed && typeof parsed === "object") {
          handleIncomingCanonicalPayload(parsed, wantCompact, "snapshot", hintCid);
          if (!pollInFlight) scheduleNextPoll(pollIntervalMs);
        }
      } catch (_) {
        pollNow(true);
      }
    });

    es.addEventListener("patch", (ev) => {
      if (sseSource !== es || paused) return;
      if (!sseConnected) {
        sseConnected = true;
        sseBackoffMs = SSE_BACKOFF_MIN_MS;
      }
      markOnline();
      try {
        const parsed = ev && ev.data ? JSON.parse(ev.data) : null;
        if (
          !parsed ||
          typeof parsed !== "object" ||
          !Array.isArray(parsed.ops) ||
          canonicalPayload === null ||
          currentRev === null ||
          parsed.baseRev !== currentRev
        ) {
          pollNow(true);
          return;
        }
        const patched = applyJsonPatch(canonicalPayload, parsed.ops);
        if (parsed.rev !== undefined && parsed.rev !== null) {
          patched.rev = parsed.rev;
        }
        handleIncomingCanonicalPayload(patched, lastPayloadCompact, "patch", hintCid);
        if (!pollInFlight) scheduleNextPoll(pollIntervalMs);
      } catch (_) {
        pollNow(true);
      }
    });

    // Backward-compatible fallback if older rev-only SSE event arrives
    es.addEventListener("rev", (ev) => {
      if (sseSource !== es || paused) return;
      if (!sseConnected) {
        sseConnected = true;
        sseBackoffMs = SSE_BACKOFF_MIN_MS;
        pollIntervalMs = computeAdaptivePollInterval();
      }
      let revVal = null;
      try {
        const parsed = ev && ev.data ? JSON.parse(ev.data) : null;
        if (parsed && parsed.rev !== undefined && parsed.rev !== null) {
          revVal = parsed.rev;
        }
      } catch (_) {}
      if (revVal !== null && revVal !== currentRev) {
        triggerSseCoalescedPoll();
      }
    });

    es.onerror = () => {
      if (sseSource !== es) return;
      const wasConnected = sseConnected;
      sseConnected = false;
      sseParamsSig = "";
      try { es.close(); } catch (_) {}
      sseSource = null;
      pollIntervalMs = computeAdaptivePollInterval();
      if (wasConnected && !pollInFlight && !paused) {
        scheduleNextPoll(Math.min(pollIntervalMs, 1000));
      }
      scheduleSseReconnect();
    };
  }

  function syncStreamParams() {
    if (paused || (typeof isSleeping === "function" && isSleeping())) return false;
    const { sig } = buildEventsUrl();
    if (sseSource && sseParamsSig && sseParamsSig !== sig) {
      closeEventStream();
      sseBackoffMs = SSE_BACKOFF_MIN_MS;
      connectEventStream();
      return true;
    }
    return false;
  }

  async function pollNow(forceFull = false) {
    if (paused || (typeof isSleeping === "function" && isSleeping())) {
      clearPollTimer();
      return;
    }
    clearPollTimer();
    if (pollInFlight) {
      pollQueuedImmediate = true;
      if (forceFull) pollQueuedForceFull = true;
      return;
    }
    pollInFlight = true;
    pollQueuedImmediate = false;

    if (earliestRecentExpireAtMs > 0 && Date.now() >= earliestRecentExpireAtMs) {
      earliestRecentExpireAtMs = 0;
      forceFull = true;
    }

    const { query, wantCompact, hintCid } = buildParamsQuery(true, forceFull);
    let finalQuery = query;
    if (lastPayloadCompact && !wantCompact) {
      forceFull = true;
      finalQuery = buildParamsQuery(false, true).query;
    }

    try {
      const data = await apiFetch(finalQuery ? `/api/tasks?${finalQuery}` : "/api/tasks");
      if (paused || (typeof isSleeping === "function" && isSleeping())) return;
      lastPollCompletedAt = Date.now();

      if (isConnOffline) {
        markOnline();
        if (!sseSource) {
          sseBackoffMs = SSE_BACKOFF_MIN_MS;
          connectEventStream();
        }
      }

      if (data && data.unchanged === true && canonicalPayload !== null && !stackDomDirty) {
        if (data.rev !== undefined && data.rev !== null) {
          currentRev = data.rev;
        }
        if (typeof onUnchanged === "function") onUnchanged(canonicalPayload);
        pollIntervalMs = computeAdaptivePollInterval();
        return;
      }

      handleIncomingCanonicalPayload(data, wantCompact, "poll", hintCid);
      syncStreamParams();
    } catch (err) {
      if (paused) return;
      pollIntervalMs = POLL_IDLE_MS;
      markOffline(err);
      if (err && err.status === 401) {
        if (tryAuthRecoveryReload(isHudMode)) return;
        if (typeof onAuthExpired === "function") onAuthExpired();
      }
    } finally {
      pollInFlight = false;
      const nextForce = pollQueuedForceFull;
      const nextImm = pollQueuedImmediate;
      pollQueuedImmediate = false;
      pollQueuedForceFull = false;
      if (!paused && !(typeof isSleeping === "function" && isSleeping())) {
        if (nextImm) {
          clearPollTimer();
          pollTimerId = setTimeout(() => {
            pollTimerId = null;
            pollNow(nextForce);
          }, 24);
        } else {
          scheduleNextPoll();
        }
      }
    }
  }

  function pause() {
    paused = true;
    pollQueuedImmediate = false;
    pollQueuedForceFull = false;
    clearPollTimer();
    closeEventStream();
  }

  function resume(forceSync = true) {
    if (!paused && sseSource) {
      if (forceSync) pollNow(false);
      return;
    }
    paused = false;
    sseBackoffMs = SSE_BACKOFF_MIN_MS;
    connectEventStream();
    if (forceSync) {
      pollNow(true);
    } else {
      scheduleNextPoll(100);
    }
  }

  return {
    getCurrentRev: () => currentRev,
    getCanonicalPayload: () => canonicalPayload,
    isCompactPayload: () => lastPayloadCompact,
    isOffline: () => isConnOffline,
    isSseConnected: () => sseConnected,
    isPaused: () => paused,
    getLastPollCompletedAt: () => lastPollCompletedAt,
    setStackDomDirty: (v) => { stackDomDirty = Boolean(v); },
    setEarliestRecentExpireAtMs: (v) => { earliestRecentExpireAtMs = Number(v) || 0; },
    boostFastPoll: (ms = 2500) => { fastPollBoostUntil = Math.max(fastPollBoostUntil, Date.now() + ms); },
    refreshPollInterval: () => { pollIntervalMs = computeAdaptivePollInterval(); },
    connectEventStream,
    closeEventStream,
    syncStreamParams,
    pollNow,
    pause,
    resume,
  };
}
