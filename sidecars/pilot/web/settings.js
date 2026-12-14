/* Flow Pilot v4.0.0 — Slim Settings Drawer & Real Fast I/O Statistics */

import { HUD_STACK_MIN_H, clamp, num, setTextIfChanged } from "./formatters.js";
import { apiFetch } from "./state_store.js";

export function createSettingsController({
  isHudMode,
  el,
  state,
  hostBridge,
  applyAppearance,
  resetCustomHeight,
  onAfterLocalPrefsChange,
  onSyncExpansionAfterUserAction,
  onResync,
  showToast,
}) {
  // Configure static visibility by mode
  el("alwaysOnTopRow").style.display = isHudMode ? "flex" : "none";
  el("idleAutoIconRow").style.display = isHudMode ? "flex" : "none";
  el("edgeAutoHideRow").style.display = isHudMode ? "flex" : "none";
  el("opacityRow").style.display = isHudMode ? "flex" : "none";
  el("heightModeRow").style.display = isHudMode ? "flex" : "none";
  el("dockBackBtn").style.display = isHudMode ? "inline-flex" : "none";
  el("popOutHudBtn").style.display = !isHudMode ? "inline-flex" : "none";
  if (!isHudMode) {
    el("pillBrandMini").removeAttribute("title");
  }

  function renderFastIoStatusUI() {
    const st = state.fastIoStats;
    const grepCnt = Math.round(num(st.grepCalls, 0));
    const globCnt = Math.round(num(st.globCalls, 0));
    const outlineCnt = Math.round(num(st.outlineCalls, 0));
    const rgCnt = Math.round(num(st.rgCalls, 0));
    const filesScanned = Math.round(num(st.filesScanned, 0));
    const totalCnt = Math.max(
      Math.round(num(st.totalCalls, 0)),
      grepCnt + globCnt + outlineCnt
    );

    const txt = el("fastIoText");
    const badge = el("fastIoTotalBadge");
    const rgPart = rgCnt > 0 ? ` · rg ${rgCnt}` : "";
    const html = `Fast I/O · <span class="fastio-sub">检索 ${grepCnt} · 目录 ${globCnt} · 大纲 ${outlineCnt}${rgPart}</span>`;
    if (txt && txt.dataset.lastHtml !== html) {
      txt.innerHTML = html;
      txt.dataset.lastHtml = html;
    }
    if (badge) {
      setTextIfChanged(badge, `${totalCnt} 次`);
      badge.classList.toggle("zero", totalCnt <= 0);
    }
    const row = el("fastIoStatusRow");
    if (row) {
      const tip = `Fast I/O 累计调用 ${totalCnt} 次（检索 ${grepCnt} · 目录 ${globCnt} · 大纲 ${outlineCnt} · rg ${rgCnt} · 扫描 ${filesScanned} 文件）`;
      if (row.title !== tip) row.title = tip;
    }
  }

  function syncSettingControlsUI() {
    el("toggleAlwaysOnTop").classList.toggle("on", Boolean(state.hudPrefs.alwaysOnTop));
    el("toggleAlwaysOnTop").setAttribute("aria-checked", String(Boolean(state.hudPrefs.alwaysOnTop)));

    const autoIconOn = state.hudPrefs.idleAutoIcon !== false;
    el("toggleIdleAutoIcon").classList.toggle("on", autoIconOn);
    el("toggleIdleAutoIcon").setAttribute("aria-checked", String(autoIconOn));

    const edgeHideOn = state.hudPrefs.edgeAutoHide !== false;
    el("toggleEdgeAutoHide").classList.toggle("on", edgeHideOn);
    el("toggleEdgeAutoHide").setAttribute("aria-checked", String(edgeHideOn));

    const isManualH = typeof state.hudPrefs.customHeight === "number" && state.hudPrefs.customHeight >= HUD_STACK_MIN_H;
    const resetBtn = el("resetHeightBtn");
    resetBtn.classList.toggle("is-manual", isManualH);
    setTextIfChanged(
      resetBtn,
      isManualH ? `↕ 恢复自适应高度 (${Math.round(state.hudPrefs.customHeight)}px)` : "↕ 自适应伸缩中"
    );

    el("thresholdGroup").querySelectorAll(".seg-btn").forEach((b) => {
      b.classList.toggle("active", Number(b.dataset.sec) === Number(state.watchdogConfig.stallThresholdSec));
    });

    const pctVal = Math.round((Number(state.hudPrefs.opacity) || 0.97) * 100);
    if (document.activeElement !== el("opacitySlider")) el("opacitySlider").value = String(pctVal);
    setTextIfChanged(el("opacityVal"), `${pctVal}%`);

    // Embedded drawer bottom actions & compact top bar HUD toggle
    if (!isHudMode) {
      const running = Boolean(state.hudRuntimeRunning);
      el("popOutHudBtn").style.display = running ? "none" : "inline-flex";
      el("embedResetPosBtn").style.display = running ? "inline-flex" : "none";
      el("embedAutoFitBtn").style.display = running ? "inline-flex" : "none";
      el("dockBackBtn").style.display = running ? "inline-flex" : "none";

      const hudBar = el("embedHudBar");
      const flashBtn = el("embedHudFlashBtn");
      const toggleBtn = el("embedHudToggleBtn");
      if (hudBar) hudBar.style.display = "inline-flex";
      if (flashBtn) flashBtn.style.display = running ? "inline-flex" : "none";
      if (toggleBtn) {
        toggleBtn.classList.toggle("primary", !running);
        setTextIfChanged(toggleBtn, running ? "↙ 收回" : "⧉ 悬浮窗");
        toggleBtn.title = running ? "收回桌面悬浮窗" : "弹出桌面悬浮窗";
      }
    }
  }

  async function saveWatchdogConfig(patch) {
    Object.assign(state.watchdogConfig, patch);
    state.configDirtyUntil = Date.now() + 1800;
    syncSettingControlsUI();
    try {
      await apiFetch("/api/config", { method: "POST", body: JSON.stringify(patch) });
    } catch (_) {}
  }

  async function saveHudPrefs(patch, action = "update_prefs") {
    Object.assign(state.hudPrefs, patch);
    state.prefsDirtyUntil = Date.now() + 1800;
    applyAppearance();
    syncSettingControlsUI();
    try {
      await apiFetch("/api/hud", {
        method: "POST",
        body: JSON.stringify({ ...patch, prefs: patch, action }),
      });
    } catch (_) {}
  }

  async function openDesktopHud() {
    state.prefsDirtyUntil = Date.now() + 2000;
    state.hudPrefs.enabled = true;
    try {
      await apiFetch("/api/hud", {
        method: "POST",
        body: JSON.stringify({
          action: "open",
          enabled: true,
          source: "sidebar_popout",
          prefs: { enabled: true },
        }),
      });
      onResync(true);
    } catch (_) {
      if (typeof showToast === "function") showToast("启动桌面悬浮窗失败");
    }
  }

  async function dockBackToSidebar() {
    state.prefsDirtyUntil = Date.now() + 2200;
    state.hudPrefs.enabled = false;
    state.hudRuntimeRunning = false;
    syncSettingControlsUI();
    try {
      await apiFetch("/api/hud", {
        method: "POST",
        body: JSON.stringify({
          action: "close",
          enabled: false,
          source: isHudMode ? "hud_drawer" : "sidebar_dock",
          prefs: { enabled: false },
        }),
      });
    } catch (_) {}
    if (isHudMode) hostBridge.close();
    else onResync(true);
  }

  function bindEvents() {
    el("pillSettingsBtn").addEventListener("click", (e) => {
      e.stopPropagation();
      state.settingsOpen = !state.settingsOpen;
      onSyncExpansionAfterUserAction();
    });

    el("resetHeightBtn").addEventListener("click", () => resetCustomHeight());
    el("dockBackBtn").addEventListener("click", dockBackToSidebar);
    el("popOutHudBtn").addEventListener("click", openDesktopHud);

    el("embedHudToggleBtn").addEventListener("click", (e) => {
      e.stopPropagation();
      if (state.hudRuntimeRunning) dockBackToSidebar();
      else openDesktopHud();
    });

    el("embedHudFlashBtn").addEventListener("click", (e) => {
      e.stopPropagation();
      apiFetch("/api/hud", { method: "POST", body: JSON.stringify({ action: "flash" }) }).catch(() => {});
    });

    el("embedResetPosBtn").addEventListener("click", () => {
      apiFetch("/api/hud", { method: "POST", body: JSON.stringify({ action: "reset_position" }) }).catch(() => {});
    });

    el("embedAutoFitBtn").addEventListener("click", () => {
      saveHudPrefs({ customHeight: null }, "reset_auto_height");
    });

    const bindSwitchKey = (switchEl, handler) => {
      switchEl.addEventListener("click", handler);
      switchEl.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          handler();
        }
      });
    };

    bindSwitchKey(el("toggleAlwaysOnTop"), () => {
      const next = !state.hudPrefs.alwaysOnTop;
      hostBridge.setTopMost(next);
      saveHudPrefs({ alwaysOnTop: next });
    });

    bindSwitchKey(el("toggleIdleAutoIcon"), () => {
      const next = !(state.hudPrefs.idleAutoIcon !== false);
      state.hudPrefs.idleAutoIcon = next;
      if (!next && !state.lastHasActiveCards && !state.manualIconMinimized) {
        state.hudPrefs.viewMode = "pill";
      }
      saveHudPrefs({ idleAutoIcon: next });
      onAfterLocalPrefsChange();
    });

    bindSwitchKey(el("toggleEdgeAutoHide"), () => {
      const next = !(state.hudPrefs.edgeAutoHide !== false);
      state.hudPrefs.edgeAutoHide = next;
      hostBridge.setEdgeAutoHide(next);
      const patch = next ? { edgeAutoHide: true } : { edgeAutoHide: false, edgeDock: "none" };
      if (!next) {
        state.edgeDockLive = "none";
        state.edgeHidden = false;
        hostBridge.applyEdgeStripVisuals();
        hostBridge.applyEdgeSlidePhase("expanded", "none", 0, state.edgeAnimSeq);
      }
      saveHudPrefs(patch);
    });

    el("thresholdGroup").querySelectorAll(".seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        saveWatchdogConfig({ stallThresholdSec: Number(btn.dataset.sec) || 0 });
      });
    });

    let opacityDebounce = null;
    el("opacitySlider").addEventListener("input", (ev) => {
      const val = clamp(Number(ev.target.value) || 97, 72, 100) / 100;
      state.hudPrefs.opacity = val;
      state.prefsDirtyUntil = Date.now() + 1800;
      setTextIfChanged(el("opacityVal"), `${Math.round(val * 100)}%`);
      applyAppearance();
      if (opacityDebounce) clearTimeout(opacityDebounce);
      opacityDebounce = setTimeout(() => {
        opacityDebounce = null;
        saveHudPrefs({ opacity: val });
      }, 280);
    });
  }

  return {
    renderFastIoStatusUI,
    syncSettingControlsUI,
    saveWatchdogConfig,
    saveHudPrefs,
    bindEvents,
  };
}
