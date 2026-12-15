/* Flow Pilot v4.1.0 — Task Cards, Subagent Rows (Direct Focus) & Idle History List */

import {
  clamp,
  computeNativeRetryRemainingSec,
  esc,
  fmtDuration,
  fmtElapsed,
  fmtK,
  fmtNativeRetryText,
  fmtRate,
  fmtResetShort,
  fmtShortToolName,
  fmtTok,
  isActiveFgRootTool,
  num,
  setTextIfChanged,
  shortCid,
} from "./formatters.js";
import { apiFetch } from "./state_store.js";
import { focusTarget } from "./bridge.js";
import { bindTreeStopButton, disarmTreeStop, renderCardDrawer } from "./drawer.js";

function clearTimerPrefix(timerRegistry, prefix) {
  for (const k of Array.from(timerRegistry.keys())) {
    if (k.startsWith(prefix)) timerRegistry.delete(k);
  }
}

export function applySwarmHeaderSpeedBadge(node, sepNode, liveRate, waitingTtft, anyGenerating = false, runningCount = 0) {
  node.className = "speed-badge";
  if (liveRate > 0) {
    node.style.display = "inline-flex";
    if (sepNode) sepNode.style.display = "inline";
    node.classList.add("active");
    setTextIfChanged(node, `⚡ ${fmtRate(liveRate)} tok/s`);
  } else if (waitingTtft) {
    node.style.display = "inline-flex";
    if (sepNode) sepNode.style.display = "inline";
    node.classList.add("waiting");
    setTextIfChanged(node, "⚡ 等待首字");
  } else if (anyGenerating) {
    node.style.display = "inline-flex";
    if (sepNode) sepNode.style.display = "inline";
    node.classList.add("waiting");
    setTextIfChanged(node, "⚡ 生成中");
  } else if (runningCount > 0) {
    node.style.display = "inline-flex";
    if (sepNode) sepNode.style.display = "inline";
    node.classList.add("waiting-sub");
    setTextIfChanged(node, "⚙ 执行中");
  } else {
    // Denoised: hide 0.0 tok/s when completely idle
    node.style.display = "none";
    if (sepNode) sepNode.style.display = "none";
    setTextIfChanged(node, "");
  }
}

export function applyCardRow2Speed(node, task) {
  const ts = task.tokenSpeed;
  const hb = task.hb || {};
  const hbState = String(hb.state || "").toLowerCase();
  node.className = "speed-badge";
  node.style.display = "inline-flex";

  // 1. Live streaming (including thinking & silent thinking)
  if (ts.active) {
    if (ts.phase === "thinking") {
      const thinkSec = ts.thinkingElapsedSec > 0 ? ts.thinkingElapsedSec : ts.elapsedGenSec;
      if (ts.isSilentThinking) {
        node.classList.add("silent-thinking");
        setTextIfChanged(node, `🧠 静默推理 ${fmtElapsed(thinkSec)} ▾`);
      } else {
        node.classList.add(ts.displayTokensPerSec > 0 ? "active" : "waiting");
        setTextIfChanged(node, `🧠 思考 ${fmtElapsed(thinkSec)} ▾`);
      }
      return;
    }
    const rate = ts.displayTokensPerSec;
    if (rate <= 0) {
      node.classList.add("waiting");
      const phaseLbl = ts.phase === "waiting_ttft" ? "等待首字" : (ts.phaseLabel || "生成中");
      const waitLabel = ts.elapsedGenSec >= 5
        ? `⚡ ${phaseLbl} ${fmtElapsed(ts.elapsedGenSec)} ▾`
        : `⚡ ${phaseLbl} ▾`;
      setTextIfChanged(node, waitLabel);
    } else {
      node.classList.add("active");
      setTextIfChanged(node, `⚡ ${fmtRate(rate)} tok/s ▾`);
    }
    return;
  }

  // 2. Native retry countdown
  if (hb.nativeRetry) {
    const rem = computeNativeRetryRemainingSec(hb.nativeRetry);
    node.classList.add("retrying-wait");
    setTextIfChanged(node, `${fmtNativeRetryText(hb.nativeRetry, rem)} ▾`);
    return;
  }

  // 3. Waiting approval (amber)
  if (hb.isWaitingApproval || hbState === "waiting_approval") {
    node.classList.add("waiting-approval");
    setTextIfChanged(node, hb.subagentWaitingApprovalCount > 0 ? "⏸ 子代理待审批 ▾" : "⏸ 等待审批 ▾");
    return;
  }

  // 4. Active foreground tool
  if (isActiveFgRootTool(task)) {
    node.classList.add("waiting-sub");
    const shortTool = fmtShortToolName(hb.toolName);
    const elSec = num(hb.elapsedSec, 0);
    setTextIfChanged(node, elSec >= 1 ? `⚙ ${shortTool} ${fmtElapsed(elSec)} ▾` : `⚙ ${shortTool} ▾`);
    return;
  }

  // 5. Subagents running
  if (task.swarmSummary.runningCount > 0) {
    node.classList.add("waiting-sub");
    setTextIfChanged(node, "⏸ 等待子代理 ▾");
    return;
  }

  // 6. Background script / schedule
  const bgScript = hb.bgScript;
  if (hbState === "running_bg_script" && bgScript) {
    node.classList.add("waiting-sub");
    const bgElapsed = bgScript.startedAt > 0 ? Math.max(0, (Date.now() / 1000) - bgScript.startedAt) : bgScript.elapsedSec;
    if (bgScript.kind === "schedule") {
      if (bgScript.durationSec > 0) {
        const rem = Math.max(0, Math.ceil(bgScript.durationSec - bgElapsed));
        setTextIfChanged(node, rem > 0 ? `⏱ 定时等待 ${fmtElapsed(rem)} ▾` : "⏱ 即将触发 ▾");
      } else {
        setTextIfChanged(node, bgElapsed >= 1 ? `⏱ 定时等待 ${fmtElapsed(bgElapsed)} ▾` : "⏱ 定时等待 ▾");
      }
      return;
    }
    const bgPrefix = bgScript.kind === "workflow" ? "⚙ 工作流" : "⚙ 后台脚本";
    setTextIfChanged(node, bgElapsed >= 1 ? `${bgPrefix} ${fmtElapsed(bgElapsed)} ▾` : `${bgPrefix} ▾`);
    return;
  }

  if (hb.isRunning) {
    node.classList.add("waiting-sub");
    setTextIfChanged(node, "⚙ 执行中 ▾");
    return;
  }

  const histRate = ts.avgTokensPerSec > 0 ? ts.avgTokensPerSec : ts.displayTokensPerSec;
  if (ts.hasHistory && histRate > 0) {
    node.classList.add("history");
    setTextIfChanged(node, `${fmtRate(histRate)} tok/s ▾`);
    return;
  }

  // Denoised: hide empty speed badge when idle with no history
  node.style.display = "none";
  setTextIfChanged(node, "");
}

function applySubBeeSpeedBadge(node, sub) {
  const ts = sub.tokenSpeed;
  const histRate = ts.avgTokensPerSec > 0 ? ts.avgTokensPerSec : ts.displayTokensPerSec;
  node.className = "speed-badge";
  if (sub.isWaitingApproval && !sub.hasError) {
    node.style.display = "inline-flex";
    node.classList.add("waiting-approval");
    setTextIfChanged(node, "⏸ 待审批");
    return;
  }
  if (sub.running && ts.active) {
    node.style.display = "inline-flex";
    if (ts.phase === "thinking") {
      const thinkSec = ts.thinkingElapsedSec > 0 ? ts.thinkingElapsedSec : ts.elapsedGenSec;
      if (ts.isSilentThinking) {
        node.classList.add("silent-thinking");
        setTextIfChanged(node, `🧠 静默推理 ${fmtElapsed(thinkSec)}`);
      } else {
        node.classList.add(ts.displayTokensPerSec > 0 ? "active" : "waiting");
        setTextIfChanged(node, `🧠 思考 ${fmtElapsed(thinkSec)}`);
      }
      return;
    }
    const liveRate = ts.displayTokensPerSec;
    if (liveRate <= 0) {
      node.classList.add("waiting");
      const phaseLbl = ts.phase === "waiting_ttft" ? "等待首字" : (ts.phaseLabel || "生成中");
      const waitLabel = ts.elapsedGenSec >= 5
        ? `⚡ ${phaseLbl} ${fmtElapsed(ts.elapsedGenSec)}`
        : `⚡ ${phaseLbl}`;
      setTextIfChanged(node, waitLabel);
    } else {
      node.classList.add("active");
      setTextIfChanged(node, `⚡ ${fmtRate(liveRate)} tok/s`);
    }
    return;
  }
  if (histRate > 0) {
    node.style.display = "inline-flex";
    node.classList.add("history");
    setTextIfChanged(node, `${fmtRate(histRate)} tok/s`);
    return;
  }
  if (sub.running) {
    node.style.display = "inline-flex";
    node.classList.add("empty");
    setTextIfChanged(node, "执行中");
  } else {
    node.style.display = "none";
    setTextIfChanged(node, "");
  }
}

export function createCardsController({
  isHudMode,
  el,
  state,
  timerRegistry,
  hostBridge,
  scheduleHudResize,
  syncTickTimer,
  togglePinConversation,
  hideIdleConversations,
  onDismissRecent,
  onResync,
  onBoostFastPoll,
  showToast,
}) {
  const cardRecords = new Map();

  function renderCardRow2Text(rec) {
    const t = rec.task;
    if (!t) return;
    const { ctxReadout, ctxPct, ctxTok, speedBadge } = rec.refs;
    const hb = t.hb || {};
    const hbState = String(hb.state || "").toLowerCase();

    ctxPct.style.display = "inline";
    ctxTok.style.display = "inline";
    const hasCtx = Boolean(t.ctxHasData || t.used > 0);
    const hasMax = t.max > 0;
    ctxReadout.className = "ctx-readout" + (hasCtx && hasMax ? (t.pct >= 90 ? " crit" : t.pct >= 75 ? " warn" : "") : "");
    setTextIfChanged(ctxPct, hasCtx && hasMax ? `${t.pct.toFixed(1)}%` : "--");
    const maxStr = hasMax ? fmtK(t.max) : "--";
    setTextIfChanged(ctxTok, hasCtx ? `${fmtK(t.used)} / ${maxStr}` : `-- / ${maxStr}`);
    applyCardRow2Speed(speedBadge, t);

    const speedTimerKey = `speed:${rec.taskKey}`;
    const ts = t.tokenSpeed;
    if (ts.active && ts.phase === "thinking") {
      const thinkSec = ts.thinkingElapsedSec > 0 ? ts.thinkingElapsedSec : ts.elapsedGenSec;
      const prefix = ts.isSilentThinking ? "🧠 静默推理" : "🧠 思考";
      timerRegistry.set(speedTimerKey, {
        el: speedBadge,
        baseSec: thinkSec,
        syncedAtMs: performance.now(),
        format: (sec) => `${prefix} ${fmtElapsed(sec)} ▾`,
      });
    } else if (ts.active && ts.displayTokensPerSec <= 0) {
      const phaseLbl = ts.phase === "waiting_ttft" ? "等待首字" : (ts.phaseLabel || "生成中");
      timerRegistry.set(speedTimerKey, {
        el: speedBadge,
        baseSec: ts.elapsedGenSec,
        syncedAtMs: performance.now(),
        format: (sec) => (sec >= 5 ? `⚡ ${phaseLbl} ${fmtElapsed(sec)} ▾` : `⚡ ${phaseLbl} ▾`),
      });
    } else if (!ts.active && hb.nativeRetry) {
      const nr = hb.nativeRetry;
      const initialRem = computeNativeRetryRemainingSec(nr);
      timerRegistry.set(speedTimerKey, {
        el: speedBadge,
        baseSec: 0,
        syncedAtMs: performance.now(),
        format: (elapsed) => {
          const rem = nr.retryAt > 0
            ? computeNativeRetryRemainingSec(nr)
            : Math.max(0, Math.ceil(initialRem - elapsed));
          return `${fmtNativeRetryText(nr, rem)} ▾`;
        },
      });
    } else if (!ts.active && (hb.isWaitingApproval || hbState === "waiting_approval")) {
      timerRegistry.delete(speedTimerKey);
    } else if (!ts.active && isActiveFgRootTool(t)) {
      const shortTool = fmtShortToolName(hb.toolName);
      timerRegistry.set(speedTimerKey, {
        el: speedBadge,
        baseSec: num(hb.elapsedSec, 0),
        syncedAtMs: performance.now(),
        format: (sec) => (sec >= 1 ? `⚙ ${shortTool} ${fmtElapsed(sec)} ▾` : `⚙ ${shortTool} ▾`),
      });
    } else if (!ts.active && t.swarmSummary.runningCount > 0) {
      timerRegistry.delete(speedTimerKey);
    } else if (!ts.active && t.swarmSummary.runningCount <= 0 && hbState === "running_bg_script" && hb.bgScript) {
      const bg = hb.bgScript;
      const bgBaseSec = bg.startedAt > 0 ? Math.max(0, (Date.now() / 1000) - bg.startedAt) : bg.elapsedSec;
      if (bg.kind === "schedule") {
        const bgDur = num(bg.durationSec, 0);
        timerRegistry.set(speedTimerKey, {
          el: speedBadge,
          baseSec: bgBaseSec,
          syncedAtMs: performance.now(),
          format: (sec) => {
            if (bgDur > 0) {
              const rem = Math.max(0, Math.ceil(bgDur - sec));
              return rem > 0 ? `⏱ 定时等待 ${fmtElapsed(rem)} ▾` : "⏱ 即将触发 ▾";
            }
            return sec >= 1 ? `⏱ 定时等待 ${fmtElapsed(sec)} ▾` : "⏱ 定时等待 ▾";
          },
        });
      } else {
        const bgPrefix = bg.kind === "workflow" ? "⚙ 工作流" : "⚙ 后台脚本";
        timerRegistry.set(speedTimerKey, {
          el: speedBadge,
          baseSec: bgBaseSec,
          syncedAtMs: performance.now(),
          format: (sec) => (sec >= 1 ? `${bgPrefix} ${fmtElapsed(sec)} ▾` : `${bgPrefix} ▾`),
        });
      }
    } else {
      timerRegistry.delete(speedTimerKey);
    }
  }

  function createSubRowNode(rec, subCid) {
    const wrap = document.createElement("div");
    wrap.className = "sub-item";
    wrap.dataset.subCid = subCid;
    // Clicking subagent row focuses the subagent conversation directly
    wrap.innerHTML =
      `<div class="sub-row">` +
        `<div class="sub-left"><span class="sub-dot"></span><span class="sub-name"></span><span class="sub-stage"><span class="sub-stage-lbl"></span><span class="sub-timer-wrap" style="display:none"> · <span class="sub-timer mono-num">0.0s</span></span></span></div>` +
        `<div class="sub-meter"><div class="sub-meter-fill" style="width:0%"></div></div>` +
        `<button class="sub-wake-btn" type="button">⚡ 唤醒</button>` +
        `<span class="speed-badge empty"></span>` +
      `</div>` +
      `<div class="sub-hint" style="display:none;" role="status" aria-live="polite"></div>`;

    const rowEl = wrap.querySelector(".sub-row");
    const dotEl = wrap.querySelector(".sub-dot");
    const nameEl = wrap.querySelector(".sub-name");
    const stageEl = wrap.querySelector(".sub-stage");
    const stageLblEl = wrap.querySelector(".sub-stage-lbl");
    const timerWrapEl = wrap.querySelector(".sub-timer-wrap");
    const timerEl = wrap.querySelector(".sub-timer");
    const meterWrapEl = wrap.querySelector(".sub-meter");
    const meterFillEl = wrap.querySelector(".sub-meter-fill");
    const wakeEl = wrap.querySelector(".sub-wake-btn");
    const spdEl = wrap.querySelector(".speed-badge");
    const hintEl = wrap.querySelector(".sub-hint");

    const node = {
      wrap,
      rowEl,
      dotEl,
      nameEl,
      stageEl,
      stageLblEl,
      timerWrapEl,
      timerEl,
      meterWrapEl,
      meterFillEl,
      wakeEl,
      spdEl,
      hintEl,
      hintTimerId: null,
      sub: null,
    };

    // Direct jump to subagent conversation on click
    rowEl.addEventListener("click", (e) => {
      if (e.target instanceof Element && e.target.closest("button")) return;
      const targetCid = (node.sub && node.sub.conversationId) || subCid;
      if (targetCid && !targetCid.startsWith("idx_")) {
        focusTarget(targetCid, "conversation", { isHudMode, hostBridge, showToast });
      }
    });

    wakeEl.addEventListener("click", async (e) => {
      e.stopPropagation();
      if (!rec.task || wakeEl.disabled) return;
      wakeEl.disabled = true;
      const isFgStall = Boolean(node.sub && node.sub.isStalled && node.sub.runningStepIndex >= 0);
      const isSubBgStall = Boolean(node.sub && node.sub.isStalled && node.sub.runningStepIndex < 0 && node.sub.bgScript && node.sub.bgScript.isStalled);
      let body;
      if (isFgStall) {
        body = { lsInstanceId: rec.task.lsInstanceId, conversationId: subCid, mode: "cancel_step", stepIndex: node.sub.runningStepIndex };
      } else if (isSubBgStall) {
        const bgIdx = node.sub.bgScript.stepIndex;
        body = (bgIdx !== null && bgIdx >= 0)
          ? { lsInstanceId: rec.task.lsInstanceId, conversationId: subCid, mode: "cancel_step", stepIndex: bgIdx, killBackgroundTasks: true }
          : { lsInstanceId: rec.task.lsInstanceId, conversationId: subCid, mode: "cancel_invocation", killBackgroundTasks: true };
      } else {
        body = { lsInstanceId: rec.task.lsInstanceId, conversationId: subCid, mode: "wake" };
      }
      const showSubHint = (msg, durationMs = 5500) => {
        if (node.hintTimerId !== null) clearTimeout(node.hintTimerId);
        setTextIfChanged(hintEl, msg);
        hintEl.classList.add("visible");
        hintEl.style.display = "block";
        scheduleHudResize();
        node.hintTimerId = setTimeout(() => {
          node.hintTimerId = null;
          hintEl.classList.remove("visible");
          hintEl.style.display = "none";
          setTextIfChanged(hintEl, "");
          scheduleHudResize();
        }, durationMs);
      };
      try {
        const res = await apiFetch("/api/heal", {
          method: "POST",
          body: JSON.stringify(body),
        });
        if (res && res.ok === false) {
          if (res.error === "already_running") {
            showSubHint("仍在运行/重试中，请先点击中断步骤");
          } else if (res.message || res.error) {
            showSubHint(String(res.message || res.error), 4500);
          }
        } else {
          if (node.hintTimerId !== null) {
            clearTimeout(node.hintTimerId);
            node.hintTimerId = null;
          }
          hintEl.classList.remove("visible");
          hintEl.style.display = "none";
          onBoostFastPoll(2400);
        }
        onResync(true);
      } catch (err) {
        const errData = err && err.data && typeof err.data === "object" ? err.data : null;
        if (
          (err && err.status === 409) ||
          (errData && errData.error === "already_running") ||
          String((err && err.message) || "") === "already_running"
        ) {
          showSubHint("仍在运行/重试中，请先点击中断步骤");
        }
      } finally {
        setTimeout(() => { wakeEl.disabled = false; }, 600);
      }
    });

    return node;
  }

  function ensureInactiveToggleNode(rec) {
    if (rec.inactiveToggleEl) return rec.inactiveToggleEl;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "sub-inactive-toggle";
    btn.innerHTML = `<span class="sub-inactive-toggle-left"></span><span class="sub-inactive-toggle-right"></span>`;
    rec.inactiveToggleEl = btn;
    rec.inactiveLabelEl = btn.querySelector(".sub-inactive-toggle-left");
    rec.inactiveRightEl = btn.querySelector(".sub-inactive-toggle-right");
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      rec.inactiveSubsExpanded = !rec.inactiveSubsExpanded;
      renderCardSubagents(rec);
      scheduleHudResize();
    });
    return btn;
  }

  function renderCardSubagents(rec) {
    const t = rec.task;
    const { subSection, swarmBar, swarmBadge, swarmMeta, swarmSep, swarmSpeed, swarmChevron, subList } = rec.refs;
    const subs = t ? t.subs : [];

    clearTimerPrefix(timerRegistry, `sub:${rec.taskKey}:`);

    if (subs.length === 0) {
      subSection.classList.remove("visible");
      return;
    }
    subSection.classList.add("visible");

    const ss = t.swarmSummary;
    const hasActiveSub = ss.runningCount > 0 || ss.waitingApprovalCount > 0;
    if (!rec.swarmUserToggled) {
      rec.swarmExpanded = hasActiveSub;
    }
    if (!hasActiveSub) {
      rec.inactiveSubsExpanded = false;
    }

    swarmBar.classList.add("visible");
    setTextIfChanged(swarmBadge, ss.isSwarm ? "🐝 蜂群合计" : "🤖 子代理");
    swarmBadge.classList.toggle("is-clickable", Boolean(ss.isSwarm));
    swarmBadge.title = ss.isSwarm ? "点击打开蜂群看板" : "";

    let metaLabel = ` · ${ss.runningCount}/${subs.length} 运行`;
    if (ss.waitingApprovalCount > 0) metaLabel += ` · ⏸${ss.waitingApprovalCount} 待审批`;
    if (ss.errorCount > 0) metaLabel += ` · ⚠️${ss.errorCount} 异常`;
    if (t.tokenUsage.subNetTokens > 0) metaLabel += ` · ${fmtTok(t.tokenUsage.subNetTokens)}`;
    setTextIfChanged(swarmMeta, metaLabel);

    applySwarmHeaderSpeedBadge(swarmSpeed, swarmSep, ss.liveTokensPerSec, ss.anyWaitingTtft, ss.anyGenerating, ss.runningCount);
    setTextIfChanged(swarmChevron, rec.swarmExpanded ? "▴" : "▾");

    let activeSubs = [];
    let inactiveSubs = [];
    let showInactiveFoldRow = false;
    let visibleSubs = [];

    if (!rec.swarmExpanded) {
      visibleSubs = subs.filter((s) => s.hasError || s.isWaitingApproval);
    } else if (hasActiveSub) {
      for (const s of subs) {
        if (s.running || s.hasError || s.isWaitingApproval) activeSubs.push(s);
        else inactiveSubs.push(s);
      }
      showInactiveFoldRow = inactiveSubs.length > 0;
      visibleSubs = rec.inactiveSubsExpanded ? activeSubs.concat(inactiveSubs) : activeSubs;
    } else {
      visibleSubs = subs;
    }

    if (visibleSubs.length === 0 && !showInactiveFoldRow) {
      subList.style.display = "none";
      return;
    }
    subList.style.display = "flex";

    let maxBeeRate = 20;
    for (const s of visibleSubs) {
      const r = s.tokenSpeed.active ? s.tokenSpeed.displayTokensPerSec : s.tokenSpeed.avgTokensPerSec;
      if (r > maxBeeRate) maxBeeRate = r;
    }

    const nowPerf = performance.now();
    const activeIds = new Set();
    const orderedNodes = [];

    const bindSubNode = (sub, idx) => {
      const scid = sub.conversationId || `idx_${idx}`;
      activeIds.add(scid);
      let sNode = rec.subNodes.get(scid);
      if (!sNode) {
        sNode = createSubRowNode(rec, scid);
        rec.subNodes.set(scid, sNode);
      }
      sNode.sub = sub;

      const ts = sub.tokenSpeed;
      const isApproval = Boolean(sub.isWaitingApproval && !sub.hasError);
      const isStreaming = sub.running && ts.active && !isApproval;

      sNode.rowEl.classList.toggle("has-error", sub.hasError);
      sNode.rowEl.classList.toggle("is-waiting-approval", isApproval);
      sNode.rowEl.classList.toggle("is-streaming", isStreaming);
      sNode.rowEl.classList.toggle("is-running", sub.running && !isStreaming && !isApproval);

      sNode.dotEl.className = "sub-dot " + (sub.hasError ? "error" : (isApproval ? "approval" : (isStreaming ? "streaming" : (sub.running ? "running" : "waiting"))));
      setTextIfChanged(sNode.nameEl, sub.name);
      const rowTip = `${sub.name} (${sub.modelLabel}) · 点击跳转`;
      if (sNode.rowEl.title !== rowTip) sNode.rowEl.title = rowTip;

      if (sub.hasError) {
        const reason = sub.errorReason || sub.currentTool || "异常中断";
        sNode.stageLblEl.style.display = "inline";
        setTextIfChanged(sNode.stageLblEl, `· ${reason}`);
        const subWakeLabel = (sub.isStalled && sub.runningStepIndex >= 0)
          ? "⏹ 中断"
          : ((sub.isStalled && sub.runningStepIndex < 0 && sub.bgScript && sub.bgScript.isStalled) ? "终止后台" : "⚡ 唤醒");
        setTextIfChanged(sNode.wakeEl, subWakeLabel);
        if (sub.isStalled && sub.elapsedSec > 0) {
          sNode.timerWrapEl.style.display = "inline";
          setTextIfChanged(sNode.timerEl, fmtDuration(sub.elapsedSec));
          timerRegistry.set(`sub:${rec.taskKey}:${scid}`, {
            el: sNode.timerEl,
            baseSec: sub.elapsedSec,
            syncedAtMs: nowPerf,
          });
        } else {
          sNode.timerWrapEl.style.display = "none";
        }
        sNode.meterWrapEl.style.display = "none";
        sNode.spdEl.style.display = "none";
      } else {
        sNode.meterWrapEl.style.display = "block";
        if (isStreaming) {
          const effRate = ts.displayTokensPerSec;
          const barPct = effRate > 0 ? clamp((effRate / maxBeeRate) * 100, 10, 100) : 16;
          sNode.meterFillEl.style.width = `${barPct.toFixed(0)}%`;
          sNode.meterWrapEl.classList.remove("ctx-warn", "ctx-crit");
          const tip = effRate > 0 ? `实时速率 ${fmtRate(effRate)} tok/s` : (ts.phaseLabel || "等待首字");
          if (sNode.meterWrapEl.title !== tip) sNode.meterWrapEl.title = tip;
        } else {
          const subHasCtx = Boolean(sub.context && (sub.context.hasData || sub.context.used > 0));
          const subHasMax = Boolean(sub.context && sub.context.max > 0);
          const ctxPct = (subHasCtx && subHasMax) ? clamp(num(sub.context && sub.context.percent, 0), 0, 100) : 0;
          const barPct = ctxPct > 0 ? clamp(ctxPct, 6, 100) : 0;
          sNode.meterFillEl.style.width = `${barPct.toFixed(0)}%`;
          sNode.meterWrapEl.classList.toggle("ctx-crit", subHasCtx && subHasMax && ctxPct >= 90);
          sNode.meterWrapEl.classList.toggle("ctx-warn", subHasCtx && subHasMax && ctxPct >= 75 && ctxPct < 90);
          const subMaxStr = subHasMax ? fmtK(sub.context.max) : "--";
          const tip = subHasCtx
            ? `上下文占用 ${subHasMax ? `${ctxPct.toFixed(1)}%` : "--"} (${fmtK(sub.context.used)}/${subMaxStr})`
            : `上下文待采集 (--/${subMaxStr})`;
          if (sNode.meterWrapEl.title !== tip) sNode.meterWrapEl.title = tip;
        }

        if (sub.running) {
          const stageWord = isStreaming ? ts.phaseLabel : (sub.currentTool || "执行中");
          sNode.stageLblEl.style.display = "inline";
          setTextIfChanged(sNode.stageLblEl, `· ${stageWord}`);
          sNode.timerWrapEl.style.display = "inline";
          setTextIfChanged(sNode.timerEl, fmtDuration(sub.elapsedSec));
          timerRegistry.set(`sub:${rec.taskKey}:${scid}`, {
            el: sNode.timerEl,
            baseSec: sub.elapsedSec,
            syncedAtMs: nowPerf,
          });
        } else {
          sNode.stageLblEl.style.display = "none";
          setTextIfChanged(sNode.stageLblEl, "");
          sNode.timerWrapEl.style.display = "none";
        }

        applySubBeeSpeedBadge(sNode.spdEl, sub);
        if (sub.running && ts.active && ts.phase === "thinking") {
          const thinkSec = ts.thinkingElapsedSec > 0 ? ts.thinkingElapsedSec : ts.elapsedGenSec;
          const prefix = ts.isSilentThinking ? "🧠 静默推理" : "🧠 思考";
          timerRegistry.set(`sub:${rec.taskKey}:spd:${scid}`, {
            el: sNode.spdEl,
            baseSec: thinkSec,
            syncedAtMs: nowPerf,
            format: (sec) => `${prefix} ${fmtElapsed(sec)}`,
          });
        } else if (sub.running && ts.active && ts.displayTokensPerSec <= 0) {
          const phaseLbl = ts.phase === "waiting_ttft" ? "等待首字" : (ts.phaseLabel || "生成中");
          timerRegistry.set(`sub:${rec.taskKey}:spd:${scid}`, {
            el: sNode.spdEl,
            baseSec: ts.elapsedGenSec,
            syncedAtMs: nowPerf,
            format: (sec) => (sec >= 5 ? `⚡ ${phaseLbl} ${fmtElapsed(sec)}` : `⚡ ${phaseLbl}`),
          });
        }
      }

      orderedNodes.push(sNode.wrap);
    };

    if (showInactiveFoldRow) {
      activeSubs.forEach((sub, idx) => bindSubNode(sub, idx));
      const toggleBtn = ensureInactiveToggleNode(rec);
      let inactiveTok = 0;
      for (const s of inactiveSubs) inactiveTok += num(s.tokenUsage && s.tokenUsage.netTokens, 0);
      const tokPart = inactiveTok > 0 ? ` · ${fmtTok(inactiveTok)}` : "";
      setTextIfChanged(rec.inactiveLabelEl, `已结束 / 待命 ${inactiveSubs.length} 个${tokPart}`);
      setTextIfChanged(rec.inactiveRightEl, rec.inactiveSubsExpanded ? "收起 ▴" : "展开 ▾");
      toggleBtn.setAttribute("aria-expanded", String(Boolean(rec.inactiveSubsExpanded)));
      orderedNodes.push(toggleBtn);
      if (rec.inactiveSubsExpanded) {
        inactiveSubs.forEach((sub, idx) => bindSubNode(sub, activeSubs.length + idx));
      }
    } else {
      if (rec.inactiveToggleEl && rec.inactiveToggleEl.parentNode === subList) {
        subList.removeChild(rec.inactiveToggleEl);
      }
      visibleSubs.forEach((sub, idx) => bindSubNode(sub, idx));
    }

    orderedNodes.forEach((domNode, i) => {
      const curChild = subList.children[i];
      if (curChild !== domNode) {
        subList.insertBefore(domNode, curChild || null);
      }
    });

    for (const [scid, sNode] of Array.from(rec.subNodes.entries())) {
      if (!activeIds.has(scid)) {
        if (sNode.wrap.parentNode === subList) subList.removeChild(sNode.wrap);
        if (!subs.some((s) => s.conversationId === scid)) {
          if (sNode.hintTimerId !== null) clearTimeout(sNode.hintTimerId);
          rec.subNodes.delete(scid);
        }
      }
    }
  }

  function createCardRecord(taskKey) {
    const root = el("taskCardTpl").content.firstElementChild.cloneNode(true);
    const q = (role) => root.querySelector(`[data-role="${role}"]`);
    const refs = {
      root,
      titleWrap: q("titleWrap"),
      wsBadge: q("wsBadge"),
      title: q("title"),
      modelBadge: q("modelBadge"),
      quotaBadge: q("quotaBadge"),
      branchBadge: q("branchBadge"),
      usageChip: q("usageChip"),
      pinBtn: q("pinBtn"),
      hideRecentBtn: q("hideRecentBtn"),
      ctxReadout: q("ctxReadout"),
      ctxPct: q("ctxPct"),
      ctxTok: q("ctxTok"),
      speedBadge: q("speedBadge"),
      barHit: q("barHit"),
      barTrack: q("barTrack"),
      segSys: q("segSys"),
      segExt: q("segExt"),
      segTools: q("segTools"),
      segChat: q("segChat"),
      drawerWrap: q("drawerWrap"),
      drawerBox: q("drawerBox"),
      drawerContent: q("drawerContent"),
      treeStopRow: q("treeStopRow"),
      treeStopBtn: q("treeStopBtn"),
      stepRow: q("stepRow"),
      stepWarnIcon: q("stepWarnIcon"),
      stepDot: q("stepDot"),
      stepLabel: q("stepLabel"),
      stepTimerWrap: q("stepTimerWrap"),
      stepElapsed: q("stepElapsed"),
      wakeBtn: q("wakeBtn"),
      cancelBtn: q("cancelBtn"),
      stepHint: q("stepHint"),
      subSection: q("subSection"),
      swarmBar: q("swarmBar"),
      swarmLeft: q("swarmLeft"),
      swarmBadge: q("swarmBadge"),
      swarmMeta: q("swarmMeta"),
      swarmSep: q("swarmSep"),
      swarmSpeed: q("swarmSpeed"),
      swarmChevron: q("swarmChevron"),
      subList: q("subList"),
    };

    const rec = {
      taskKey,
      refs,
      task: null,
      drawerMode: "",
      swarmExpanded: false,
      swarmUserToggled: false,
      inactiveSubsExpanded: false,
      inactiveToggleEl: null,
      inactiveLabelEl: null,
      inactiveRightEl: null,
      subNodes: new Map(),
      hintText: "",
      hintExpiresAt: 0,
      hintTimerId: null,
      forceStopArmUntil: 0,
      forceStopTickId: null,
      forceStopTimeoutId: null,
      forceStopBusy: false,
    };

    const toggleDrawer = (mode) => {
      rec.drawerMode = rec.drawerMode === mode ? "" : mode;
      renderCardDrawer(rec, state.schemaHealth);
      scheduleHudResize();
      setTimeout(() => scheduleHudResize(), 170);
      if (rec.drawerMode) {
        setTimeout(() => {
          const sc = el("stackScroll");
          if (refs.drawerWrap.isConnected && sc && sc.scrollHeight > sc.clientHeight + 2) {
            refs.drawerWrap.scrollIntoView({ block: "nearest", behavior: "smooth" });
          }
        }, 90);
      }
    };

    refs.drawerWrap.addEventListener("transitionend", () => {
      scheduleHudResize();
    });

    bindTreeStopButton(rec, { onResync, showToast, scheduleHudResize });

    // One-click focus on card title in BOTH HUD and Embedded modes
    refs.titleWrap.addEventListener("click", () => {
      if (rec.task && rec.task.cid) {
        focusTarget(rec.task.cid, "conversation", { isHudMode, hostBridge, showToast });
      }
    });

    refs.pinBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      if (rec.task) togglePinConversation(rec.task.cid);
    });

    refs.hideRecentBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      if (rec.task) {
        onDismissRecent(rec.task);
        hideIdleConversations([rec.task.cid]);
      }
    });

    refs.barHit.addEventListener("click", () => toggleDrawer("ctx"));
    refs.usageChip.addEventListener("click", () => toggleDrawer("ctx"));
    refs.speedBadge.addEventListener("click", () => toggleDrawer("speed"));

    refs.stepRow.addEventListener("click", (e) => {
      if (e.target instanceof Element && e.target.closest("button")) return;
      if (rec.task && (rec.task.hb.hasAlert || rec.task.hb.isStalled)) toggleDrawer("alert");
    });

    const clearStepHint = () => {
      if (rec.hintTimerId !== null) {
        clearTimeout(rec.hintTimerId);
        rec.hintTimerId = null;
      }
      const hadHint = Boolean(rec.hintText || refs.stepHint.classList.contains("visible"));
      rec.hintText = "";
      rec.hintExpiresAt = 0;
      refs.stepHint.classList.remove("visible");
      refs.stepHint.style.display = "none";
      setTextIfChanged(refs.stepHint, "");
      if (hadHint) scheduleHudResize();
    };

    const showStepHint = (msg, durationMs = 5500) => {
      const clean = String(msg || "").trim();
      if (!clean) {
        clearStepHint();
        return;
      }
      if (rec.hintTimerId !== null) clearTimeout(rec.hintTimerId);
      rec.hintText = clean;
      rec.hintExpiresAt = Date.now() + durationMs;
      setTextIfChanged(refs.stepHint, clean);
      refs.stepHint.classList.add("visible");
      refs.stepHint.style.display = "block";
      scheduleHudResize();
      rec.hintTimerId = setTimeout(() => {
        rec.hintTimerId = null;
        clearStepHint();
      }, durationMs);
    };

    rec.clearStepHint = clearStepHint;
    rec.showStepHint = showStepHint;

    const bindRescue = (btn, buildPayload) => {
      btn.addEventListener("click", async (e) => {
        e.stopPropagation();
        if (!rec.task || btn.disabled) return;
        const origLabel = btn.textContent;
        btn.disabled = true;
        btn.textContent = "处理中…";
        const extra = buildPayload(rec.task);
        const payload = { lsInstanceId: rec.task.lsInstanceId, conversationId: rec.task.cid, ...extra };
        try {
          const res = await apiFetch("/api/heal", { method: "POST", body: JSON.stringify(payload) });
          if (res && res.ok === false) {
            if (res.error === "already_running") {
              showStepHint("仍在运行/重试中，请先点击中断步骤");
            } else if (res.message || res.error) {
              showStepHint(String(res.message || res.error), 4500);
            }
          } else {
            clearStepHint();
            if (payload.mode === "wake") onBoostFastPoll(2600);
          }
          onResync(true);
        } catch (err) {
          const errData = err && err.data && typeof err.data === "object" ? err.data : null;
          const errMsg = String((err && err.message) || "");
          if (
            (err && err.status === 409) ||
            (errData && errData.error === "already_running") ||
            errMsg === "already_running"
          ) {
            showStepHint("仍在运行/重试中，请先点击中断步骤");
          } else if ((err && err.status === 403) || /http\s*403|permission_denied/i.test(errMsg)) {
            showStepHint("操作被客户端权限拒绝，请直接在对话窗口操作", 4500);
          } else if ((err && (err.status === 404 || err.status === 501)) || /http\s*(?:404|501)|unimplemented/i.test(errMsg)) {
            showStepHint("当前客户端暂不支持该控制接口，请在对话窗口操作", 4500);
          } else if ((err && err.status >= 500) || /http\s*5\d\d/i.test(errMsg)) {
            showStepHint("客户端接口暂时不可用，请稍后重试", 4000);
          } else if (errMsg) {
            showStepHint(`操作失败：${errMsg.slice(0, 80)}`, 4000);
          }
        } finally {
          setTimeout(() => {
            btn.disabled = false;
            if (btn === refs.cancelBtn && rec.task) {
              const curHb = rec.task.hb;
              const curBgStall = Boolean(!curHb.hasAlert && curHb.isStalled && curHb.runningStepIndex < 0 && curHb.bgScript && curHb.bgScript.isStalled);
              btn.textContent = curBgStall ? "终止后台" : "⏹ 中断步骤";
            } else {
              btn.textContent = origLabel;
            }
          }, 550);
        }
      });
    };

    bindRescue(refs.wakeBtn, () => ({ mode: "wake" }));
    bindRescue(refs.cancelBtn, (t) => {
      if (t.hb.hasAlert && String(t.hb.state || "").toLowerCase() === "retrying") {
        return { mode: "cancel_invocation" };
      }
      if (t.hb.runningStepIndex >= 0) {
        return { mode: "cancel_step", stepIndex: t.hb.runningStepIndex };
      }
      if (t.hb.isStalled && t.hb.bgScript && t.hb.bgScript.isStalled) {
        if (t.hb.bgScript.stepIndex !== null && t.hb.bgScript.stepIndex >= 0) {
          return { mode: "cancel_step", stepIndex: t.hb.bgScript.stepIndex, killBackgroundTasks: true };
        }
        return { mode: "cancel_invocation", killBackgroundTasks: true };
      }
      return { mode: "cancel_invocation" };
    });

    // Swarm badge direct jump to swarm board
    refs.swarmBadge.addEventListener("click", (e) => {
      if (!rec.task || !rec.task.swarmSummary || !rec.task.swarmSummary.isSwarm) return;
      e.stopPropagation();
      focusTarget(rec.task.cid, "swarm", { isHudMode, hostBridge, showToast });
    });

    refs.swarmBar.addEventListener("click", () => {
      rec.swarmUserToggled = true;
      rec.swarmExpanded = !rec.swarmExpanded;
      if (rec.task) renderCardSubagents(rec);
      syncTickTimer();
      scheduleHudResize();
      if (rec.swarmExpanded) {
        setTimeout(() => {
          const sc = el("stackScroll");
          if (refs.subSection.isConnected && sc && sc.scrollHeight > sc.clientHeight + 2) {
            refs.subSection.scrollIntoView({ block: "nearest", behavior: "smooth" });
          }
        }, 90);
      }
    });

    return rec;
  }

  function patchCardRecord(rec, t) {
    rec.task = t;
    const { refs } = rec;

    refs.root.className = `task-card bucket-${t.bucket}` + (!isHudMode && state.hostConversationId && t.cid === state.hostConversationId ? " host-focused" : "");

    if (t.workspaceName) {
      refs.wsBadge.style.display = "inline-block";
      setTextIfChanged(refs.wsBadge, t.workspaceName);
    } else {
      refs.wsBadge.style.display = "none";
    }
    setTextIfChanged(refs.title, t.title);
    const fullTitle = `${t.workspaceName ? "[" + t.workspaceName + "] " : ""}${t.title} · ${t.modelLabel}${t.branchName ? " (" + t.branchName + ")" : ""} · ${shortCid(t.cid)} · 点击跳转`;
    if (refs.titleWrap.title !== fullTitle) refs.titleWrap.title = fullTitle;

    setTextIfChanged(refs.modelBadge, t.modelLabel);
    const modelTitle = `模型: ${t.modelLabel} · ${shortCid(t.cid)}`;
    if (refs.modelBadge.title !== modelTitle) refs.modelBadge.title = modelTitle;
    if (refs.quotaBadge) {
      if (t.modelQuota && t.modelQuota.isLow) {
        refs.quotaBadge.style.display = "inline-flex";
        refs.quotaBadge.className = "quota-badge mono-num" + (t.modelQuota.remainingPct <= 5 ? " crit" : "");
        setTextIfChanged(refs.quotaBadge, `余量 ${t.modelQuota.remainingPct}%`);
        const rst = fmtResetShort(t.modelQuota.resetTime);
        const qTip = `当前模型剩余配额 ${t.modelQuota.remainingPct}%${rst ? ` · 预计 ${rst} 重置` : ""}`;
        if (refs.quotaBadge.title !== qTip) refs.quotaBadge.title = qTip;
      } else {
        refs.quotaBadge.style.display = "none";
      }
    }
    if (t.branchName) {
      refs.branchBadge.style.display = "inline-block";
      setTextIfChanged(refs.branchBadge, `⎇ ${t.branchName}`);
    } else {
      refs.branchBadge.style.display = "none";
    }

    // Reuse existing usage-chip slot for post-turn overthinking (zero new chips!)
    const tu = t.tokenUsage;
    const isOverthinking = Boolean(!t.tokenSpeed.active && tu.isOverthinking);
    const isCacheCliff = Boolean(tu.cacheMissStreak >= 2);
    if (isOverthinking) {
      const sharePct = Math.round(tu.lastTurnThinkingShare);
      setTextIfChanged(refs.usageChip, `${fmtTok(tu.netTokens)} · 思${sharePct}%`);
      refs.usageChip.classList.add("is-overthinking");
      refs.usageChip.classList.remove("is-cache-cliff", "has-cache");
      const tip = `上轮思考占比 ${sharePct}%（${fmtTok(tu.lastTurnThinkingTokens)} / ${fmtTok(tu.lastTurnOutputTokens)}），点击查看详情`;
      if (refs.usageChip.title !== tip) refs.usageChip.title = tip;
    } else {
      const cacheStr = tu.hasCacheData ? `${Math.round(tu.cacheHitPct)}%` : "--";
      setTextIfChanged(refs.usageChip, `${fmtTok(tu.netTokens)} · 缓存 ${cacheStr}${isCacheCliff ? " ↓" : ""}`);
      refs.usageChip.classList.remove("is-overthinking");
      refs.usageChip.classList.toggle("is-cache-cliff", isCacheCliff);
      refs.usageChip.classList.toggle("has-cache", Boolean(tu.hasCacheData) && !isCacheCliff);
      const usageTip = isCacheCliff
        ? `缓存连续未命中 ${tu.cacheMissStreak} 轮，点击查看上下文详情`
        : "点击查看上下文与缓存详情";
      if (refs.usageChip.title !== usageTip) refs.usageChip.title = usageTip;
    }

    refs.pinBtn.classList.toggle("pinned", t.isPinned);
    setTextIfChanged(refs.pinBtn, t.isPinned ? "★" : "☆");
    refs.hideRecentBtn.style.display = (t.bucket === "RECENT" && !t.isPinned) ? "inline-flex" : "none";

    renderCardRow2Text(rec);

    refs.barTrack.className = "bar-track" + (t.pct >= 90 ? " crit" : t.pct >= 75 ? " warn" : "");
    let { sys, ext, tools, chat } = t.groups;
    if (sys + ext + tools + chat <= 0 && t.used > 0) chat = t.used;
    const denom = Math.max(t.max, sys + ext + tools + chat, 1);
    refs.segSys.style.width = `${Math.min(100, (sys / denom) * 100).toFixed(2)}%`;
    if (ext > 0) {
      refs.segExt.style.display = "";
      refs.segExt.style.width = `${Math.min(100, (ext / denom) * 100).toFixed(2)}%`;
    } else {
      refs.segExt.style.display = "none";
      refs.segExt.style.width = "0%";
    }
    refs.segTools.style.width = `${Math.min(100, (tools / denom) * 100).toFixed(2)}%`;
    refs.segChat.style.width = `${Math.min(100, (chat / denom) * 100).toFixed(2)}%`;

    const hb = t.hb;
    const hbStateLower = String(hb.state || "").toLowerCase();
    const isBgStall = Boolean(!hb.hasAlert && hb.isStalled && hb.runningStepIndex < 0 && hb.bgScript && hb.bgScript.isStalled);
    refs.wakeBtn.style.display = isBgStall ? "inline-flex" : "";
    if (!refs.cancelBtn.disabled) {
      setTextIfChanged(refs.cancelBtn, isBgStall ? "终止后台" : "⏹ 中断步骤");
    }
    const mainTimerKey = `main:${rec.taskKey}`;
    if (hb.hasAlert) {
      refs.stepRow.className = "step-row state-alert";
      refs.stepRow.style.display = "flex";
      refs.stepWarnIcon.style.display = "inline";
      refs.stepDot.style.display = "none";
      const ra = hb.retryAlert;
      const nr = hb.nativeRetry;
      if (nr) {
        const head = nr.maxAttempts > 0 ? `重试 ${nr.attempt}/${nr.maxAttempts}` : `重试 ${nr.attempt}`;
        const initialRem = computeNativeRetryRemainingSec(nr);
        setTextIfChanged(refs.stepLabel, head);
        refs.stepTimerWrap.style.display = "inline";
        setTextIfChanged(refs.stepElapsed, `${initialRem}s`);
        timerRegistry.set(mainTimerKey, {
          el: refs.stepElapsed,
          baseSec: 0,
          syncedAtMs: performance.now(),
          format: (elapsed) => {
            const rem = nr.retryAt > 0
              ? computeNativeRetryRemainingSec(nr)
              : Math.max(0, Math.ceil(initialRem - elapsed));
            return `${rem}s`;
          },
        });
      } else if (hbStateLower === "retrying") {
        const attempt = ra ? (ra.attempt > 0 ? ra.attempt : ra.consecutiveErrors) : 0;
        setTextIfChanged(refs.stepLabel, attempt > 0 ? `重试第 ${attempt} 次` : (hb.stateLabel || "连接重试中"));
        if (ra && ra.ageSec !== null && ra.ageSec !== undefined) {
          refs.stepTimerWrap.style.display = "inline";
          setTextIfChanged(refs.stepElapsed, fmtElapsed(ra.ageSec));
          timerRegistry.set(mainTimerKey, {
            el: refs.stepElapsed,
            baseSec: ra.ageSec,
            syncedAtMs: performance.now(),
            format: fmtElapsed,
          });
        } else {
          refs.stepTimerWrap.style.display = "none";
          timerRegistry.delete(mainTimerKey);
        }
      } else if (hbStateLower === "interrupted") {
        const staticLabel = (ra && ra.isTimeout)
          ? "超时中断"
          : ((hb.stateLabel && hb.stateLabel !== "重试告警") ? hb.stateLabel : "断流中断");
        setTextIfChanged(refs.stepLabel, staticLabel);
        refs.stepTimerWrap.style.display = "none";
        timerRegistry.delete(mainTimerKey);
      } else if (hbStateLower === "quota_exhausted") {
        setTextIfChanged(refs.stepLabel, hb.stateLabel || "配额耗尽");
        refs.stepTimerWrap.style.display = "none";
        timerRegistry.delete(mainTimerKey);
      } else if (hbStateLower === "error") {
        const staticLabel = (hb.stateLabel && hb.stateLabel !== "重试告警") ? hb.stateLabel : "异常中断";
        setTextIfChanged(refs.stepLabel, staticLabel);
        refs.stepTimerWrap.style.display = "none";
        timerRegistry.delete(mainTimerKey);
      } else {
        const fallbackLabel = (hb.stateLabel && hb.stateLabel !== "重试告警") ? hb.stateLabel : (hb.alertMsg || "连接中断");
        setTextIfChanged(refs.stepLabel, fallbackLabel);
        refs.stepTimerWrap.style.display = "none";
        timerRegistry.delete(mainTimerKey);
      }
      if (rec.hintText && Date.now() < rec.hintExpiresAt) {
        setTextIfChanged(refs.stepHint, rec.hintText);
        refs.stepHint.classList.add("visible");
        refs.stepHint.style.display = "block";
      } else if (rec.clearStepHint) {
        rec.clearStepHint();
      }
    } else if (hb.isStalled) {
      refs.stepRow.className = "step-row state-stalled";
      refs.stepRow.style.display = "flex";
      refs.stepWarnIcon.style.display = "none";
      refs.stepDot.style.display = "inline-block";
      setTextIfChanged(refs.stepLabel, hb.toolName ? `${hb.toolName} 超时挂起` : "响应超时挂起");
      if (hb.elapsedSec > 0 || hb.runningStepIndex >= 0 || isBgStall) {
        refs.stepTimerWrap.style.display = "inline";
        setTextIfChanged(refs.stepElapsed, fmtDuration(hb.elapsedSec));
        timerRegistry.set(mainTimerKey, { el: refs.stepElapsed, baseSec: hb.elapsedSec, syncedAtMs: performance.now() });
      } else {
        refs.stepTimerWrap.style.display = "none";
        timerRegistry.delete(mainTimerKey);
      }
      if (rec.hintText && Date.now() < rec.hintExpiresAt) {
        setTextIfChanged(refs.stepHint, rec.hintText);
        refs.stepHint.classList.add("visible");
        refs.stepHint.style.display = "block";
      } else if (rec.clearStepHint) {
        rec.clearStepHint();
      }
    } else {
      refs.stepRow.className = "step-row";
      refs.stepRow.style.display = "none";
      refs.stepWarnIcon.style.display = "none";
      refs.stepTimerWrap.style.display = "none";
      timerRegistry.delete(mainTimerKey);
      if (rec.clearStepHint) rec.clearStepHint();
    }

    renderCardDrawer(rec, state.schemaHealth);
    renderCardSubagents(rec);
  }

  function disposeCardRecord(k, rec, stackList) {
    if (rec.hintTimerId !== null) clearTimeout(rec.hintTimerId);
    disarmTreeStop(rec);
    for (const sn of rec.subNodes.values()) {
      if (sn && sn.hintTimerId !== null) clearTimeout(sn.hintTimerId);
    }
    if (stackList && rec.refs.root.parentNode === stackList) {
      stackList.removeChild(rec.refs.root);
    }
    rec.subNodes.clear();
    cardRecords.delete(k);
    timerRegistry.delete(`main:${k}`);
    timerRegistry.delete(`speed:${k}`);
    clearTimerPrefix(timerRegistry, `sub:${k}:`);
  }

  function clearAllCards() {
    const stackList = el("stackList");
    for (const [k, rec] of Array.from(cardRecords.entries())) {
      disposeCardRecord(k, rec, stackList);
    }
  }

  function syncActiveCards(activeCandidates) {
    const stackList = el("stackList");
    const activeKeySet = new Set();
    activeCandidates.forEach((t, i) => {
      activeKeySet.add(t.taskKey);
      let rec = cardRecords.get(t.taskKey);
      if (!rec) {
        rec = createCardRecord(t.taskKey);
        cardRecords.set(t.taskKey, rec);
      }
      patchCardRecord(rec, t);
      const curNode = stackList.children[i];
      if (curNode !== rec.refs.root) {
        stackList.insertBefore(rec.refs.root, curNode || null);
      }
    });

    for (const [k, rec] of Array.from(cardRecords.entries())) {
      if (!activeKeySet.has(k)) {
        disposeCardRecord(k, rec, stackList);
      }
    }
  }

  function renderIdleListDom(hasActive, showIdleStandalone = false) {
    const idleFooter = el("idleFooter");
    const idleToggleBtn = el("idleToggleBtn");
    const idleList = el("idleList");
    const displayIdleCnt = Math.max(state.lastTotalIdleCount, state.lastIdleCandidates.length);
    const hasHiddenIds = Array.isArray(state.hudPrefs.hiddenIds) && state.hudPrefs.hiddenIds.length > 0;
    const hasClearWatermark = num(state.hudPrefs.clearIdleBeforeTs, 0) > 0;
    const hiddenRestoreCnt = Math.max(
      state.lastHiddenCount,
      Array.isArray(state.hudPrefs.hiddenIds) ? state.hudPrefs.hiddenIds.length : 0
    );
    const hasHiddenToRestore = Boolean(hiddenRestoreCnt > 0 || hasHiddenIds || hasClearWatermark);

    if ((!hasActive && !showIdleStandalone && isHudMode) || (displayIdleCnt === 0 && !hasHiddenToRestore)) {
      idleFooter.classList.remove("visible", "no-active");
      idleList.classList.remove("open");
      if (idleList.dataset.sig) {
        idleList.dataset.sig = "";
        idleList.innerHTML = "";
      }
      return;
    }

    idleFooter.classList.add("visible");
    const noActive = !hasActive;
    idleFooter.classList.toggle("no-active", noActive);
    idleToggleBtn.style.display = noActive ? "none" : "flex";

    const idleOpen = Boolean(state.idleDrawerOpen);
    const showList = isHudMode
      ? Boolean(idleOpen || (noActive && showIdleStandalone))
      : Boolean(noActive || idleOpen);
    if (!noActive) {
      setTextIfChanged(el("idleSummaryLabel"), `🕒 历史空闲 ${displayIdleCnt}`);
      setTextIfChanged(el("idleChevron"), idleOpen ? "收起 ▴" : "展开 ▾");
    }
    idleList.classList.toggle("open", showList);

    if (!showList) {
      if (isHudMode && idleList.dataset.sig) {
        idleList.dataset.sig = "";
        idleList.innerHTML = "";
      }
      return;
    }

    const topIdle = state.lastIdleCandidates.slice(0, 24);
    const sig =
      topIdle
        .map((t) => `${t.cid}:${t.title}:${t.workspaceName}:${t.isPinned}:${t.modelLabel}:${t.tokenUsage.netTokens}:${t.tokenUsage.hasCacheData ? Math.round(t.tokenUsage.cacheHitPct) : "x"}:${!isHudMode && state.hostConversationId === t.cid ? 1 : 0}`)
        .join("|") +
      `|len:${topIdle.length}|hid:${hasHiddenToRestore ? hiddenRestoreCnt : -1}`;

    if (idleList.dataset.sig !== sig) {
      idleList.dataset.sig = sig;
      const rowsHtml = topIdle.map((t) => {
        const tu = t.tokenUsage;
        const metaStr = `${fmtTok(tu.netTokens)} · 缓存 ${tu.hasCacheData ? Math.round(tu.cacheHitPct) + "%" : "--"}`;
        const isFocused = !isHudMode && state.hostConversationId && t.cid === state.hostConversationId;
        return (
          `<div class="idle-item${isFocused ? " host-focused" : ""}" data-cid="${esc(t.cid)}" title="点击跳转至该会话">` +
            `<span class="idle-item-title">${t.workspaceName ? `[${esc(t.workspaceName)}] ` : ""}${esc(t.title)}</span>` +
            `<span class="idle-item-meta mono-num">${metaStr}</span>` +
            `<span class="idle-item-actions">` +
              `<button class="tiny-icon-btn idle-pin-btn" data-pin-cid="${esc(t.cid)}" type="button" title="固定至主栈">☆</button>` +
              `<button class="tiny-icon-btn idle-hide-btn" data-hide-cid="${esc(t.cid)}" type="button" title="从列表隐藏（不删原对话）">✕</button>` +
            `</span>` +
          `</div>`
        );
      }).join("");

      const restoreLabel = hiddenRestoreCnt > 0 ? `恢复已隐藏 (${hiddenRestoreCnt})` : "恢复已隐藏";
      const restoreBtnHtml = hasHiddenToRestore
        ? `<button class="idle-restore-link" data-action="restore-hidden" type="button">${esc(restoreLabel)}</button>`
        : "";
      const clearBtnHtml = topIdle.length >= 1
        ? `<button class="idle-clear-btn" data-action="clear-all-idle" type="button">清空已完成</button>`
        : "";
      const hintText = topIdle.length >= 1 ? "仅从列表隐藏，不删原对话" : "历史空闲会话已全部隐藏";
      const footerHtml = (topIdle.length >= 1 || hasHiddenToRestore)
        ? `<div class="idle-list-footer">` +
            `<span class="idle-list-hint">${esc(hintText)}</span>` +
            `<span class="idle-list-footer-right">${restoreBtnHtml}${clearBtnHtml}</span>` +
          `</div>`
        : "";

      idleList.innerHTML = rowsHtml + footerHtml;
    }
  }

  return {
    cardRecords,
    syncActiveCards,
    clearAllCards,
    renderIdleListDom,
  };
}
