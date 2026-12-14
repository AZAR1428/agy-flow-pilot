/* Flow Pilot v4.0.0 — Main Composition Root, HUD Layout Engine & Lifecycle */

import {
  GLOBAL_TPS_HOLD_MS,
  HUD_CUSTOM_MAX_H,
  HUD_DEFAULT_WIDTH,
  HUD_DPI_SUBPIXEL_PAD,
  HUD_ICON_SIZE,
  HUD_MAX_WIDTH,
  HUD_MIN_WIDTH,
  HUD_PILL_HEIGHT,
  HUD_STACK_MIN_H,
  TICK_INTERVAL_MS,
  clamp,
  fmtDuration,
  fmtRate,
  isValidHudCoord,
  isValidPhysCoord,
  normalizeSchemaHealth,
  normalizeTask,
  num,
  setTextIfChanged,
} from "./formatters.js";
import { apiFetch, createDataStore, hasNativeWebViewBridge } from "./state_store.js";
import {
  createEmbeddedCommandBridge,
  createHostBridge,
  focusTarget,
  isZeroSizeHidden,
} from "./bridge.js";
import { createCardsController } from "./cards.js";
import { createSettingsController } from "./settings.js";

const urlParams = new URLSearchParams(window.location.search);
const isHudMode = (urlParams.get("mode") || "").toLowerCase() === "hud";
const modeCls = isHudMode ? "mode-hud" : "mode-embed";
document.documentElement.classList.add(modeCls);
document.body.classList.add(modeCls);

const el = (id) => document.getElementById(id);

/* ---------- Initial Hydrated HUD Preferences ---------- */
const initHostPrefs = (window.__FP_INIT_HUD_PREFS__ && typeof window.__FP_INIT_HUD_PREFS__ === "object")
  ? window.__FP_INIT_HUD_PREFS__
  : {};
const initVmRaw = (urlParams.get("viewMode") || initHostPrefs.viewMode || "").toLowerCase();
const initWidthNum = Number(initHostPrefs.width);
const initCustomHNum = Number(initHostPrefs.customHeight);
const initDockRaw = String(initHostPrefs.edgeDock || "none").toLowerCase();

const state = {
  hostConversationId: urlParams.get("conversationId") || "",
  watchdogConfig: { stallThresholdSec: 90 },
  fastIoStats: {
    grepCalls: 0,
    globCalls: 0,
    outlineCalls: 0,
    totalCalls: 0,
    filesScanned: 0,
    rgCalls: 0,
  },
  schemaHealth: { degraded: false, warnings: [], jetboxActive: false },
  hudPrefs: {
    enabled: true,
    viewMode: (initVmRaw === "icon" || initVmRaw === "pill" || initVmRaw === "stack") ? initVmRaw : "icon",
    alwaysOnTop: typeof initHostPrefs.alwaysOnTop === "boolean" ? initHostPrefs.alwaysOnTop : true,
    idleAutoIcon: true,
    edgeAutoHide: typeof initHostPrefs.edgeAutoHide === "boolean" ? initHostPrefs.edgeAutoHide : true,
    edgeDock: (initDockRaw === "left" || initDockRaw === "right") ? initDockRaw : "none",
    opacity: 0.97,
    width: (Number.isFinite(initWidthNum) && initWidthNum >= HUD_MIN_WIDTH && initWidthNum <= HUD_MAX_WIDTH)
      ? Math.round(initWidthNum)
      : HUD_DEFAULT_WIDTH,
    customHeight: (initHostPrefs.customHeight != null && Number.isFinite(initCustomHNum) && initCustomHNum >= HUD_STACK_MIN_H && initCustomHNum <= HUD_CUSTOM_MAX_H)
      ? Math.round(initCustomHNum)
      : null,
    x: Number.isFinite(Number(initHostPrefs.x)) && initHostPrefs.x != null ? Math.round(Number(initHostPrefs.x)) : null,
    y: Number.isFinite(Number(initHostPrefs.y)) && initHostPrefs.y != null ? Math.round(Number(initHostPrefs.y)) : null,
    physX: Number.isFinite(Number(initHostPrefs.physX)) && initHostPrefs.physX != null ? Math.round(Number(initHostPrefs.physX)) : null,
    physY: Number.isFinite(Number(initHostPrefs.physY)) && initHostPrefs.physY != null ? Math.round(Number(initHostPrefs.physY)) : null,
    anchorCorner: (typeof initHostPrefs.anchorCorner === "string" && initHostPrefs.anchorCorner) ? initHostPrefs.anchorCorner : "top-right",
    positionsByTopology: (initHostPrefs.positionsByTopology && typeof initHostPrefs.positionsByTopology === "object" && !Array.isArray(initHostPrefs.positionsByTopology))
      ? { ...initHostPrefs.positionsByTopology }
      : {},
    pinnedIds: [],
    hiddenIds: [],
    clearIdleBeforeTs: 0,
  },
  hasHydratedServerConfig: false,
  hudRuntimeRunning: false,
  settingsOpen: false,
  idleDrawerOpen: false,
  manualIdleExpanded: false,
  manualActiveCollapsed: false,
  manualIconMinimized: false,
  edgeHidden: false,
  edgeDockLive: (initDockRaw === "left" || initDockRaw === "right") ? initDockRaw : "none",
  edgeAnimPhase: "expanded",
  edgeAnimSeq: 0,
  isUserNativeResizing: false,
  activeResizeEdge: "",
  isConnOffline: false,
  lastRunningCount: 0,
  lastAlertCount: 0,
  lastWaitingApprovalCount: 0,
  lastHasLiveStream: false,
  lastHiddenCount: 0,
  lastIdleCandidates: [],
  lastTotalIdleCount: 0,
  lastHasActiveCards: false,
  lastAutoComputedHeight: 260,
  configDirtyUntil: 0,
  prefsDirtyUntil: 0,
};

let prevHadActiveCards = null;
let prevAlertCount = 0;
let lastCalmClassState = true;
let heldGlobalLiveTps = 0;
let heldGlobalLiveAtMs = 0;
let heldDropPolls = 0;
let antiFlickerTimerId = null;
let tickTimerId = null;
let resizeRafId = 0;
let resizeFallbackTimerId = 0;
let toastTimerId = null;
let sleeping = isZeroSizeHidden(isHudMode);

const timerRegistry = new Map();
const archivedRecentKeys = new Set();

/* ---------- Lightweight Toast Feedback ---------- */
function showToast(msg, durationMs = 2400) {
  const node = el("fpToast");
  if (!node) return;
  const clean = String(msg || "").trim();
  if (!clean) return;
  if (toastTimerId !== null) {
    clearTimeout(toastTimerId);
    toastTimerId = null;
  }
  setTextIfChanged(node, clean);
  node.classList.add("visible");
  toastTimerId = setTimeout(() => {
    toastTimerId = null;
    node.classList.remove("visible");
  }, durationMs);
}

/* ---------- Dynamic Stopwatch & Calm Animation Hibernation ---------- */
function stopTickTimer() {
  if (tickTimerId !== null) {
    clearInterval(tickTimerId);
    tickTimerId = null;
  }
}

function clearAntiFlickerTimer() {
  if (antiFlickerTimerId !== null) {
    clearTimeout(antiFlickerTimerId);
    antiFlickerTimerId = null;
  }
}

function tickElapsedTimers() {
  if (
    timerRegistry.size === 0 ||
    document.hidden ||
    isZeroSizeHidden(isHudMode) ||
    (isHudMode && (state.hudPrefs.viewMode === "pill" || state.hudPrefs.viewMode === "icon" || state.edgeHidden))
  ) {
    stopTickTimer();
    return;
  }
  const now = performance.now();
  let liveCnt = 0;
  for (const [k, item] of timerRegistry.entries()) {
    if (item.el && item.el.isConnected) {
      liveCnt++;
      const secNow = item.baseSec + (now - item.syncedAtMs) / 1000;
      const text = typeof item.format === "function" ? item.format(secNow) : fmtDuration(secNow);
      setTextIfChanged(item.el, text);
    } else {
      timerRegistry.delete(k);
    }
  }
  if (liveCnt === 0) stopTickTimer();
}

function syncTickTimer() {
  const shouldRun =
    timerRegistry.size > 0 &&
    !document.hidden &&
    !isZeroSizeHidden(isHudMode) &&
    !(isHudMode && (state.hudPrefs.viewMode === "pill" || state.hudPrefs.viewMode === "icon" || state.edgeHidden));
  if (shouldRun) {
    if (tickTimerId === null) {
      tickTimerId = setInterval(tickElapsedTimers, TICK_INTERVAL_MS);
    }
  } else {
    stopTickTimer();
  }
}

function syncCalmAnimationFreeze() {
  const shouldBeCalm = Boolean(
    document.hidden ||
    isZeroSizeHidden(isHudMode) ||
    (!state.lastHasLiveStream && state.lastAlertCount === 0)
  );
  if (shouldBeCalm !== lastCalmClassState) {
    lastCalmClassState = shouldBeCalm;
    document.body.classList.toggle("is-calm", shouldBeCalm);
  }
}

function shouldRequestCompact() {
  if (!isHudMode) return false;
  if (state.settingsOpen || state.idleDrawerOpen || state.manualIdleExpanded) return false;
  return state.hudPrefs.viewMode === "pill" || state.hudPrefs.viewMode === "icon";
}

/* ---------- HUD Equal-Width Full-Content Auto-Fit Engine ---------- */
function measureBlockOuterH(node, fallback = 0) {
  if (!node) return fallback;
  const rectH = node.getBoundingClientRect ? node.getBoundingClientRect().height : 0;
  const rawH = Math.max(rectH, node.offsetHeight || 0);
  return rawH > 0 ? Math.ceil(rawH) : fallback;
}

function measureNaturalScrollBoxH(node) {
  if (!node) return 0;
  const borderH = Math.max(0, (node.offsetHeight || 0) - (node.clientHeight || 0));
  const scrollH = (node.scrollHeight || 0) + borderH;
  const rectH = node.getBoundingClientRect ? node.getBoundingClientRect().height : 0;
  return Math.ceil(Math.max(scrollH, node.style.maxHeight && node.style.maxHeight !== "none" ? 0 : rectH));
}

let hostBridge = null;
let settingsCtrl = null;
let cardsCtrl = null;
let dataStore = null;

function computeIntrinsicHudSize() {
  const capsuleEl = el("capsuleUnit");
  if (state.hudPrefs.viewMode === "icon") {
    if (isHudMode && !hasNativeWebViewBridge()) {
      capsuleEl.style.width = `${HUD_ICON_SIZE}px`;
      capsuleEl.style.height = `${HUD_ICON_SIZE}px`;
    }
    return {
      width: HUD_ICON_SIZE,
      height: HUD_ICON_SIZE,
      lockTop: true,
      idleOpen: false,
      minHeight: HUD_ICON_SIZE,
    };
  }

  const targetW = clamp(Math.round(num(state.hudPrefs.width, HUD_DEFAULT_WIDTH)), HUD_MIN_WIDTH, HUD_MAX_WIDTH);
  if (isHudMode && !hasNativeWebViewBridge()) {
    capsuleEl.style.width = `${targetW}px`;
  }

  if (state.hudPrefs.viewMode === "pill") {
    if (isHudMode && !hasNativeWebViewBridge()) {
      capsuleEl.style.height = "";
    }
    return {
      width: targetW,
      height: HUD_PILL_HEIGHT,
      lockTop: true,
      idleOpen: false,
      minHeight: HUD_PILL_HEIGHT,
    };
  }

  const dropdownEl = el("dropdownShell");
  if (!dropdownEl || window.getComputedStyle(dropdownEl).display === "none") {
    return null;
  }

  const curViewportW = typeof window.innerWidth === "number" ? window.innerWidth : 0;
  const needTempWidth = Boolean(isHudMode && hasNativeWebViewBridge() && curViewportW > 0 && Math.abs(curViewportW - targetW) > 2);
  const prevInlineW = capsuleEl.style.width;
  if (needTempWidth) {
    capsuleEl.style.width = `${targetW}px`;
  }

  const stackScrollEl = el("stackScroll");
  const stackListEl = el("stackList");
  const setDrawerEl = el("settingsDrawer");
  const idleFooterEl = el("idleFooter");
  const idleToggleEl = el("idleToggleBtn");
  const idleListEl = el("idleList");

  const shellBorderH = 2;
  const pillH = measureBlockOuterH(el("pillShell"), 34);
  const setNaturalH = state.settingsOpen ? measureNaturalScrollBoxH(setDrawerEl) : 0;
  const hasActiveCards = stackScrollEl.style.display !== "none" && stackListEl.children.length > 0;
  const listNaturalH = hasActiveCards ? Math.max(48, measureNaturalScrollBoxH(stackListEl)) : 0;
  const idleVisible = idleFooterEl.classList.contains("visible");
  const idleBarVisible = idleVisible && idleToggleEl.style.display !== "none";
  const idleBarH = idleBarVisible ? measureBlockOuterH(idleToggleEl, 28) : 0;
  const isIdleListOpen = idleVisible && idleListEl.classList.contains("open");
  const idleListNaturalH = isIdleListOpen ? measureNaturalScrollBoxH(idleListEl) : 0;

  if (needTempWidth) {
    capsuleEl.style.width = prevInlineW;
  }

  const naturalTotalH = Math.max(
    HUD_STACK_MIN_H,
    Math.ceil(shellBorderH + pillH + setNaturalH + listNaturalH + idleBarH + idleListNaturalH + HUD_DPI_SUBPIXEL_PAD)
  );

  const availScreenMaxH = hostBridge ? hostBridge.getAvailableBelowCssPx() : 1056;
  const isManualH = typeof state.hudPrefs.customHeight === "number" && state.hudPrefs.customHeight >= HUD_STACK_MIN_H;
  const autoTargetH = Math.min(naturalTotalH, availScreenMaxH);
  state.lastAutoComputedHeight = autoTargetH;

  const targetH = isManualH
    ? clamp(Math.round(state.hudPrefs.customHeight), HUD_STACK_MIN_H, Math.min(HUD_CUSTOM_MAX_H, availScreenMaxH))
    : autoTargetH;

  const needsScrollCap = naturalTotalH > targetH;

  capsuleEl.classList.toggle("manual-height", isManualH);
  capsuleEl.classList.toggle("scroll-capped", needsScrollCap);

  if (!needsScrollCap) {
    setDrawerEl.style.maxHeight = "none";
    setDrawerEl.style.overflowY = "hidden";
    if (setDrawerEl.scrollTop !== 0) setDrawerEl.scrollTop = 0;

    idleListEl.style.maxHeight = "none";
    idleListEl.style.overflowY = "hidden";
    if (idleListEl.scrollTop !== 0) idleListEl.scrollTop = 0;

    if (stackScrollEl.scrollTop !== 0) stackScrollEl.scrollTop = 0;
  } else {
    const fixedBarsH = shellBorderH + pillH + idleBarH;
    const middleBudget = Math.max(32, targetH - fixedBarsH);
    const minActiveScrollH = hasActiveCards
      ? Math.min(listNaturalH, Math.max(56, Math.min(108, Math.floor(middleBudget * 0.42))))
      : 0;

    if (setNaturalH + idleListNaturalH + minActiveScrollH <= middleBudget) {
      setDrawerEl.style.maxHeight = "none";
      setDrawerEl.style.overflowY = "hidden";
      idleListEl.style.maxHeight = "none";
      idleListEl.style.overflowY = "hidden";
    } else {
      const drawerBudget = Math.max(0, middleBudget - minActiveScrollH);
      if (state.settingsOpen && isIdleListOpen) {
        const setShare = Math.max(48, Math.min(setNaturalH, Math.floor(drawerBudget * 0.56)));
        const idleShare = Math.max(40, Math.min(idleListNaturalH, Math.max(40, drawerBudget - setShare)));
        setDrawerEl.style.maxHeight = `${setShare}px`;
        setDrawerEl.style.overflowY = setNaturalH > setShare ? "auto" : "hidden";
        idleListEl.style.maxHeight = `${idleShare}px`;
        idleListEl.style.overflowY = idleListNaturalH > idleShare ? "auto" : "hidden";
      } else if (state.settingsOpen) {
        const setCap = Math.max(48, drawerBudget);
        setDrawerEl.style.maxHeight = `${setCap}px`;
        setDrawerEl.style.overflowY = setNaturalH > setCap ? "auto" : "hidden";
        idleListEl.style.maxHeight = "none";
        idleListEl.style.overflowY = "hidden";
      } else if (isIdleListOpen) {
        setDrawerEl.style.maxHeight = "none";
        setDrawerEl.style.overflowY = "hidden";
        const idleCap = Math.max(40, drawerBudget);
        idleListEl.style.maxHeight = `${idleCap}px`;
        idleListEl.style.overflowY = idleListNaturalH > idleCap ? "auto" : "hidden";
      }
    }
  }

  const minGuaranteeH = Math.min(
    availScreenMaxH,
    Math.max(HUD_STACK_MIN_H, shellBorderH + pillH + (hasActiveCards ? Math.min(listNaturalH, 96) : 0) + idleBarH)
  );

  return {
    width: targetW,
    height: targetH,
    naturalHeight: naturalTotalH,
    availBelowCssPx: availScreenMaxH,
    capped: needsScrollCap,
    lockTop: true,
    idleOpen: Boolean(hasActiveCards && state.idleDrawerOpen),
    minHeight: Math.ceil(minGuaranteeH),
  };
}

function flushHudResizeNow() {
  if (!isHudMode || state.isUserNativeResizing || !state.hasHydratedServerConfig || !hostBridge) return;
  const sz = computeIntrinsicHudSize();
  if (!sz) return;
  hostBridge.resize(sz.width, sz.height, state.hudPrefs.anchorCorner, {
    lockTop: sz.lockTop,
    idleOpen: sz.idleOpen,
    minHeight: sz.minHeight,
  });
}

function scheduleHudResize() {
  if (!isHudMode || state.isUserNativeResizing) return;
  if (resizeRafId) {
    cancelAnimationFrame(resizeRafId);
    resizeRafId = 0;
  }
  if (resizeFallbackTimerId) {
    clearTimeout(resizeFallbackTimerId);
    resizeFallbackTimerId = 0;
  }
  if (document.hidden || state.edgeHidden) {
    resizeFallbackTimerId = setTimeout(() => {
      resizeFallbackTimerId = 0;
      flushHudResizeNow();
    }, 16);
    return;
  }
  resizeRafId = requestAnimationFrame(() => {
    resizeRafId = 0;
    flushHudResizeNow();
  });
}

function resetCustomHeight() {
  if (hostBridge) {
    hostBridge.clearIdleNativeResizeFlag();
    hostBridge.resetSizeCache();
  }
  state.hudPrefs.customHeight = null;
  el("capsuleUnit").classList.remove("manual-height");
  if (settingsCtrl) settingsCtrl.saveHudPrefs({ customHeight: null }, "reset_auto_height");
  scheduleHudResize();
}

/* ---------- Pin / Hide / Clear / Restore Actions ---------- */
function togglePinConversation(cid) {
  if (!cid) return;
  const list = Array.isArray(state.hudPrefs.pinnedIds) ? state.hudPrefs.pinnedIds.slice() : [];
  const idx = list.indexOf(cid);
  const patch = { pinnedIds: list };
  if (idx >= 0) {
    list.splice(idx, 1);
  } else {
    list.push(cid);
    const hList = Array.isArray(state.hudPrefs.hiddenIds) ? state.hudPrefs.hiddenIds.filter((x) => x !== cid) : [];
    if (hList.length !== (state.hudPrefs.hiddenIds || []).length) {
      state.hudPrefs.hiddenIds = hList;
      patch.hiddenIds = hList;
    }
  }
  state.hudPrefs.pinnedIds = list;
  const cached = dataStore.getCanonicalPayload();
  if (cached) renderMultiTasks(cached, { localOnlyPrefs: true });
  settingsCtrl.saveHudPrefs(patch).finally(() => dataStore.pollNow(true));
}

function hideIdleConversations(cids) {
  const clean = (Array.isArray(cids) ? cids : []).map((x) => String(x || "").trim()).filter(Boolean);
  if (!clean.length) return;
  const pinnedSet = new Set(state.hudPrefs.pinnedIds || []);
  const next = Array.isArray(state.hudPrefs.hiddenIds) ? state.hudPrefs.hiddenIds.slice() : [];
  let added = 0;
  for (const id of clean) {
    if (pinnedSet.has(id) || next.includes(id)) continue;
    next.push(id);
    added++;
  }
  if (!added) return;
  const trimmed = next.slice(-256);
  state.hudPrefs.hiddenIds = trimmed;
  state.lastHiddenCount = Math.max(state.lastHiddenCount + added, trimmed.length);
  const cached = dataStore.getCanonicalPayload();
  if (cached) renderMultiTasks(cached, { localOnlyPrefs: true });
  settingsCtrl.saveHudPrefs({ hiddenIds: trimmed }).finally(() => dataStore.pollNow(true));
}

function clearAllIdleConversations() {
  const unpinned = state.lastIdleCandidates.filter((t) => !t.isPinned);
  let maxTs = Date.now() / 1000;
  for (const t of unpinned) {
    if (t.lastModifiedAt > maxTs) maxTs = t.lastModifiedAt;
  }
  const watermark = Math.ceil(maxTs + 1);
  state.hudPrefs.clearIdleBeforeTs = watermark;
  state.lastHiddenCount = Math.max(state.lastHiddenCount + unpinned.length, unpinned.length);
  const cached = dataStore.getCanonicalPayload();
  if (cached) renderMultiTasks(cached, { localOnlyPrefs: true });
  settingsCtrl.saveHudPrefs({ clearIdleBeforeTs: watermark }).finally(() => dataStore.pollNow(true));
}

function restoreHiddenConversations() {
  state.hudPrefs.hiddenIds = [];
  state.hudPrefs.clearIdleBeforeTs = 0;
  state.lastHiddenCount = 0;
  archivedRecentKeys.clear();
  settingsCtrl.syncSettingControlsUI();
  const cached = dataStore.getCanonicalPayload();
  if (cached) renderMultiTasks(cached, { localOnlyPrefs: true });
  settingsCtrl.saveHudPrefs({ hiddenIds: [], clearIdleBeforeTs: 0 }).finally(() => dataStore.pollNow(true));
}

/* ---------- HUD Capsule Expansion & Icon Mode Controls ---------- */
function syncExpansionStateAfterUserAction() {
  el("settingsDrawer").classList.toggle("open", state.settingsOpen);
  el("pillSettingsBtn").classList.toggle("active", state.settingsOpen);
  if (isHudMode) {
    hostBridge.setEdgeHold(state.lastAlertCount > 0, state.settingsOpen, hostBridge.getCurrentEdgeVisualState());
  }
  const cached = dataStore.getCanonicalPayload();
  if (cached) {
    renderMultiTasks(cached, { localOnlyPrefs: true });
    if (dataStore.isCompactPayload() && !shouldRequestCompact()) {
      dataStore.syncStreamParams();
      dataStore.pollNow(true);
    }
    return;
  }
  const shouldExpand = !isHudMode || Boolean(state.settingsOpen);
  if (isHudMode) {
    const nextVm = shouldExpand ? "stack" : ((state.manualIconMinimized || state.hudPrefs.idleAutoIcon !== false) ? "icon" : "pill");
    if (state.hudPrefs.viewMode !== nextVm) {
      state.hudPrefs.viewMode = nextVm;
      hostBridge.resetSizeCache();
      if (nextVm === "stack") dataStore.setStackDomDirty(false);
      settingsCtrl.saveHudPrefs({ viewMode: nextVm });
    }
    el("capsuleUnit").classList.toggle("expanded", shouldExpand);
    el("capsuleUnit").classList.toggle("mode-icon", nextVm === "icon");
    if (!shouldExpand && !hasNativeWebViewBridge()) el("capsuleUnit").style.height = "";
    scheduleHudResize();
  } else {
    el("capsuleUnit").classList.add("expanded");
  }
  if (dataStore.isCompactPayload() && !shouldRequestCompact()) {
    dataStore.syncStreamParams();
    dataStore.pollNow(true);
  }
}

function enterMinimalIconMode() {
  if (!isHudMode) return;
  state.settingsOpen = false;
  state.manualIdleExpanded = false;
  state.manualIconMinimized = true;
  syncExpansionStateAfterUserAction();
}

function hasHiddenIdleToRestore() {
  const hasHiddenIds = Array.isArray(state.hudPrefs.hiddenIds) && state.hudPrefs.hiddenIds.length > 0;
  const hasClearWatermark = num(state.hudPrefs.clearIdleBeforeTs, 0) > 0;
  return Boolean(state.lastHiddenCount > 0 || hasHiddenIds || hasClearWatermark);
}

function exitMinimalIconMode() {
  if (!isHudMode) return;
  state.manualIconMinimized = false;
  if (state.lastHasActiveCards) {
    state.manualActiveCollapsed = false;
  } else if (state.lastIdleCandidates.length > 0 || state.lastTotalIdleCount > 0 || hasHiddenIdleToRestore()) {
    state.manualIdleExpanded = true;
  } else {
    state.settingsOpen = true;
  }
  syncExpansionStateAfterUserAction();
}

function toggleCapsuleExpandCollapse() {
  if (!isHudMode) return;
  const cu = el("capsuleUnit");
  if (state.hudPrefs.viewMode === "icon") {
    exitMinimalIconMode();
    return;
  }
  if (cu && cu.classList.contains("expanded")) {
    state.settingsOpen = false;
    if (state.lastHasActiveCards) state.manualActiveCollapsed = true;
    else state.manualIdleExpanded = false;
  } else {
    state.manualIconMinimized = false;
    if (state.lastHasActiveCards) state.manualActiveCollapsed = false;
    else if (state.lastIdleCandidates.length > 0 || state.lastTotalIdleCount > 0 || hasHiddenIdleToRestore()) state.manualIdleExpanded = true;
    else state.settingsOpen = true;
  }
  syncExpansionStateAfterUserAction();
}

/* ---------- Global Render Pipeline ---------- */
function renderMultiTasks(payload, opts = {}) {
  if (!payload || typeof payload !== "object") return;
  if (!isHudMode && isZeroSizeHidden(isHudMode)) return;

  const nowSec = opts.localOnlyPrefs ? (Date.now() / 1000) : (num(payload.timestamp, Date.now() / 1000) || (Date.now() / 1000));
  const cfg = payload.config && typeof payload.config === "object" ? payload.config : {};

  if (!opts.localOnlyPrefs && Date.now() > state.configDirtyUntil) {
    if (typeof cfg.stallThresholdSec === "number") {
      state.watchdogConfig.stallThresholdSec = cfg.stallThresholdSec;
    }
  }

  if (!opts.localOnlyPrefs && payload.fastIoStats && typeof payload.fastIoStats === "object") {
    const st = payload.fastIoStats;
    state.fastIoStats.grepCalls = num(st.grepCalls, state.fastIoStats.grepCalls);
    state.fastIoStats.globCalls = num(st.globCalls, state.fastIoStats.globCalls);
    state.fastIoStats.outlineCalls = num(st.outlineCalls, state.fastIoStats.outlineCalls);
    state.fastIoStats.totalCalls = num(st.totalCalls, state.fastIoStats.totalCalls);
    state.fastIoStats.filesScanned = num(st.filesScanned, state.fastIoStats.filesScanned);
    state.fastIoStats.rgCalls = num(st.rgCalls, state.fastIoStats.rgCalls);
  }

  if (!opts.localOnlyPrefs && payload.schemaHealth && typeof payload.schemaHealth === "object") {
    state.schemaHealth = normalizeSchemaHealth(payload.schemaHealth);
  }

  const hw = (payload.hudWindow && typeof payload.hudWindow === "object")
    ? payload.hudWindow
    : ((payload.hudRuntime && typeof payload.hudRuntime === "object") ? payload.hudRuntime : {});
  const cfgHud = cfg.hud && typeof cfg.hud === "object" ? cfg.hud : {};
  if (!opts.localOnlyPrefs) {
    state.hudRuntimeRunning = Boolean(hw.running || hw.visible);
  }

  if (!opts.localOnlyPrefs && (!state.hasHydratedServerConfig || (Date.now() > state.prefsDirtyUntil && !state.isUserNativeResizing))) {
    state.hasHydratedServerConfig = true;
    const src = { ...cfgHud, ...hw };
    if (typeof src.alwaysOnTop === "boolean") state.hudPrefs.alwaysOnTop = src.alwaysOnTop;
    if (typeof src.idleAutoIcon === "boolean") state.hudPrefs.idleAutoIcon = src.idleAutoIcon;
    if (typeof src.edgeAutoHide === "boolean") state.hudPrefs.edgeAutoHide = src.edgeAutoHide;
    if (src.edgeDock === "none" || src.edgeDock === "left" || src.edgeDock === "right") state.hudPrefs.edgeDock = src.edgeDock;
    if (typeof src.opacity === "number" && src.opacity >= 0.5 && src.opacity <= 1) state.hudPrefs.opacity = src.opacity;
    if (typeof src.width === "number" && src.width >= HUD_MIN_WIDTH && src.width <= HUD_MAX_WIDTH) state.hudPrefs.width = Math.round(src.width);
    if (src.customHeight === null || src.customHeight === 0) state.hudPrefs.customHeight = null;
    else if (typeof src.customHeight === "number" && src.customHeight >= HUD_STACK_MIN_H && src.customHeight <= HUD_CUSTOM_MAX_H) state.hudPrefs.customHeight = Math.round(src.customHeight);
    if (src.x === null) state.hudPrefs.x = null;
    else if (isValidHudCoord(src.x)) state.hudPrefs.x = Math.round(src.x);
    if (src.y === null) state.hudPrefs.y = null;
    else if (isValidHudCoord(src.y)) state.hudPrefs.y = Math.round(src.y);
    if (src.physX === null) state.hudPrefs.physX = null;
    else if (isValidPhysCoord(src.physX)) state.hudPrefs.physX = Math.round(src.physX);
    if (src.physY === null) state.hudPrefs.physY = null;
    else if (isValidPhysCoord(src.physY)) state.hudPrefs.physY = Math.round(src.physY);
    if (typeof src.anchorCorner === "string" && src.anchorCorner) state.hudPrefs.anchorCorner = src.anchorCorner;
    if (src.positionsByTopology && typeof src.positionsByTopology === "object" && !Array.isArray(src.positionsByTopology)) {
      state.hudPrefs.positionsByTopology = { ...src.positionsByTopology };
    }
    if (Array.isArray(src.pinnedIds)) state.hudPrefs.pinnedIds = src.pinnedIds.slice();
    if (Array.isArray(src.hiddenIds)) state.hudPrefs.hiddenIds = src.hiddenIds.slice();
    if (typeof src.clearIdleBeforeTs === "number" && Number.isFinite(src.clearIdleBeforeTs) && src.clearIdleBeforeTs >= 0) {
      state.hudPrefs.clearIdleBeforeTs = src.clearIdleBeforeTs;
    }
  }

  const sumRaw = payload.summary && typeof payload.summary === "object" ? payload.summary : null;
  if (!opts.localOnlyPrefs) {
    state.lastHiddenCount = (sumRaw && sumRaw.hiddenCount !== undefined)
      ? Math.max(0, Math.round(num(sumRaw.hiddenCount, 0)))
      : (Array.isArray(state.hudPrefs.hiddenIds) ? state.hudPrefs.hiddenIds.length : 0);
  }

  hostBridge.applyAppearance();
  settingsCtrl.syncSettingControlsUI();

  const rawTasks = Array.isArray(payload.tasks) ? payload.tasks : [];
  const pinnedSet = new Set(state.hudPrefs.pinnedIds || []);
  const hiddenSet = new Set((state.hudPrefs.hiddenIds || []).filter((id) => !pinnedSet.has(id)));
  const clearBeforeTs = num(state.hudPrefs.clearIdleBeforeTs, 0);

  const allTasks = rawTasks
    .map((r) => normalizeTask(r, nowSec, pinnedSet))
    .filter((t) => {
      if (!t.cid) return false;
      if (t.isPinned || t.bucket === "RUNNING" || t.bucket === "ALERT") return true;
      if (hiddenSet.has(t.cid)) return false;
      if (t.bucket === "IDLE" && clearBeforeTs > 0 && (t.lastModifiedAt <= 0 || t.lastModifiedAt <= clearBeforeTs)) return false;
      return true;
    });

  const bucketRank = (t) => (t.bucket === "ALERT" ? 0 : t.isPinned ? 1 : t.bucket === "RUNNING" ? 2 : t.bucket === "RECENT" ? 3 : 4);
  const sorted = allTasks.slice().sort((a, b) => {
    const ra = bucketRank(a);
    const rb = bucketRank(b);
    if (ra !== rb) return ra - rb;
    if (ra <= 2) {
      const ba = a.runBatchStartedAt || 0;
      const bb = b.runBatchStartedAt || 0;
      if (ba !== bb && ba > 0 && bb > 0) return ba - bb;
    }
    if (ra === 3) return (b.justFinishedAt || 0) - (a.justFinishedAt || 0);
    const ma = a.lastModifiedAt || 0;
    const mb = b.lastModifiedAt || 0;
    if (ma !== mb) return mb - ma;
    return a.taskKey.localeCompare(b.taskKey);
  });

  const activeCandidates = [];
  const idleCandidates = [];
  let recentKept = 0;
  let nextRecentExpireMs = 0;

  for (const t of sorted) {
    if (t.bucket === "ALERT" || t.isPinned || t.bucket === "RUNNING") {
      activeCandidates.push(t);
    } else if (t.bucket === "RECENT" && recentKept < 2 && !archivedRecentKeys.has(`${t.taskKey}:${t.justFinishedAt}`)) {
      recentKept++;
      activeCandidates.push(t);
      if (t.justFinishedAt > 0) {
        const exp = Math.round((t.justFinishedAt + 181) * 1000);
        if (nextRecentExpireMs === 0 || exp < nextRecentExpireMs) nextRecentExpireMs = exp;
      }
    } else {
      idleCandidates.push(t);
    }
  }
  dataStore.setEarliestRecentExpireAtMs(nextRecentExpireMs);

  let calcAlert = 0;
  let calcRunning = 0;
  let calcRecent = 0;
  let calcWaitingApproval = 0;
  let liveSum = 0;
  let calcWaitTtft = false;
  let calcAnyGen = false;
  for (const t of allTasks) {
    if (t.bucket === "ALERT") calcAlert++;
    else if (t.bucket === "RUNNING") calcRunning++;
    else if (t.bucket === "RECENT") calcRecent++;
    if (t.hb && t.hb.isWaitingApproval) calcWaitingApproval++;
    const ownLive = t.tokenSpeed.active && t.tokenSpeed.phase !== "waiting_ttft" ? t.tokenSpeed.displayTokensPerSec : 0;
    liveSum += ownLive + t.swarmSummary.liveTokensPerSec;
    if ((t.tokenSpeed.active && t.tokenSpeed.phase === "waiting_ttft") || t.swarmSummary.anyWaitingTtft) calcWaitTtft = true;
    if (t.anyGenerating || (t.tokenSpeed.active && t.tokenSpeed.phase !== "waiting_ttft") || t.swarmSummary.anyGenerating) calcAnyGen = true;
  }

  const calcLiveTps = Math.round(liveSum * 10) / 10;
  const alertCount = sumRaw && sumRaw.alertCount !== undefined ? Math.max(calcAlert, Math.round(num(sumRaw.alertCount, calcAlert))) : calcAlert;
  const runningCount = sumRaw && sumRaw.runningCount !== undefined ? Math.round(num(sumRaw.runningCount, calcRunning)) : calcRunning;
  const recentCount = sumRaw && sumRaw.recentCount !== undefined ? Math.round(num(sumRaw.recentCount, calcRecent)) : calcRecent;
  const waitingApprovalCount = sumRaw && sumRaw.waitingApprovalCount !== undefined
    ? Math.max(calcWaitingApproval, Math.round(num(sumRaw.waitingApprovalCount, calcWaitingApproval)))
    : calcWaitingApproval;
  const totalLiveTps = sumRaw && sumRaw.totalLiveTps !== undefined ? num(sumRaw.totalLiveTps, calcLiveTps) : calcLiveTps;
  const anyGlobalWaitingTtft = sumRaw && sumRaw.anyWaitingTtft !== undefined ? Boolean(sumRaw.anyWaitingTtft) : calcWaitTtft;
  const anyGlobalGenerating = sumRaw && sumRaw.anyGenerating !== undefined ? Boolean(sumRaw.anyGenerating) : calcAnyGen;
  const summaryIdleCount = (sumRaw && sumRaw.idleCount !== undefined)
    ? Math.round(num(sumRaw.idleCount, 0))
    : idleCandidates.length;
  const isCompactPayload = Boolean(payload.compact || dataStore.isCompactPayload());
  const totalTaskCount = (!isCompactPayload && allTasks.length > 0)
    ? allTasks.length
    : Math.max(allTasks.length, alertCount + runningCount + recentCount + summaryIdleCount);

  state.lastIdleCandidates = idleCandidates;
  state.lastTotalIdleCount = Math.max(idleCandidates.length, summaryIdleCount);
  const hasActiveCards = activeCandidates.length > 0 || (isCompactPayload && (runningCount > 0 || alertCount > 0));

  if (prevHadActiveCards !== hasActiveCards) {
    state.manualIdleExpanded = false;
    state.manualActiveCollapsed = false;
    if (hasActiveCards) {
      state.manualIconMinimized = false;
    }
    prevHadActiveCards = hasActiveCards;
  }
  if (alertCount > 0 && alertCount > prevAlertCount) {
    state.manualIconMinimized = false;
    state.manualActiveCollapsed = false;
  }
  prevAlertCount = alertCount;
  const canShowHiddenRestore = hasHiddenIdleToRestore();
  if (state.lastTotalIdleCount === 0 && !canShowHiddenRestore) {
    state.manualIdleExpanded = false;
  }
  state.lastHasActiveCards = hasActiveCards;

  // Embedded mode is ALWAYS directly expanded without wrapper placeholder
  const showActiveStack = isHudMode
    ? Boolean(hasActiveCards && !state.manualActiveCollapsed && !state.manualIconMinimized)
    : Boolean(hasActiveCards);
  const showIdleStandalone = isHudMode
    ? Boolean(!hasActiveCards && ((state.manualIdleExpanded && (state.lastTotalIdleCount > 0 || canShowHiddenRestore)) || (state.settingsOpen && canShowHiddenRestore)) && !state.manualIconMinimized)
    : Boolean(!hasActiveCards);
  const shouldBeExpanded = !isHudMode || Boolean(state.settingsOpen || showActiveStack || showIdleStandalone);
  const isIconMode = Boolean(
    isHudMode &&
    !shouldBeExpanded &&
    (state.manualIconMinimized || (!hasActiveCards && state.hudPrefs.idleAutoIcon !== false))
  );
  const isCollapsed = isHudMode && !shouldBeExpanded;

  state.lastRunningCount = runningCount;
  state.lastAlertCount = alertCount;
  state.lastWaitingApprovalCount = waitingApprovalCount;

  /* Anti-Flicker Hold for Global Live TPS */
  const nowWallMs = Date.now();
  let displayLiveTps = totalLiveTps;
  let displayWaitingTtft = anyGlobalWaitingTtft;
  let displayAnyGenerating = anyGlobalGenerating;

  if (totalLiveTps > 0) {
    clearAntiFlickerTimer();
    heldGlobalLiveTps = totalLiveTps;
    heldGlobalLiveAtMs = nowWallMs;
    heldDropPolls = 0;
    displayWaitingTtft = false;
    displayAnyGenerating = false;
  } else if (runningCount <= 0) {
    clearAntiFlickerTimer();
    heldGlobalLiveTps = 0;
    heldGlobalLiveAtMs = 0;
    heldDropPolls = 0;
  } else if (heldGlobalLiveTps > 0) {
    const elapsedSinceLive = nowWallMs - heldGlobalLiveAtMs;
    const canHoldDrop =
      elapsedSinceLive >= 0 &&
      elapsedSinceLive < GLOBAL_TPS_HOLD_MS &&
      heldDropPolls < 2 &&
      (!anyGlobalWaitingTtft || heldDropPolls < 1);
    if (canHoldDrop) {
      if (!opts.localOnlyPrefs) heldDropPolls++;
      displayLiveTps = heldGlobalLiveTps;
      displayWaitingTtft = false;
      displayAnyGenerating = false;
      if (antiFlickerTimerId === null) {
        const remMs = Math.max(30, GLOBAL_TPS_HOLD_MS - elapsedSinceLive + 20);
        antiFlickerTimerId = setTimeout(() => {
          antiFlickerTimerId = null;
          heldGlobalLiveTps = 0;
          heldGlobalLiveAtMs = 0;
          heldDropPolls = 0;
          const cached = dataStore.getCanonicalPayload();
          if (cached) {
            renderMultiTasks(cached, { localOnlyPrefs: true });
            dataStore.refreshPollInterval();
            syncTickTimer();
            syncCalmAnimationFreeze();
          }
        }, remMs);
      }
    } else {
      clearAntiFlickerTimer();
      heldGlobalLiveTps = 0;
      heldGlobalLiveAtMs = 0;
      heldDropPolls = 0;
    }
  }

  state.lastHasLiveStream = Boolean(displayLiveTps > 0 || displayWaitingTtft || displayAnyGenerating);

  if (isHudMode) {
    const nextVm = shouldBeExpanded ? "stack" : (isIconMode ? "icon" : "pill");
    if (state.hudPrefs.viewMode !== nextVm) {
      state.hudPrefs.viewMode = nextVm;
      hostBridge.resetSizeCache();
      if (nextVm === "stack") dataStore.setStackDomDirty(false);
      settingsCtrl.saveHudPrefs({ viewMode: nextVm });
    }
    hostBridge.setEdgeHold(alertCount > 0, state.settingsOpen, hostBridge.getCurrentEdgeVisualState());
  }

  /* Update Unified Capsule / Top Bar */
  const capsuleUnit = el("capsuleUnit");
  capsuleUnit.classList.add("visible");
  capsuleUnit.classList.toggle("expanded", shouldBeExpanded);
  capsuleUnit.classList.toggle("mode-icon", isIconMode);
  capsuleUnit.classList.toggle("is-running", runningCount > 0);
  capsuleUnit.classList.toggle("has-global-approval", waitingApprovalCount > 0);
  capsuleUnit.classList.toggle("has-global-alert", alertCount > 0);
  hostBridge.applyEdgeStripVisuals();
  if (!shouldBeExpanded && !isIconMode && isHudMode && !hasNativeWebViewBridge()) {
    capsuleUnit.style.height = "";
  }

  const connDotEl = el("connDot");
  if (connDotEl) {
    connDotEl.classList.toggle("alert", !state.isConnOffline && alertCount > 0);
    connDotEl.classList.toggle("approval", !state.isConnOffline && alertCount === 0 && waitingApprovalCount > 0);
  }

  const pill = el("pillShell");
  pill.classList.toggle("idle-dim", isCollapsed && !isIconMode && alertCount === 0 && waitingApprovalCount === 0 && runningCount === 0);
  el("pillDot").className = "pill-dot" + (
    alertCount > 0
      ? " alert"
      : (waitingApprovalCount > 0 ? " approval" : (runningCount > 0 ? " running" : ""))
  );

  const alertTag = el("pillAlertTag");
  const approvalTag = el("pillApprovalTag");
  const statusTextEl = el("pillStatusText");
  let pillStatusStr = "";
  let showAlertTag = false;
  let showApprovalTag = false;

  if (alertCount > 0 && runningCount > 0) {
    pillStatusStr = `${runningCount} 运行`;
    showAlertTag = true;
    showApprovalTag = waitingApprovalCount > 0;
  } else if (alertCount > 0) {
    pillStatusStr = `⚠️ ${alertCount} 待处理`;
    showApprovalTag = waitingApprovalCount > 0;
  } else if (waitingApprovalCount > 0) {
    if (runningCount > waitingApprovalCount) {
      pillStatusStr = `${runningCount} 运行`;
    } else {
      pillStatusStr = "";
    }
    showApprovalTag = true;
  } else if (runningCount > 0) {
    pillStatusStr = `${runningCount} 运行中`;
  } else {
    pillStatusStr = `全部空闲 (${totalTaskCount})`;
  }

  if (pillStatusStr) {
    statusTextEl.style.display = "inline";
    setTextIfChanged(statusTextEl, pillStatusStr);
  } else {
    statusTextEl.style.display = "none";
    setTextIfChanged(statusTextEl, "");
  }

  if (showAlertTag) {
    setTextIfChanged(alertTag, `⚠️ ${alertCount}`);
    alertTag.classList.add("visible");
  } else {
    alertTag.classList.remove("visible");
  }

  if (showApprovalTag) {
    setTextIfChanged(approvalTag, waitingApprovalCount > 1 ? `⏸ ${waitingApprovalCount} 待审批` : "⏸ 待审批");
    approvalTag.classList.add("visible");
  } else {
    approvalTag.classList.remove("visible");
  }

  // Header Denoising: hide 0.0 tok/s completely when idle/inactive
  const tpsGroupEl = el("pillTpsGroup");
  const tpsValEl = el("pillTpsVal");
  const showGlobalTps = Boolean(displayLiveTps > 0 || displayWaitingTtft || displayAnyGenerating);
  if (showGlobalTps) {
    const valStr = displayLiveTps > 0
      ? `${fmtRate(displayLiveTps)} tok/s`
      : (displayWaitingTtft ? "等待首字" : "生成中");
    const cls = displayLiveTps > 0 ? "pill-tps-group active" : "pill-tps-group waiting";
    tpsGroupEl.style.display = "inline-flex";
    if (tpsGroupEl.className !== cls) tpsGroupEl.className = cls;
    setTextIfChanged(tpsValEl, valStr);
  } else {
    tpsGroupEl.style.display = "none";
    if (tpsGroupEl.className !== "pill-tps-group") tpsGroupEl.className = "pill-tps-group";
    setTextIfChanged(tpsValEl, "");
  }

  if (isHudMode) {
    const brandEl = el("pillBrandMini");
    const summaryTip = pillStatusStr || (showApprovalTag ? approvalTag.textContent : "");
    const iconTip = isIconMode
      ? `Flow Pilot · ${summaryTip}${displayLiveTps > 0 ? " · " + fmtRate(displayLiveTps) + " tok/s" : ""}（单击展开，拖动可贴边隐藏）`
      : "单击缩为最小图标";
    if (brandEl && brandEl.title !== iconTip) brandEl.title = iconTip;
    if (isIconMode && pill.title !== iconTip) pill.title = iconTip;
    else if (!isIconMode && pill.title) pill.title = "";
  }

  /* Short-Circuit when HUD is Collapsed (pill / icon mode) */
  if (isCollapsed) {
    if (!showActiveStack) {
      el("stackScroll").style.display = "none";
      cardsCtrl.clearAllCards();
      cardsCtrl.renderIdleListDom(false, false);
    }
    dataStore.setStackDomDirty(showActiveStack);
    timerRegistry.clear();
    syncTickTimer();
    syncCalmAnimationFreeze();
    dataStore.refreshPollInterval();
    dataStore.syncStreamParams();
    scheduleHudResize();
    return;
  }

  /* Expanded Rendering (HUD Stack or Direct Embedded Sidebar) */
  dataStore.setStackDomDirty(false);
  settingsCtrl.renderFastIoStatusUI();

  el("stackScroll").style.display = showActiveStack ? "block" : "none";
  if (showActiveStack) {
    cardsCtrl.syncActiveCards(activeCandidates);
  } else {
    cardsCtrl.clearAllCards();
  }

  cardsCtrl.renderIdleListDom(showActiveStack, showIdleStandalone);

  syncTickTimer();
  syncCalmAnimationFreeze();
  dataStore.refreshPollInterval();
  dataStore.syncStreamParams();
  scheduleHudResize();

  if (dataStore.isCompactPayload() && !shouldRequestCompact()) {
    dataStore.pollNow(true);
  }
}

/* ---------- Instantiate Controllers ---------- */
dataStore = createDataStore({
  isHudMode,
  getShouldCompact: shouldRequestCompact,
  getHintConversationId: () => state.hostConversationId,
  getAdaptiveContext: () => ({
    hasLiveStream: state.lastHasLiveStream,
    runningCount: state.lastRunningCount,
    alertCount: state.lastAlertCount,
  }),
  isSleeping: () => isZeroSizeHidden(isHudMode),
  onPayload: (data) => {
    renderMultiTasks(data);
  },
  onUnchanged: (cached) => {
    if (heldGlobalLiveTps > 0 && (Date.now() - heldGlobalLiveAtMs) >= GLOBAL_TPS_HOLD_MS) {
      clearAntiFlickerTimer();
      heldGlobalLiveTps = 0;
      heldGlobalLiveAtMs = 0;
      heldDropPolls = 0;
      renderMultiTasks(cached, { localOnlyPrefs: true });
    }
    syncTickTimer();
    syncCalmAnimationFreeze();
  },
  onConnectionChange: (offline, errMsg) => {
    state.isConnOffline = offline;
    const dot = el("connDot");
    if (dot) {
      dot.classList.toggle("offline", offline);
      dot.title = offline ? `连接重试中: ${errMsg}` : "实时流运行正常";
    }
    if (hostBridge) {
      hostBridge.applyEdgeStripVisuals();
      if (isHudMode) {
        hostBridge.setEdgeHold(state.lastAlertCount > 0, state.settingsOpen, hostBridge.getCurrentEdgeVisualState());
      }
    }
  },
  onAuthExpired: () => {
    const dot = el("connDot");
    if (dot) dot.title = "认证令牌已过期，请刷新面板";
  },
});

hostBridge = createHostBridge({
  isHudMode,
  el,
  state,
  urlParams,
  computeIntrinsicHudSize,
  scheduleHudResize,
  saveHudPrefs: (patch, action) => settingsCtrl && settingsCtrl.saveHudPrefs(patch, action),
  syncSettingControlsUI: () => settingsCtrl && settingsCtrl.syncSettingControlsUI(),
  resetCustomHeight,
  syncTickTimer,
  syncCalmAnimationFreeze,
  onNeedFullResync: () => {
    if (dataStore.isCompactPayload() && !shouldRequestCompact()) {
      dataStore.syncStreamParams();
      dataStore.pollNow(true);
    }
  },
});

settingsCtrl = createSettingsController({
  isHudMode,
  el,
  state,
  hostBridge,
  applyAppearance: () => hostBridge.applyAppearance(),
  resetCustomHeight,
  onAfterLocalPrefsChange: () => {
    const cached = dataStore.getCanonicalPayload();
    if (cached) renderMultiTasks(cached, { localOnlyPrefs: true });
  },
  onSyncExpansionAfterUserAction: syncExpansionStateAfterUserAction,
  onResync: (force) => dataStore.pollNow(force),
  showToast,
});

cardsCtrl = createCardsController({
  isHudMode,
  el,
  state,
  timerRegistry,
  hostBridge,
  scheduleHudResize,
  syncTickTimer,
  togglePinConversation,
  hideIdleConversations,
  onDismissRecent: (task) => {
    if (archivedRecentKeys.size > 128) {
      archivedRecentKeys.delete(archivedRecentKeys.values().next().value);
    }
    archivedRecentKeys.add(`${task.taskKey}:${task.justFinishedAt}`);
    apiFetch("/api/hud", {
      method: "POST",
      body: JSON.stringify({ action: "dismiss_recent", conversationId: task.cid }),
    }).catch(() => {});
  },
  onResync: (force) => dataStore.pollNow(force),
  onBoostFastPoll: (ms) => dataStore.boostFastPoll(ms),
  showToast,
});

settingsCtrl.bindEvents();

/* ---------- Bind HUD Resize Handles & Pill Interactions ---------- */
if (isHudMode) {
  let lastResizeEdgeDownAt = 0;
  let lastResizeEdgeDownName = "";
  el("resizeLayer").querySelectorAll("[data-resize-edge]").forEach((handleEl) => {
    const edge = handleEl.getAttribute("data-resize-edge") || "";
    const isVerticalResetEdge = ["s", "se", "sw"].includes(edge);
    handleEl.addEventListener("mousedown", (e) => {
      if (e.button !== 0) return;
      e.preventDefault();
      e.stopPropagation();
      const now = Date.now();
      if (isVerticalResetEdge && (e.detail >= 2 || (lastResizeEdgeDownName === edge && now - lastResizeEdgeDownAt < 360))) {
        lastResizeEdgeDownAt = 0;
        lastResizeEdgeDownName = "";
        resetCustomHeight();
        return;
      }
      lastResizeEdgeDownAt = now;
      lastResizeEdgeDownName = edge;
      hostBridge.startResize(edge);
    });
    if (isVerticalResetEdge) {
      handleEl.addEventListener("dblclick", (e) => {
        e.preventDefault();
        e.stopPropagation();
        resetCustomHeight();
      });
    }
  });

  const pillEl = el("pillShell");
  if (pillEl) {
    let lastMouseUpHandledAt = 0;
    let lastDragTriggeredAt = 0;

    const handlePillTap = (startedOnBrand) => {
      if (state.edgeHidden) return;
      if (state.hudPrefs.viewMode === "icon") {
        exitMinimalIconMode();
        return;
      }
      if (startedOnBrand) {
        enterMinimalIconMode();
        return;
      }
      toggleCapsuleExpandCollapse();
    };

    pillEl.addEventListener("mousedown", (e) => {
      if (e.button !== 0) return;
      if (e.target instanceof Element && e.target.closest("[data-no-drag]")) return;
      const downX = e.screenX;
      const downY = e.screenY;
      const startedOnBrand = Boolean(e.target instanceof Element && e.target.closest("#pillBrandMini"));
      let dragged = false;
      const cleanup = () => {
        window.removeEventListener("mousemove", onMove);
        window.removeEventListener("mouseup", onUp);
      };
      const onMove = (ev) => {
        if ((ev.buttons & 1) === 0) {
          cleanup();
          return;
        }
        if (Math.hypot(ev.screenX - downX, ev.screenY - downY) >= 4) {
          dragged = true;
          lastDragTriggeredAt = Date.now();
          cleanup();
          hostBridge.dragMove();
        }
      };
      const onUp = (ev) => {
        cleanup();
        if (ev.button === 0 && !dragged && Math.hypot(ev.screenX - downX, ev.screenY - downY) < 4) {
          if (!(ev.target instanceof Element && ev.target.closest("[data-no-drag]"))) {
            lastMouseUpHandledAt = Date.now();
            handlePillTap(startedOnBrand);
          }
        }
      };
      window.addEventListener("mousemove", onMove);
      window.addEventListener("mouseup", onUp);
    });

    pillEl.addEventListener("click", (e) => {
      if (e.target instanceof Element && e.target.closest("[data-no-drag]")) return;
      if (Date.now() - lastMouseUpHandledAt < 250 || Date.now() - lastDragTriggeredAt < 400) return;
      const clickedBrand = Boolean(e.target instanceof Element && e.target.closest("#pillBrandMini"));
      handlePillTap(clickedBrand);
    });
  }

  window.addEventListener("resize", () => {
    if (state.isUserNativeResizing || state.hudPrefs.viewMode !== "stack") return;
    if (state.edgeAnimPhase === "hiding" || state.edgeAnimPhase === "expanding" || state.edgeAnimPhase === "prepareExpand") return;
    scheduleHudResize();
  });

  window.__FP_RECOMPUTE_HUD_SIZE__ = () => {
    const sz = computeIntrinsicHudSize();
    if (sz) {
      hostBridge.resize(sz.width, sz.height, state.hudPrefs.anchorCorner, {
        lockTop: sz.lockTop,
        idleOpen: sz.idleOpen,
        minHeight: sz.minHeight,
      });
    }
    return sz;
  };

  if (typeof ResizeObserver === "function") {
    const ro = new ResizeObserver(() => {
      if (!state.isUserNativeResizing && state.settingsOpen && state.hudPrefs.viewMode === "stack" && !document.hidden) {
        scheduleHudResize();
      }
    });
    ro.observe(el("settingsDrawer"));
  }
}

/* ---------- Idle Drawer & List Click Delegation ---------- */
el("idleToggleBtn").addEventListener("click", () => {
  state.idleDrawerOpen = !state.idleDrawerOpen;
  cardsCtrl.renderIdleListDom(
    isHudMode ? Boolean(state.lastHasActiveCards && !state.manualActiveCollapsed) : Boolean(state.lastHasActiveCards),
    isHudMode ? Boolean(!state.lastHasActiveCards && state.manualIdleExpanded && state.lastTotalIdleCount > 0) : Boolean(!state.lastHasActiveCards)
  );
  scheduleHudResize();
  if (state.idleDrawerOpen && dataStore.isCompactPayload()) {
    dataStore.syncStreamParams();
    dataStore.pollNow(true);
  }
});

el("idleList").addEventListener("click", (e) => {
  if (!(e.target instanceof Element)) return;
  const restoreBtn = e.target.closest("[data-action='restore-hidden']");
  if (restoreBtn) {
    e.stopPropagation();
    restoreHiddenConversations();
    return;
  }
  const clearBtn = e.target.closest("[data-action='clear-all-idle']");
  if (clearBtn) {
    e.stopPropagation();
    clearAllIdleConversations();
    return;
  }
  const hideBtn = e.target.closest("[data-hide-cid]");
  if (hideBtn) {
    e.stopPropagation();
    hideIdleConversations([hideBtn.getAttribute("data-hide-cid") || ""]);
    return;
  }
  const pinBtn = e.target.closest("[data-pin-cid]");
  if (pinBtn) {
    e.stopPropagation();
    togglePinConversation(pinBtn.getAttribute("data-pin-cid") || "");
    return;
  }
  const row = e.target.closest(".idle-item");
  if (row && row.dataset.cid) {
    focusTarget(row.dataset.cid, "conversation", { isHudMode, hostBridge, showToast });
  }
});

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && state.settingsOpen) {
    state.settingsOpen = false;
    syncExpansionStateAfterUserAction();
  }
});

/* ---------- 0x0 Prewarmed Embedded Sleep + /api/cmd Bridge ---------- */
let cmdBridge = null;

function syncEmbeddedSleepState() {
  if (isHudMode) return;
  const nextSleep = isZeroSizeHidden(isHudMode);
  if (nextSleep === sleeping) return;
  sleeping = nextSleep;
  if (sleeping) {
    // Suspend all /api/events data SSE, /api/tasks polling, and timers; keep only /api/cmd open
    dataStore.pause();
    stopTickTimer();
    clearAntiFlickerTimer();
    syncCalmAnimationFreeze();
  } else {
    syncCalmAnimationFreeze();
    dataStore.resume(true);
    syncTickTimer();
  }
}

if (!isHudMode) {
  cmdBridge = createEmbeddedCommandBridge({
    onConversationChange: (nextCid) => {
      if (nextCid !== state.hostConversationId) {
        state.hostConversationId = nextCid;
        if (isZeroSizeHidden(isHudMode)) return;
        dataStore.boostFastPoll(2500);
        dataStore.syncStreamParams();
        const cached = dataStore.getCanonicalPayload();
        if (cached) renderMultiTasks(cached, { localOnlyPrefs: true });
        dataStore.pollNow(true);
      }
    },
  });
  window.addEventListener("resize", syncEmbeddedSleepState);
}

document.addEventListener("visibilitychange", () => {
  if (!isHudMode) {
    syncEmbeddedSleepState();
    return;
  }
  syncTickTimer();
  syncCalmAnimationFreeze();
  dataStore.refreshPollInterval();
  if (!document.hidden) {
    if (!dataStore.isSseConnected()) {
      dataStore.connectEventStream();
    }
    scheduleHudResize();
    dataStore.pollNow(false);
  }
});

window.addEventListener("focus", () => {
  if (!isHudMode && isZeroSizeHidden(isHudMode)) return;
  if (Date.now() - dataStore.getLastPollCompletedAt() > 450) {
    dataStore.pollNow(false);
  }
});

window.addEventListener("pagehide", () => {
  hostBridge.flushPendingBoundsSaves(true);
});

window.addEventListener("beforeunload", () => {
  hostBridge.flushPendingBoundsSaves(true);
  dataStore.closeEventStream();
  if (cmdBridge) cmdBridge.close();
});

/* ---------- Boot ---------- */
el("capsuleUnit").classList.add("visible");
el("capsuleUnit").classList.toggle("expanded", !isHudMode);
hostBridge.applyAppearance();
settingsCtrl.syncSettingControlsUI();
settingsCtrl.renderFastIoStatusUI();
syncCalmAnimationFreeze();

if (!isHudMode && sleeping) {
  // Prewarmed 0x0 SIDEBAR: stay asleep (0 data SSE / 0 polling); only /api/cmd listens
  dataStore.pause();
} else {
  dataStore.pollNow(true);
  dataStore.connectEventStream();
}
