/* Flow Pilot v4.0.0 — Zero-Size Sleep, /api/cmd Focus Bridge & Native HUD Host Bridge */

import {
  HUD_CUSTOM_MAX_H,
  HUD_MAX_WIDTH,
  HUD_MIN_WIDTH,
  HUD_PILL_HEIGHT,
  HUD_STACK_MIN_H,
  SSE_BACKOFF_MAX_MS,
  SSE_BACKOFF_MIN_MS,
  clamp,
  isValidHudCoord,
  isValidPhysCoord,
  num,
} from "./formatters.js";
import { apiFetch, getAuthToken, hasNativeWebViewBridge } from "./state_store.js";

/**
 * True when running inside a prewarmed 0x0 or hidden embedded SIDEBAR/AUX_PANE webview.
 * While true, all task SSE streams, polling, timers, and card DOM renders are suspended;
 * only the lightweight /api/cmd focus listener stays alive.
 */
export function isZeroSizeHidden(isHudMode) {
  if (isHudMode) return false;
  if (typeof document === "undefined" || typeof window === "undefined") return false;
  return Boolean(document.hidden || window.innerWidth === 0 || window.innerHeight === 0);
}

/**
 * Focus a conversation or swarm board directly inside the embedded Antigravity webview.
 */
export function focusInEmbeddedHost(conversationId, targetType = "conversation") {
  const cid = String(conversationId || "").trim();
  if (!cid || typeof window === "undefined") return false;
  const ui = window.sidecar && window.sidecar.ui;

  if (targetType === "swarm") {
    if (ui && typeof ui.toggleAuxPane === "function") {
      try {
        ui.toggleAuxPane({
          tabType: "sidecarView",
          uri: "sidecar://swarm/swarm_board/",
          targetConversationId: cid,
        });
        return true;
      } catch (_) {}
    }
    if (ui && typeof ui.toggleConversation === "function") {
      try {
        ui.toggleConversation(cid);
        return true;
      } catch (_) {}
    }
    if (window.parent && window.parent !== window) {
      try {
        window.parent.postMessage({ type: "toggle-conversation", payload: { conversationId: cid } }, "*");
        return true;
      } catch (_) {}
    }
    return false;
  }

  if (ui && typeof ui.toggleConversation === "function") {
    try {
      ui.toggleConversation(cid);
      return true;
    } catch (_) {}
  }
  if (window.parent && window.parent !== window) {
    try {
      window.parent.postMessage({ type: "toggle-conversation", payload: { conversationId: cid } }, "*");
      return true;
    } catch (_) {}
  }
  return false;
}

/**
 * One-click focus from either Desktop HUD (activates host + POST /api/focus)
 * or Embedded SIDEBAR/AUX_PANE (direct window.sidecar.ui call).
 */
export async function focusTarget(conversationId, targetType = "conversation", opts = {}) {
  const cid = String(conversationId || "").trim();
  if (!cid) return false;
  const normType = targetType === "swarm" ? "swarm" : "conversation";
  const { isHudMode = false, hostBridge = null, showToast = null, lsInstanceId = "" } = opts;

  if (!isHudMode) {
    return focusInEmbeddedHost(cid, normType);
  }

  if (hostBridge && typeof hostBridge.activateHost === "function") {
    hostBridge.activateHost();
  }
  try {
    const body = { conversationId: cid, targetType: normType };
    if (lsInstanceId) body.lsInstanceId = String(lsInstanceId);
    const res = await apiFetch("/api/focus", {
      method: "POST",
      body: JSON.stringify(body),
    });
    if (res && typeof res.deliveredListeners === "number" && res.deliveredListeners === 0 && typeof showToast === "function") {
      showToast("已唤起主窗口，请打开一次侧边栏以启用直达");
    }
    return true;
  } catch (_) {
    if (typeof showToast === "function") {
      showToast("跳转指令发送失败，请检查服务连接");
    }
    return false;
  }
}

/**
 * Lightweight /api/cmd SSE listener for Embedded SIDEBAR/AUX_PANE.
 * Stays alive even when the webview is 0x0 prewarmed so Desktop HUD clicks
 * can focus conversations or swarm boards immediately without polling.
 */
export function createEmbeddedCommandBridge({ onConversationChange }) {
  let cmdSource = null;
  let reconnectTimer = null;
  let backoffMs = SSE_BACKOFF_MIN_MS;
  let closed = false;
  let lastHandledSeq = 0;
  let lastHandledAt = 0;

  function buildCmdUrl() {
    const tok = getAuthToken();
    return tok ? `/api/cmd?token=${encodeURIComponent(tok)}` : "/api/cmd";
  }

  function scheduleReconnect() {
    if (closed || reconnectTimer !== null || typeof EventSource !== "function") return;
    const delay = backoffMs;
    backoffMs = Math.min(SSE_BACKOFF_MAX_MS, Math.round(backoffMs * 1.8));
    reconnectTimer = setTimeout(() => {
      reconnectTimer = null;
      connect();
    }, delay);
  }

  function connect() {
    if (closed || typeof EventSource !== "function" || cmdSource) return;
    if (reconnectTimer !== null) {
      clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
    let es;
    try {
      es = new EventSource(buildCmdUrl());
    } catch (_) {
      scheduleReconnect();
      return;
    }
    cmdSource = es;

    es.onopen = () => {
      if (cmdSource !== es) return;
      backoffMs = SSE_BACKOFF_MIN_MS;
    };

    es.addEventListener("focus", (ev) => {
      if (cmdSource !== es || closed) return;
      try {
        const parsed = ev && ev.data ? JSON.parse(ev.data) : null;
        if (!parsed || typeof parsed !== "object") return;
        const seq = Number(parsed.seq) || 0;
        const now = Date.now();
        if (seq > 0 && seq === lastHandledSeq && (now - lastHandledAt) < 1500) return;
        if (seq > 0) {
          lastHandledSeq = seq;
          lastHandledAt = now;
        }
        const cid = String(parsed.conversationId || "").trim();
        const targetType = parsed.targetType === "swarm" ? "swarm" : "conversation";
        if (cid) {
          focusInEmbeddedHost(cid, targetType);
        }
      } catch (_) {}
    });

    es.onerror = () => {
      if (cmdSource !== es) return;
      try { es.close(); } catch (_) {}
      cmdSource = null;
      scheduleReconnect();
    };
  }

  function close() {
    closed = true;
    if (reconnectTimer !== null) {
      clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
    if (cmdSource) {
      try { cmdSource.close(); } catch (_) {}
      cmdSource = null;
    }
  }

  // Listen only for host conversation-change notifications (keyboard forwarder removed in v4.0.0)
  if (typeof window !== "undefined") {
    window.addEventListener("message", (event) => {
      const data = event && event.data;
      if (!data || typeof data !== "object") return;
      if (data.type === "conversation-change") {
        const nextCid = (data.payload && data.payload.conversationId) ?? data.conversationId ?? "";
        if (typeof nextCid === "string" && typeof onConversationChange === "function") {
          onConversationChange(nextCid.trim());
        }
      }
    });
  }

  connect();
  return { connect, close };
}

/* ---------- Native Desktop HUD WebView2 Host Bridge ---------- */
export function createHostBridge({
  isHudMode,
  el,
  state,
  urlParams,
  computeIntrinsicHudSize,
  scheduleHudResize,
  saveHudPrefs,
  syncSettingControlsUI,
  resetCustomHeight,
  syncTickTimer,
  syncCalmAnimationFreeze,
  onNeedFullResync,
}) {
  let lastSentSize = { w: 0, h: 0, anchor: "", mode: "", idleOpen: false };
  let lastSentEdgeHold = { hasAlert: false, holdOpen: false, visualState: "idle" };
  let lastSentEdgeVisual = "";
  let selfHealResizeCount = 0;

  let moveSaveTimer = null;
  let pendingMovePatch = null;
  let userResizeSaveTimer = null;
  let pendingResizePatch = null;
  let nativeResizeGuardTimer = null;
  let resizeListenersBound = false;

  let edgeSlideFallbackTimer = null;
  let edgeExpandStartRaf = 0;
  let edgeExpandNestedRaf = 0;
  let edgeTransitionEndHandler = null;
  let lastAppliedAlpha = "";

  function postNativeCmd(payload) {
    if (!isHudMode) return false;
    if (hasNativeWebViewBridge()) {
      try {
        window.chrome.webview.postMessage(JSON.stringify(payload));
        return true;
      } catch (_) {}
    }
    return false;
  }

  function applyAppearance() {
    const alphaStr = (isHudMode ? clamp(Number(state.hudPrefs.opacity) || 0.97, 0.72, 1) : 1).toFixed(2);
    if (alphaStr !== lastAppliedAlpha) {
      lastAppliedAlpha = alphaStr;
      document.documentElement.style.setProperty("--fp-win-alpha", alphaStr);
    }
  }

  function getAvailableBelowCssPx() {
    if (typeof window.availBelowCssPx === "number" && Number.isFinite(window.availBelowCssPx) && window.availBelowCssPx > 0) {
      return Math.max(HUD_STACK_MIN_H, Math.floor(window.availBelowCssPx));
    }
    if (typeof window.__FP_AVAIL_BELOW_CSS_PX__ === "number" && Number.isFinite(window.__FP_AVAIL_BELOW_CSS_PX__) && window.__FP_AVAIL_BELOW_CSS_PX__ > 0) {
      return Math.max(HUD_STACK_MIN_H, Math.floor(window.__FP_AVAIL_BELOW_CSS_PX__));
    }
    const wa = window.__FP_WORK_AREA__;
    if (wa && typeof wa === "object") {
      if (typeof wa.availBelowCssPx === "number" && Number.isFinite(wa.availBelowCssPx) && wa.availBelowCssPx > 0) {
        return Math.max(HUD_STACK_MIN_H, Math.floor(wa.availBelowCssPx));
      }
      if (typeof wa.workBottom === "number" && Number.isFinite(wa.workBottom)) {
        const topY = typeof wa.winY === "number"
          ? wa.winY
          : (typeof state.hudPrefs.y === "number" ? state.hudPrefs.y : (wa.workTop || 0) + 16);
        return Math.max(HUD_STACK_MIN_H, Math.floor(wa.workBottom - topY) - 6);
      }
    }

    const qAvail = urlParams ? urlParams.get("availBelowCssPx") : null;
    if (qAvail !== null && qAvail !== "" && Number.isFinite(Number(qAvail)) && Number(qAvail) > 0) {
      return Math.max(HUD_STACK_MIN_H, Math.floor(Number(qAvail)));
    }

    const screenAvailH = (window.screen && typeof window.screen.availHeight === "number") ? window.screen.availHeight : 0;
    const screenAvailTop = (window.screen && typeof window.screen.availTop === "number") ? window.screen.availTop : 0;
    if (hasNativeWebViewBridge()) {
      if (screenAvailH > 0) {
        if (typeof state.hudPrefs.y === "number" && state.hudPrefs.y >= screenAvailTop && state.hudPrefs.y < screenAvailTop + screenAvailH - HUD_STACK_MIN_H) {
          return Math.max(HUD_STACK_MIN_H, Math.floor(screenAvailTop + screenAvailH - state.hudPrefs.y) - 6);
        }
        return Math.max(HUD_STACK_MIN_H, Math.floor(screenAvailH - 24));
      }
      return 1056;
    }

    const viewportH = typeof window.innerHeight === "number" ? window.innerHeight : 0;
    const previewAvailH = Math.max(screenAvailH, viewportH);
    return Math.max(HUD_STACK_MIN_H, Math.floor((previewAvailH > 0 ? previewAvailH : 1080) - 24));
  }

  function getCurrentEdgeVisualState() {
    if (state.isConnOffline) return "offline";
    if (state.lastAlertCount > 0) return "alert";
    if (state.lastWaitingApprovalCount > 0) return "approval";
    if (state.lastRunningCount > 0) return "running";
    return "idle";
  }

  function applyEdgeStripVisuals() {
    const cu = el("capsuleUnit");
    if (cu) cu.classList.toggle("is-offline", Boolean(state.isConnOffline));
    const ov = el("edgeStripOverlay");
    if (!ov) return;
    const isDocked = Boolean(isHudMode && (state.edgeDockLive === "left" || state.edgeDockLive === "right"));
    const isAlert = state.lastAlertCount > 0 && !state.isConnOffline;
    const isApproval = !isAlert && state.lastWaitingApprovalCount > 0 && !state.isConnOffline;
    const isRunning = !isAlert && !isApproval && state.lastRunningCount > 0 && !state.isConnOffline;
    ov.classList.toggle("edge-left", isDocked && state.edgeDockLive === "left");
    ov.classList.toggle("edge-right", isDocked && state.edgeDockLive === "right");
    ov.classList.toggle("is-running", isRunning);
    ov.classList.toggle("has-global-approval", isApproval);
    ov.classList.toggle("has-global-alert", isAlert);
    ov.classList.toggle("is-offline", Boolean(state.isConnOffline));
  }

  function clearEdgeSlideCallbacks() {
    if (edgeSlideFallbackTimer !== null) {
      clearTimeout(edgeSlideFallbackTimer);
      edgeSlideFallbackTimer = null;
    }
    if (edgeExpandStartRaf) {
      cancelAnimationFrame(edgeExpandStartRaf);
      edgeExpandStartRaf = 0;
    }
    if (edgeExpandNestedRaf) {
      cancelAnimationFrame(edgeExpandNestedRaf);
      edgeExpandNestedRaf = 0;
    }
    if (edgeTransitionEndHandler) {
      const cu = el("capsuleUnit");
      if (cu) cu.removeEventListener("transitionend", edgeTransitionEndHandler);
      edgeTransitionEndHandler = null;
    }
  }

  function applyEdgeSlidePhase(phase, dock, durationMs, seq) {
    const cu = el("capsuleUnit");
    const ov = el("edgeStripOverlay");
    if (!cu || !isHudMode) return;

    const prevPhase = state.edgeAnimPhase;
    const normDock = (dock === "left" || dock === "right") ? dock : "none";
    const normPhase = normDock === "none" ? "expanded" : (phase || "expanded");
    const tuckedCls = normDock === "left" ? "edge-tucked-left" : "edge-tucked-right";
    const otherTuckedCls = normDock === "left" ? "edge-tucked-right" : "edge-tucked-left";
    const dur = durationMs > 0 ? clamp(Math.round(durationMs), 80, 400) : 220;

    clearEdgeSlideCallbacks();
    state.edgeAnimPhase = normPhase;
    if (seq) state.edgeAnimSeq = seq;

    if (normPhase === "hiding") {
      cu.style.setProperty("--fp-edge-slide-ms", `${dur}ms`);
      cu.classList.remove("edge-instant", "edge-rest-hidden", otherTuckedCls);
      void cu.offsetWidth;
      cu.classList.add("edge-animating", "edge-hiding", tuckedCls);
      if (ov) {
        ov.classList.remove("visible");
        ov.classList.add("fade-in-delayed");
      }
      let finished = false;
      const finishHide = () => {
        if (finished || state.edgeAnimPhase !== "hiding") return;
        finished = true;
        clearEdgeSlideCallbacks();
        cu.classList.remove("edge-animating", "edge-hiding");
        edgeAnimDone(seq, "hidden");
      };
      edgeTransitionEndHandler = (ev) => {
        if (ev && ev.target === cu && ev.propertyName === "transform") finishHide();
      };
      cu.addEventListener("transitionend", edgeTransitionEndHandler);
      edgeSlideFallbackTimer = setTimeout(finishHide, dur + 55);
      return;
    }

    if (normPhase === "hidden") {
      cu.classList.remove("edge-animating", "edge-hiding", otherTuckedCls);
      cu.classList.add("edge-instant", tuckedCls, "edge-rest-hidden");
      if (ov) ov.classList.remove("visible", "fade-in-delayed");
      return;
    }

    if (normPhase === "prepareExpand") {
      cu.classList.remove("edge-animating", "edge-hiding", "edge-rest-hidden", otherTuckedCls);
      cu.classList.add("edge-instant", tuckedCls);
      if (ov) ov.classList.remove("visible", "fade-in-delayed");
      const sz = computeIntrinsicHudSize();
      edgeExpandReady(seq, sz);
      return;
    }

    if (normPhase === "expanding") {
      cu.style.setProperty("--fp-edge-slide-ms", `${dur}ms`);
      if (ov) ov.classList.remove("visible", "fade-in-delayed");

      let finished = false;
      const finishExpand = () => {
        if (finished || state.edgeAnimPhase !== "expanding") return;
        finished = true;
        clearEdgeSlideCallbacks();
        cu.classList.remove("edge-animating", "edge-hiding", "edge-instant", "edge-tucked-left", "edge-tucked-right", "edge-rest-hidden");
        cu.style.removeProperty("--fp-edge-slide-ms");
        state.edgeAnimPhase = "expanded";
        lastSentSize.h = 0;
        selfHealResizeCount = 0;
        edgeAnimDone(seq, "expanded");
        scheduleHudResize();
      };

      const startGlideTransition = (notifyStarted) => {
        cu.classList.remove("edge-instant", "edge-rest-hidden", "edge-hiding", "edge-tucked-left", "edge-tucked-right");
        cu.classList.add("edge-animating");
        edgeTransitionEndHandler = (ev) => {
          if (ev && ev.target === cu && ev.propertyName === "transform") finishExpand();
        };
        cu.addEventListener("transitionend", edgeTransitionEndHandler);
        edgeSlideFallbackTimer = setTimeout(finishExpand, dur + 65);
        if (notifyStarted) {
          edgeExpandNestedRaf = requestAnimationFrame(() => {
            edgeExpandNestedRaf = 0;
            if (state.edgeAnimPhase === "expanding") edgeExpandStarted(seq);
          });
        }
      };

      if (prevPhase === "hiding") {
        startGlideTransition(false);
        return;
      }

      cu.classList.remove("edge-animating", "edge-hiding", "edge-rest-hidden", otherTuckedCls);
      cu.classList.add("edge-instant", tuckedCls);
      void cu.offsetWidth;
      edgeExpandStartRaf = requestAnimationFrame(() => {
        edgeExpandStartRaf = 0;
        if (state.edgeAnimPhase !== "expanding") return;
        startGlideTransition(true);
      });
      return;
    }

    cu.classList.remove("edge-animating", "edge-hiding", "edge-instant", "edge-tucked-left", "edge-tucked-right", "edge-rest-hidden");
    cu.style.removeProperty("--fp-edge-slide-ms");
    if (ov) ov.classList.remove("visible", "fade-in-delayed");
    lastSentSize.h = 0;
    selfHealResizeCount = 0;
    scheduleHudResize();
  }

  function onNativeResizeMouseUp() {
    if (state.isUserNativeResizing) setTimeout(clearIdleNativeResizeFlag, 120);
  }

  function onNativeResizeMouseMove(ev) {
    if (state.isUserNativeResizing && typeof ev.buttons === "number" && (ev.buttons & 1) === 0) {
      clearIdleNativeResizeFlag();
    }
  }

  function attachNativeResizeListeners() {
    if (resizeListenersBound || !isHudMode) return;
    resizeListenersBound = true;
    window.addEventListener("mouseup", onNativeResizeMouseUp);
    window.addEventListener("mousemove", onNativeResizeMouseMove);
  }

  function detachNativeResizeListeners() {
    if (!resizeListenersBound) return;
    resizeListenersBound = false;
    window.removeEventListener("mouseup", onNativeResizeMouseUp);
    window.removeEventListener("mousemove", onNativeResizeMouseMove);
  }

  function clearIdleNativeResizeFlag() {
    if (nativeResizeGuardTimer) {
      clearTimeout(nativeResizeGuardTimer);
      nativeResizeGuardTimer = null;
    }
    detachNativeResizeListeners();
    state.isUserNativeResizing = false;
    state.activeResizeEdge = "";
  }

  function flushPendingBoundsSaves(useKeepalive = false) {
    const patches = [];
    if (moveSaveTimer) {
      clearTimeout(moveSaveTimer);
      moveSaveTimer = null;
    }
    if (pendingMovePatch) {
      patches.push(pendingMovePatch);
      pendingMovePatch = null;
    }
    if (userResizeSaveTimer) {
      clearTimeout(userResizeSaveTimer);
      userResizeSaveTimer = null;
    }
    if (pendingResizePatch) {
      patches.push(pendingResizePatch);
      pendingResizePatch = null;
    }
    if (!patches.length) return;
    const merged = Object.assign({}, ...patches);
    if (useKeepalive) {
      try {
        const headers = { "Content-Type": "application/json" };
        const tok = getAuthToken();
        if (tok) headers["X-Flow-Pilot-Token"] = tok;
        fetch("/api/hud", {
          method: "POST",
          headers,
          body: JSON.stringify({ ...merged, prefs: merged, action: "update_prefs" }),
          keepalive: true,
          cache: "no-store",
        }).catch(() => {});
      } catch (_) {}
    } else {
      saveHudPrefs(merged);
    }
  }

  function dragMove() {
    postNativeCmd({ cmd: "dragMove" });
  }

  function startResize(edge) {
    if (!isHudMode || !edge) return;
    state.isUserNativeResizing = true;
    state.activeResizeEdge = String(edge).toLowerCase();
    attachNativeResizeListeners();
    if (nativeResizeGuardTimer) clearTimeout(nativeResizeGuardTimer);
    nativeResizeGuardTimer = setTimeout(clearIdleNativeResizeFlag, 12000);
    postNativeCmd({ cmd: "startResize", edge: state.activeResizeEdge });
  }

  function resize(width, height, anchorCorner, extra = {}) {
    if (!isHudMode || state.isUserNativeResizing) return;
    const w = Math.round(width);
    const h = Math.round(height);
    const rawAnchor = anchorCorner || state.hudPrefs.anchorCorner || "top-right";
    const anchor = String(rawAnchor).endsWith("left") ? "top-left" : "top-right";
    const idleOpenFlag = Boolean(extra.idleOpen);

    const sameSizeSent =
      lastSentSize.w === w &&
      lastSentSize.h === h &&
      lastSentSize.anchor === anchor &&
      lastSentSize.mode === state.hudPrefs.viewMode &&
      lastSentSize.idleOpen === idleOpenFlag;

    let viewportDrifted = false;
    if (sameSizeSent && hasNativeWebViewBridge() && !state.edgeHidden && state.edgeAnimPhase === "expanded") {
      const actualW = typeof window.innerWidth === "number" ? window.innerWidth : 0;
      const actualH = typeof window.innerHeight === "number" ? window.innerHeight : 0;
      const availMaxH = getAvailableBelowCssPx();
      const expectedVisibleH = state.hudPrefs.viewMode === "stack" ? Math.min(h, availMaxH) : h;
      if (
        actualW > 0 && actualH > 0 &&
        (Math.abs(actualW - w) > 4 || Math.abs(actualH - expectedVisibleH) > 4) &&
        selfHealResizeCount < 2
      ) {
        viewportDrifted = true;
        selfHealResizeCount++;
      }
    } else if (!sameSizeSent) {
      selfHealResizeCount = 0;
    }

    if (sameSizeSent && !viewportDrifted) return;

    const sent = postNativeCmd({
      cmd: "resize",
      width: w,
      height: h,
      anchorCorner: anchor,
      viewMode: state.hudPrefs.viewMode,
      lockTop: extra.lockTop !== false,
      idleOpen: idleOpenFlag,
      minHeight: extra.minHeight || HUD_STACK_MIN_H,
    });

    if (sent) {
      lastSentSize = { w, h, anchor, mode: state.hudPrefs.viewMode, idleOpen: idleOpenFlag };
      el("capsuleUnit").style.width = "";
      el("capsuleUnit").style.height = "";
    } else if (!hasNativeWebViewBridge()) {
      lastSentSize = { w, h, anchor, mode: state.hudPrefs.viewMode, idleOpen: idleOpenFlag };
      el("capsuleUnit").style.width = `${w}px`;
      el("capsuleUnit").style.height = `${h}px`;
      try { window.resizeTo(w, h); } catch (_) {}
    }
  }

  function setTopMost(alwaysOnTop) {
    postNativeCmd({ cmd: "setTopMost", alwaysOnTop: Boolean(alwaysOnTop) });
  }

  function setEdgeAutoHide(edgeAutoHide) {
    postNativeCmd({ cmd: "setEdgeAutoHide", edgeAutoHide: Boolean(edgeAutoHide) });
  }

  function setEdgeVisual(visualState = "idle") {
    const v = typeof visualState === "string" && visualState ? visualState : "idle";
    if (lastSentEdgeVisual === v) return;
    lastSentEdgeVisual = v;
    postNativeCmd({ cmd: "setEdgeVisual", state: v, visualState: v });
  }

  function setEdgeHold(hasAlert, holdOpen, visualState = "idle") {
    const a = Boolean(hasAlert);
    const h = Boolean(holdOpen);
    const v = typeof visualState === "string" && visualState ? visualState : "idle";
    setEdgeVisual(v);
    if (lastSentEdgeHold.hasAlert === a && lastSentEdgeHold.holdOpen === h && lastSentEdgeHold.visualState === v) return;
    lastSentEdgeHold = { hasAlert: a, holdOpen: h, visualState: v };
    postNativeCmd({ cmd: "setEdgeHold", hasAlert: a, holdOpen: h, visualState: v, state: v });
  }

  function activateHost() {
    return postNativeCmd({ cmd: "activateHost" });
  }

  function edgeExpandReady(seq, sz) {
    const payload = { cmd: "edgeExpandReady", seq: Number(seq) || 0, viewMode: state.hudPrefs.viewMode };
    if (sz && typeof sz.width === "number" && sz.width > 0 && typeof sz.height === "number" && sz.height > 0) {
      payload.width = Math.round(sz.width);
      payload.height = Math.round(sz.height);
      payload.lockTop = sz.lockTop !== false;
      payload.idleOpen = Boolean(sz.idleOpen);
    }
    postNativeCmd(payload);
  }

  function edgeExpandStarted(seq) {
    postNativeCmd({ cmd: "edgeExpandStarted", seq: Number(seq) || 0 });
  }

  function edgeAnimDone(seq, phase) {
    postNativeCmd({ cmd: "edgeAnimDone", seq: Number(seq) || 0, phase: String(phase || "") });
  }

  function close() {
    if (!postNativeCmd({ cmd: "close" })) {
      try { window.close(); } catch (_) {}
    }
  }

  function resetSizeCache() {
    lastSentSize = { w: 0, h: 0, anchor: "", mode: "", idleOpen: false };
    selfHealResizeCount = 0;
  }

  function playFlashAnimation() {
    const target = el("capsuleUnit");
    if (!target) return;
    target.classList.remove("flash-highlight");
    void target.offsetWidth;
    target.classList.add("flash-highlight");
    setTimeout(() => target.classList.remove("flash-highlight"), 1700);
  }

  function syncHostWorkArea(msg) {
    if (!msg || typeof msg !== "object") return false;
    if (typeof msg.availBelowCssPx !== "number" && typeof msg.workBottom !== "number" && typeof msg.workHeight !== "number") {
      return false;
    }
    const prev = (window.__FP_WORK_AREA__ && typeof window.__FP_WORK_AREA__ === "object") ? window.__FP_WORK_AREA__ : {};
    const prevAvail = prev.availBelowCssPx;
    const prevDpi = prev.dpi;
    const next = { ...prev };
    for (const k of [
      "workLeft", "workTop", "workRight", "workBottom", "workWidth", "workHeight",
      "winX", "winY", "physX", "physY", "physTop", "physWorkBottom", "dpi", "scale", "availBelowCssPx",
    ]) {
      if (typeof msg[k] === "number" && Number.isFinite(msg[k])) next[k] = msg[k];
    }
    window.__FP_WORK_AREA__ = next;
    const dpiChanged = typeof next.dpi === "number" && next.dpi !== prevDpi;
    if (dpiChanged) lastSentSize.w = 0;
    return next.availBelowCssPx !== prevAvail || dpiChanged;
  }

  function syncTopologyFromMsg(msg) {
    if (!msg || typeof msg !== "object") return null;
    if (msg.positionsByTopology && typeof msg.positionsByTopology === "object" && !Array.isArray(msg.positionsByTopology)) {
      state.hudPrefs.positionsByTopology = { ...msg.positionsByTopology };
      return state.hudPrefs.positionsByTopology;
    }
    return null;
  }

  function handleHostIncomingMessage(rawMsg) {
    let msg = rawMsg;
    if (typeof msg === "string") {
      try { msg = JSON.parse(msg); } catch (_) { return; }
    }
    if (!msg || typeof msg !== "object") return;
    const evtName = msg.event || msg.type || msg.cmd || "";

    if (evtName === "edgeState") {
      const nextDock = (msg.dock === "left" || msg.dock === "right") ? msg.dock : "none";
      const nextHidden = Boolean(msg.hidden && nextDock !== "none");
      const rawPhase = typeof msg.phase === "string" ? msg.phase : (nextHidden ? "hidden" : "expanded");
      const nextPhase = nextDock === "none" ? "expanded" : rawPhase;
      const durationMs = typeof msg.durationMs === "number" && Number.isFinite(msg.durationMs) ? Math.max(0, Math.round(msg.durationMs)) : 0;
      const seq = typeof msg.seq === "number" && Number.isFinite(msg.seq) ? Math.round(msg.seq) : 0;
      const dockChanged = state.edgeDockLive !== nextDock;
      state.edgeDockLive = nextDock;
      state.edgeHidden = nextHidden;
      state.hudPrefs.edgeDock = nextDock;
      if (typeof msg.edgeAutoHide === "boolean") state.hudPrefs.edgeAutoHide = msg.edgeAutoHide;
      applyEdgeStripVisuals();
      applyEdgeSlidePhase(nextPhase, nextDock, durationMs, seq);
      syncTickTimer();
      syncCalmAnimationFreeze();
      if (!nextHidden && typeof onNeedFullResync === "function") {
        onNeedFullResync();
      }
      if (dockChanged && state.hasHydratedServerConfig) {
        saveHudPrefs({ edgeDock: nextDock });
      }
    } else if (evtName === "workArea" || evtName === "displayTopology" || evtName === "bounds") {
      syncHostWorkArea(msg);
      const topoPositions = syncTopologyFromMsg(msg);
      if (state.hasHydratedServerConfig) {
        if (isValidHudCoord(msg.winX)) state.hudPrefs.x = Math.round(msg.winX);
        if (isValidHudCoord(msg.winY)) state.hudPrefs.y = Math.round(msg.winY);
        if (isValidHudCoord(msg.x)) state.hudPrefs.x = Math.round(msg.x);
        if (isValidHudCoord(msg.y)) state.hudPrefs.y = Math.round(msg.y);
        if (isValidPhysCoord(msg.physX)) state.hudPrefs.physX = Math.round(msg.physX);
        if (isValidPhysCoord(msg.physY)) state.hudPrefs.physY = Math.round(msg.physY);
        if (typeof msg.anchorCorner === "string" && msg.anchorCorner) state.hudPrefs.anchorCorner = msg.anchorCorner;
      }
      if (msg.edgeDock === "left" || msg.edgeDock === "right" || msg.edgeDock === "none") {
        state.edgeDockLive = msg.edgeDock;
        state.hudPrefs.edgeDock = msg.edgeDock;
      }
      if (typeof msg.edgeHidden === "boolean") {
        state.edgeHidden = Boolean(msg.edgeHidden && state.edgeDockLive !== "none");
        applyEdgeStripVisuals();
        if (!state.edgeHidden && state.edgeAnimPhase === "hidden") {
          applyEdgeSlidePhase("expanded", state.edgeDockLive, 0, state.edgeAnimSeq);
        }
      }
      if (evtName === "displayTopology" && topoPositions && state.hasHydratedServerConfig) {
        saveHudPrefs({ positionsByTopology: topoPositions });
      }
      if (state.hasHydratedServerConfig) scheduleHudResize();
    } else if (evtName === "moved") {
      const availChanged = syncHostWorkArea(msg);
      const topoPositions = syncTopologyFromMsg(msg);
      const hasValidX = isValidHudCoord(msg.x);
      const hasValidY = isValidHudCoord(msg.y);
      const hasValidPhysX = isValidPhysCoord(msg.physX);
      const hasValidPhysY = isValidPhysCoord(msg.physY);
      if (hasValidX) state.hudPrefs.x = Math.round(msg.x);
      if (hasValidY) state.hudPrefs.y = Math.round(msg.y);
      if (hasValidPhysX) state.hudPrefs.physX = Math.round(msg.physX);
      if (hasValidPhysY) state.hudPrefs.physY = Math.round(msg.physY);
      if (typeof msg.anchorCorner === "string" && msg.anchorCorner) state.hudPrefs.anchorCorner = msg.anchorCorner;
      if (msg.edgeDock === "left" || msg.edgeDock === "right" || msg.edgeDock === "none") {
        state.edgeDockLive = msg.edgeDock;
        state.hudPrefs.edgeDock = msg.edgeDock;
      }
      if (typeof msg.edgeHidden === "boolean") {
        state.edgeHidden = Boolean(msg.edgeHidden && state.edgeDockLive !== "none");
        applyEdgeStripVisuals();
        if (!state.edgeHidden && state.edgeAnimPhase !== "expanded") {
          applyEdgeSlidePhase("expanded", state.edgeDockLive, 0, state.edgeAnimSeq);
        }
      }
      state.prefsDirtyUntil = Date.now() + 1600;
      if (state.hudPrefs.viewMode === "stack" && availChanged && state.hasHydratedServerConfig) scheduleHudResize();
      if (hasValidX || hasValidY || hasValidPhysX || hasValidPhysY || topoPositions) {
        const patch = { anchorCorner: state.hudPrefs.anchorCorner, edgeDock: state.hudPrefs.edgeDock || "none" };
        if (isValidHudCoord(state.hudPrefs.x)) patch.x = state.hudPrefs.x;
        if (isValidHudCoord(state.hudPrefs.y)) patch.y = state.hudPrefs.y;
        if (isValidPhysCoord(state.hudPrefs.physX)) patch.physX = state.hudPrefs.physX;
        if (isValidPhysCoord(state.hudPrefs.physY)) patch.physY = state.hudPrefs.physY;
        if (topoPositions) patch.positionsByTopology = topoPositions;
        pendingMovePatch = patch;
        if (moveSaveTimer) clearTimeout(moveSaveTimer);
        moveSaveTimer = setTimeout(() => {
          moveSaveTimer = null;
          const p = pendingMovePatch;
          pendingMovePatch = null;
          if (p && ("x" in p || "y" in p || "physX" in p || "physY" in p || "positionsByTopology" in p)) {
            saveHudPrefs(p);
          }
        }, 150);
      }
    } else if (evtName === "resizeCancelled") {
      clearIdleNativeResizeFlag();
      scheduleHudResize();
    } else if (evtName === "resetAutoHeight") {
      resetCustomHeight();
    } else if (evtName === "userResized") {
      const usedEdge = String(msg.edge || state.activeResizeEdge || "").toLowerCase();
      clearIdleNativeResizeFlag();
      syncHostWorkArea(msg);
      const topoPositions = syncTopologyFromMsg(msg);

      if (typeof msg.width === "number" && msg.width >= 200) {
        state.hudPrefs.width = clamp(Math.round(msg.width), HUD_MIN_WIDTH, HUD_MAX_WIDTH);
      }
      if (isValidHudCoord(msg.x)) state.hudPrefs.x = Math.round(msg.x);
      if (isValidHudCoord(msg.y)) state.hudPrefs.y = Math.round(msg.y);
      if (isValidPhysCoord(msg.physX)) state.hudPrefs.physX = Math.round(msg.physX);
      if (isValidPhysCoord(msg.physY)) state.hudPrefs.physY = Math.round(msg.physY);
      if (typeof msg.anchorCorner === "string" && msg.anchorCorner) {
        state.hudPrefs.anchorCorner = msg.anchorCorner.endsWith("left") ? "top-left" : "top-right";
      }

      if (msg.customHeight === null) {
        state.hudPrefs.customHeight = null;
      } else if (state.hudPrefs.viewMode === "stack" && typeof msg.height === "number" && msg.height >= HUD_STACK_MIN_H) {
        const hRounded = clamp(Math.round(msg.height), HUD_STACK_MIN_H, HUD_CUSTOM_MAX_H);
        const isVerticalInteractiveEdge = usedEdge.includes("n") || usedEdge.includes("s");
        const heightDidChange = msg.heightChanged !== false;
        if (isVerticalInteractiveEdge && heightDidChange && Math.abs(hRounded - state.lastAutoComputedHeight) >= 4) {
          state.hudPrefs.customHeight = hRounded;
        }
      }

      const finalH = state.hudPrefs.viewMode === "pill"
        ? HUD_PILL_HEIGHT
        : (state.hudPrefs.customHeight != null ? state.hudPrefs.customHeight : Math.round(num(msg.height, state.lastAutoComputedHeight)));
      lastSentSize = {
        w: state.hudPrefs.width,
        h: finalH,
        anchor: state.hudPrefs.anchorCorner || "top-right",
        mode: state.hudPrefs.viewMode,
        idleOpen: Boolean(state.idleDrawerOpen),
      };
      if (!hasNativeWebViewBridge() && isHudMode) {
        el("capsuleUnit").style.width = `${state.hudPrefs.width}px`;
        if (state.hudPrefs.viewMode === "stack" && state.hudPrefs.customHeight != null) {
          el("capsuleUnit").style.height = `${state.hudPrefs.customHeight}px`;
        }
      }

      state.prefsDirtyUntil = Date.now() + 1800;
      syncSettingControlsUI();
      lastSentSize.w = 0;
      scheduleHudResize();

      const resizePatch = {
        width: state.hudPrefs.width,
        customHeight: state.hudPrefs.customHeight,
        anchorCorner: state.hudPrefs.anchorCorner,
      };
      if (isValidHudCoord(state.hudPrefs.x)) resizePatch.x = state.hudPrefs.x;
      if (isValidHudCoord(state.hudPrefs.y)) resizePatch.y = state.hudPrefs.y;
      if (isValidPhysCoord(state.hudPrefs.physX)) resizePatch.physX = state.hudPrefs.physX;
      if (isValidPhysCoord(state.hudPrefs.physY)) resizePatch.physY = state.hudPrefs.physY;
      if (topoPositions) resizePatch.positionsByTopology = topoPositions;
      pendingResizePatch = resizePatch;
      if (userResizeSaveTimer) clearTimeout(userResizeSaveTimer);
      userResizeSaveTimer = setTimeout(() => {
        userResizeSaveTimer = null;
        const p = pendingResizePatch;
        pendingResizePatch = null;
        if (p) saveHudPrefs(p);
      }, 200);
    } else if (evtName === "flash") {
      playFlashAnimation();
    }
  }

  if (hasNativeWebViewBridge() && typeof window.chrome.webview.addEventListener === "function") {
    window.chrome.webview.addEventListener("message", (ev) => handleHostIncomingMessage(ev && ev.data));
  }
  if (isHudMode) {
    window.addEventListener("message", (ev) => handleHostIncomingMessage(ev && ev.data));
  }

  return {
    postNativeCmd,
    applyAppearance,
    getAvailableBelowCssPx,
    getCurrentEdgeVisualState,
    applyEdgeStripVisuals,
    applyEdgeSlidePhase,
    clearIdleNativeResizeFlag,
    flushPendingBoundsSaves,
    dragMove,
    startResize,
    resize,
    setTopMost,
    setEdgeAutoHide,
    setEdgeVisual,
    setEdgeHold,
    activateHost,
    edgeExpandReady,
    edgeExpandStarted,
    edgeAnimDone,
    close,
    resetSizeCache,
    playFlashAnimation,
  };
}
