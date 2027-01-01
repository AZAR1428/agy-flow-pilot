/* Flow Pilot — Details Drawer, Thinking Split, Schema Canary Banner & ForceStopCascadeTree */

import {
  computeNativeRetryRemainingSec,
  esc,
  fmtElapsed,
  fmtK,
  fmtNativeRetryText,
  fmtPctCompact,
  fmtRate,
  fmtResetShort,
  fmtTok,
  fmtTtft,
  setTextIfChanged,
} from "./formatters.js";
import { apiFetch } from "./state_store.js";

const FORCE_STOP_CONFIRM_MS = 3000;

const GRP_COLOR_MAP = {
  sys: "var(--fp-sys)",
  ext: "var(--fp-ext)",
  tools: "var(--fp-tool)",
  chat: "var(--fp-chat)",
};

const GRP_LABEL_MAP = {
  "system prompt": "系统",
  tools: "工具",
  "mcp tools": "MCP 工具",
  "chat messages": "对话",
  rules: "规则",
  skills: "技能",
  plugins: "插件",
  subagents: "子代理",
  workflows: "工作流",
  flows: "流程",
  agents: "代理",
  memory: "记忆",
};

export function canForceStopTree(task) {
  if (!task || !task.swarmSummary || !task.hb) return false;
  const activeCount = (task.swarmSummary.runningCount || 0) + (task.hb.isRunning ? 1 : 0);
  return activeCount >= 2;
}

function buildSchemaCanaryBannerHtml(schemaHealth) {
  if (!schemaHealth || !schemaHealth.degraded) return "";
  const warnings = Array.isArray(schemaHealth.warnings) ? schemaHealth.warnings : [];
  const detail = warnings.slice(0, 2).join("；");
  return (
    `<div class="drawer-schema-banner">` +
    `⚠ 字段结构兼容降级${detail ? `：${esc(detail)}` : "，部分遥测字段已自动回退"}` +
    `</div>`
  );
}

function buildThinkingSplitHtml(tu, thinkingLevel = 0) {
  if (!tu) return "";
  const hasThinking = tu.selfThinkingTokens > 0 || tu.subagentsThinkingTokens > 0 || tu.thinkingTokens > 0;
  const parts = [];
  if (hasThinking) {
    parts.push(
      `<div class="drawer-line">思考拆分：主会话 <strong>${fmtTok(tu.selfThinkingTokens)}</strong> · 子代理 <strong>${fmtTok(tu.subagentsThinkingTokens)}</strong></div>`
    );
  }
  const showZeroOnHighTl = thinkingLevel >= 100 && tu.lastTurnThinkingTokens === 0;
  if ((tu.lastTurnThinkingTokens > 0 || showZeroOnHighTl) && tu.lastTurnOutputTokens > 0) {
    const sharePct = Math.round(tu.lastTurnThinkingShare);
    const isShallowHighTl = thinkingLevel >= 100 && tu.lastTurnOutputTokens >= 120 && tu.lastTurnThinkingTokens < 100;
    const shareHtml = (tu.isOverthinking || isShallowHighTl)
      ? `<strong class="drawer-warn">${sharePct}%</strong>`
      : `<strong>${sharePct}%</strong>`;
    const shallowNote = isShallowHighTl ? ` · <span class="drawer-warn">低思考</span>` : "";
    parts.push(
      `<div class="drawer-line">上轮思考占比：${shareHtml}（${fmtTok(tu.lastTurnThinkingTokens)} / ${fmtTok(tu.lastTurnOutputTokens)}）${shallowNote}</div>`
    );
  }
  return parts.join("");
}

export function buildDrawerHtml(mode, t, schemaHealth = null) {
  const bannerHtml = buildSchemaCanaryBannerHtml(schemaHealth);

  if (mode === "ctx") {
    let remHtml;
    if (t.max > 0) {
      const over = t.used - t.max;
      remHtml = over > 0
        ? `超限：<strong>+${fmtK(over)}</strong>`
        : `余量：<strong>${fmtK(Math.max(0, t.max - t.used))}</strong>`;
    } else {
      remHtml = `上限：<strong>--</strong>`;
    }
    if (t.compactionCount > 0) {
      remHtml += ` · 已压缩 <strong>${t.compactionCount}</strong> 次`;
    }
    if (t.estimatedAfterCompaction) {
      remHtml += ` <span class="ctx-est-tag">(压缩后预估)</span>`;
    }
    const modelBadges = [];
    if (t.tierAlias) {
      modelBadges.push(
        `<span class="drawer-badge warn" title="该会话通过档位别名 (${esc(t.tierAlias)}) 路由">Tier: ${esc(t.tierAlias)}</span>`
      );
    }
    if (t.thinkingLevel >= 100) {
      modelBadges.push(
        `<span class="drawer-badge warn" title="服务端 thinkingLevel=${t.thinkingLevel}，超出标准枚举并使用数字枚举序列化">TL=${t.thinkingLevel}</span>`
      );
    }
    if (t.serialToolExec) {
      modelBadges.push(
        `<span class="drawer-badge muted" title="检测到单轮多工具零重叠串行执行；待客户端恢复并行后自动消失">工具串行</span>`
      );
    }
    const badgesHtml = modelBadges.join("");
    const routedHtml = (t.routedModelLabel && t.routedModelLabel !== t.modelLabel)
      ? `<span class="drawer-warn">（实际路由：${esc(t.routedModelLabel)}）</span>`
      : "";
    const quotaHtml = (t.modelQuota && t.modelQuota.isLow)
      ? `<div class="drawer-line">模型配额：<strong class="drawer-warn">剩余 ${t.modelQuota.remainingPct}%</strong>${(() => {
          const rst = fmtResetShort(t.modelQuota.resetTime);
          return rst ? `（预计 ${esc(rst)} 重置）` : "";
        })()}</div>`
      : "";
    const topChildrenHtml = (Array.isArray(t.topChildren) && t.topChildren.length > 0)
      ? `<div class="drawer-line">膨胀主因：${t.topChildren.slice(0, 4).map((c) => {
          const fullLabel = c.displayName || c.name;
          const cname = fullLabel.length > 22 ? `${fullLabel.slice(0, 21)}…` : fullLabel;
          return `<span title="${esc(fullLabel)}">${esc(cname)} <strong>${fmtK(c.tokens)}</strong></span>`;
        }).join(" · ")}</div>`
      : "";
    const extHtml = t.groups.ext > 0
      ? `<span class="dot-swatch" style="background:var(--fp-ext)"></span>扩展 <strong>${fmtK(t.groups.ext)}</strong> · `
      : "";
    const groupsLineHtml = (Array.isArray(t.rawGroups) && t.rawGroups.length > 0)
      ? t.rawGroups.map((g) => {
          const col = GRP_COLOR_MAP[g.cat] || "var(--fp-ext)";
          const lbl = GRP_LABEL_MAP[String(g.name || "").trim().toLowerCase()] || g.name;
          return `<span class="dot-swatch" style="background:${col}"></span>${esc(lbl)} <strong>${fmtK(g.tokens)}</strong>`;
        }).join(" · ")
      : (
          `<span class="dot-swatch" style="background:var(--fp-sys)"></span>系统 <strong>${fmtK(t.groups.sys)}</strong> · ` +
          extHtml +
          `<span class="dot-swatch" style="background:var(--fp-tool)"></span>工具 <strong>${fmtK(t.groups.tools)}</strong> · ` +
          `<span class="dot-swatch" style="background:var(--fp-chat)"></span>对话 <strong>${fmtK(t.groups.chat)}</strong>`
        );
    const tu = t.tokenUsage;
    const cumCacheStr = tu.hasCacheData ? `${tu.cacheHitPct.toFixed(1)}%` : "--";
    let lastTurnCacheHtml = "<strong>--</strong>";
    if (tu.lastTurnCacheHitPct !== null && tu.lastTurnCacheHitPct !== undefined) {
      const pctStr = fmtPctCompact(tu.lastTurnCacheHitPct);
      const showUncached = tu.lastTurnInputTokens > 0 && (tu.lastTurnCacheHitPct < 50 || tu.lastTurnInputTokens >= 40000);
      const uncachedNote = showUncached ? `（重算 ${fmtTok(tu.lastTurnInputTokens)}）` : "";
      const isSustainedCliff = tu.cacheMissStreak >= 2;
      lastTurnCacheHtml = isSustainedCliff
        ? `<strong class="drawer-warn">${pctStr}${uncachedNote}</strong>`
        : `<strong>${pctStr}${uncachedNote}</strong>`;
      if (isSustainedCliff) {
        lastTurnCacheHtml += ` · <span class="drawer-warn">连续未命中 ${tu.cacheMissStreak} 轮</span>`;
      }
    }
    return (
      `<div class="drawer-head"><span class="drawer-line">模型：<strong>${esc(t.modelLabel)}</strong>${badgesHtml}${routedHtml}</span><span class="drawer-line">${remHtml}</span></div>` +
      quotaHtml +
      `<div class="drawer-line">${groupsLineHtml}</div>` +
      topChildrenHtml +
      `<div class="drawer-line drawer-sep">累计消耗：<strong>${fmtTok(tu.netTokens)}</strong>（输入 <strong>${fmtTok(tu.inputTokens)}</strong> · 输出 <strong>${fmtTok(tu.outputTokens)}</strong>${tu.subNetTokens > 0 ? ` · 含子代理 <strong>${fmtTok(tu.subNetTokens)}</strong>` : ""}）</div>` +
      buildThinkingSplitHtml(tu, t.thinkingLevel) +
      `<div class="drawer-line">累计缓存命中：<strong>${cumCacheStr}</strong></div>` +
      `<div class="drawer-line">上轮缓存命中：${lastTurnCacheHtml}</div>` +
      bannerHtml
    );
  }

  if (mode === "speed") {
    const ts = t.tokenSpeed;
    const hbState = String((t.hb && t.hb.state) || "").toLowerCase();
    const bgScript = t.hb && t.hb.bgScript;
    const bgPrefix = bgScript
      ? (bgScript.kind === "workflow" ? "⚙ 工作流" : (bgScript.kind === "schedule" ? "⏱ 定时等待" : "⚙ 后台脚本"))
      : "";
    const bgStartedSec = bgScript
      ? (bgScript.startedAt > 0 ? Math.max(0, (Date.now() / 1000) - bgScript.startedAt) : bgScript.elapsedSec)
      : 0;
    const bgStepIdxStr = bgScript && Number.isFinite(bgScript.stepIndex) ? `步骤 ${bgScript.stepIndex}` : "步骤 --";

    if (bgScript && hbState === "running_bg_script" && !ts.active && t.swarmSummary.runningCount <= 0) {
      if (bgScript.kind === "schedule") {
        const hasDur = bgScript.durationSec > 0;
        const remSec = hasDur ? Math.max(0, Math.ceil(bgScript.durationSec - bgStartedSec)) : 0;
        const rightStat = hasDur
          ? `剩余：<strong>${remSec > 0 ? fmtElapsed(remSec) : "即将触发"}</strong>`
          : `已等待：<strong>${fmtElapsed(bgStartedSec)}</strong>`;
        const durNote = hasDur ? ` · 定时 ${fmtElapsed(bgScript.durationSec)} / 已等 ${fmtElapsed(bgStartedSec)}` : "";
        return (
          `<div class="drawer-head"><span class="drawer-line">状态：<strong>⏱ 定时等待中</strong></span><span class="drawer-line">${rightStat}</span></div>` +
          `<div class="drawer-line">工具：<strong>${esc(bgScript.toolName || "schedule")}</strong>（${bgStepIdxStr}${durNote}）</div>` +
          `<div class="drawer-line">主回复已暂停，定时触发后将自动继续</div>` +
          bannerHtml
        );
      }
      return (
        `<div class="drawer-head"><span class="drawer-line">状态：<strong>${bgPrefix}运行中</strong></span><span class="drawer-line">已运行：<strong>${fmtElapsed(bgStartedSec)}</strong></span></div>` +
        `<div class="drawer-line">工具：<strong>${esc(bgScript.toolName || "--")}</strong>（${bgStepIdxStr}）</div>` +
        `<div class="drawer-line">主回复已结束，后台进程仍在运行</div>` +
        bannerHtml
      );
    }

    const peak = ts.peakTokensPerSec > 0 ? `${fmtRate(ts.peakTokensPerSec)} tok/s` : "--";
    const avg = ts.avgTokensPerSec > 0 ? `${fmtRate(ts.avgTokensPerSec)} tok/s` : "--";
    const thinkSec = ts.thinkingElapsedSec > 0 ? ts.thinkingElapsedSec : ts.elapsedGenSec;
    const rightStat = (ts.active && ts.phase === "thinking")
      ? `思考时长：<strong>${fmtElapsed(thinkSec)}</strong>`
      : ((ts.active && ts.phase === "waiting_ttft" && ts.elapsedGenSec > 0)
        ? `已等待：<strong>${fmtElapsed(ts.elapsedGenSec)}</strong>`
        : `首字：<strong>${fmtTtft(ts.ttftMs)}</strong>`);

    const phaseText = (!ts.active && t.hb && t.hb.isWaitingApproval)
      ? (t.hb.stateLabel || "等待用户审批")
      : (ts.active && ts.phase === "thinking" && ts.isSilentThinking)
        ? "静默推理中"
        : `${ts.phaseLabel}${ts.isExact ? " (精确)" : ""}`;

    const retryHtml = (t.hb && t.hb.nativeRetry)
      ? `<div class="drawer-line"><span class="drawer-warn">${esc(fmtNativeRetryText(t.hb.nativeRetry, computeNativeRetryRemainingSec(t.hb.nativeRetry)))}</span></div>`
      : "";
    const fgToolHtml = (!ts.active && t.hb && t.hb.isRunning && t.hb.runningStepIndex >= 0 && t.hb.toolName)
      ? `<div class="drawer-line drawer-sep">当前工具：<strong>${esc(t.hb.toolName)}</strong>（步骤 ${t.hb.runningStepIndex} · 已运行 <strong>${fmtElapsed(t.hb.elapsedSec)}</strong>）</div>`
      : "";
    const showBgConcurrent = Boolean(bgScript && !(t.hb && t.hb.runningStepIndex >= 0 && bgScript.stepIndex === t.hb.runningStepIndex));
    const bgConcurrentHtml = showBgConcurrent
      ? `<div class="drawer-line${fgToolHtml ? "" : " drawer-sep"}">${bgPrefix}：<strong>${esc(bgScript.toolName || "--")}</strong>（${bgStepIdxStr} · 已运行 <strong>${fmtElapsed(bgStartedSec)}</strong>${bgScript.isStalled ? ` · <span class="drawer-warn">已挂起</span>` : ""}）</div>`
      : "";

    return (
      `<div class="drawer-head"><span class="drawer-line">阶段：<strong>${esc(phaseText)}</strong></span><span class="drawer-line">${rightStat}</span></div>` +
      retryHtml +
      `<div class="drawer-line">输出：<strong>${ts.outputTokens} tok</strong>（思考 ${ts.thinkingTokens} · 回复 ${ts.responseTokens}）</div>` +
      buildThinkingSplitHtml(t.tokenUsage, t.thinkingLevel) +
      `<div class="drawer-line">峰值：<strong>${peak}</strong> · 均值：<strong>${avg}</strong></div>` +
      fgToolHtml +
      bgConcurrentHtml +
      bannerHtml
    );
  }

  if (mode === "alert") {
    const parts = [];
    if (t.hb.hasAlert || t.hb.isStalled) {
      const ra = t.hb.retryAlert;
      const nr = t.hb.nativeRetry;
      const stLow = String(t.hb.state || "").toLowerCase();
      const meta = [];
      if (nr) {
        meta.push(fmtNativeRetryText(nr, computeNativeRetryRemainingSec(nr)));
      } else if (stLow === "retrying") {
        const att = ra ? (ra.attempt > 0 ? ra.attempt : ra.consecutiveErrors) : 0;
        meta.push(att > 0 ? `重试第 ${att} 次` : "连接重试中");
      } else if (stLow === "interrupted") {
        meta.push(ra && ra.isTimeout ? "超时中断" : "断流中断");
      } else if (stLow === "quota_exhausted") {
        meta.push("配额耗尽");
      } else if (stLow === "error") {
        meta.push("异常中断");
      }
      if (ra && ra.consecutiveErrors >= 2) {
        meta.push(`连续异常 ${ra.consecutiveErrors} 次`);
      }
      if (ra && ra.ageSec !== null && ra.ageSec !== undefined) {
        meta.push(`距今 ${fmtElapsed(ra.ageSec)}`);
      }
      if (meta.length > 0) {
        parts.push(`<div class="drawer-line"><strong>${esc(meta.join(" · "))}</strong></div>`);
      }
      const bgStallStepNote = (t.hb.isStalled && t.hb.bgScript && t.hb.bgScript.isStalled && t.hb.bgScript.stepIndex !== null)
        ? `（步骤 ${t.hb.bgScript.stepIndex}）`
        : "";
      const msg = t.hb.alertMsg || (
        t.hb.isStalled
          ? (t.hb.toolName ? `${t.hb.toolName} 已超阈值挂起${bgStallStepNote}` : `响应超阈值挂起${bgStallStepNote}`)
          : (meta.length > 0 ? "" : "运行异常待处理")
      );
      if (msg) {
        parts.push(`<div class="drawer-err">${esc(msg)}</div>`);
      }
    }
    if (bannerHtml) parts.push(bannerHtml);
    return parts.join("");
  }

  return "";
}

/* ---------- Drawer-Only ForceStopCascadeTree (3-Second Double-Click Confirm) ---------- */
export function disarmTreeStop(rec) {
  if (!rec) return;
  if (rec.forceStopTickId !== null && rec.forceStopTickId !== undefined) {
    clearInterval(rec.forceStopTickId);
    rec.forceStopTickId = null;
  }
  if (rec.forceStopTimeoutId !== null && rec.forceStopTimeoutId !== undefined) {
    clearTimeout(rec.forceStopTimeoutId);
    rec.forceStopTimeoutId = null;
  }
  rec.forceStopArmUntil = 0;
  const btn = rec.refs && rec.refs.treeStopBtn;
  if (btn && !rec.forceStopBusy) {
    btn.classList.remove("armed");
    setTextIfChanged(btn, "整树强停");
  }
}

export function syncTreeStopRow(rec) {
  if (!rec || !rec.refs || !rec.refs.treeStopRow) return;
  const show = Boolean(rec.drawerMode && canForceStopTree(rec.task));
  rec.refs.treeStopRow.style.display = show ? "flex" : "none";
  if (!show) {
    disarmTreeStop(rec);
  }
}

export function bindTreeStopButton(rec, { onResync, showToast, scheduleHudResize }) {
  const btn = rec.refs && rec.refs.treeStopBtn;
  if (!btn) return;

  rec.forceStopArmUntil = 0;
  rec.forceStopTickId = null;
  rec.forceStopTimeoutId = null;
  rec.forceStopBusy = false;

  btn.addEventListener("click", async (e) => {
    e.stopPropagation();
    if (!rec.task || rec.forceStopBusy || btn.disabled) return;
    if (!canForceStopTree(rec.task)) {
      syncTreeStopRow(rec);
      return;
    }

    const now = Date.now();
    // First click: arm 3-second double-click confirm
    if (!(rec.forceStopArmUntil > now)) {
      disarmTreeStop(rec);
      rec.forceStopArmUntil = now + FORCE_STOP_CONFIRM_MS;
      btn.classList.add("armed");
      setTextIfChanged(btn, "3s 内再点确认整树强停");

      rec.forceStopTickId = setInterval(() => {
        const remMs = rec.forceStopArmUntil - Date.now();
        if (remMs <= 0) {
          disarmTreeStop(rec);
          return;
        }
        const remSec = Math.max(1, Math.ceil(remMs / 1000));
        setTextIfChanged(btn, `${remSec}s 内再点确认整树强停`);
      }, 250);

      rec.forceStopTimeoutId = setTimeout(() => {
        disarmTreeStop(rec);
      }, FORCE_STOP_CONFIRM_MS);
      return;
    }

    // Second click within 3 seconds: execute ForceStopCascadeTree
    disarmTreeStop(rec);
    rec.forceStopBusy = true;
    btn.disabled = true;
    setTextIfChanged(btn, "强停中…");

    const payload = {
      conversationId: rec.task.cid,
      lsInstanceId: rec.task.lsInstanceId,
      mode: "force_stop_tree",
    };

    try {
      const res = await apiFetch("/api/heal", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      if (res && res.ok === false) {
        const msg = String(res.message || res.error || "整树强停未成功");
        if (typeof showToast === "function") showToast(msg);
      } else {
        if (typeof showToast === "function") showToast("已发送整树强停指令");
      }
      if (typeof onResync === "function") onResync(true);
    } catch (err) {
      const errMsg = String((err && err.message) || "操作失败");
      if (typeof showToast === "function") showToast(`整树强停失败：${errMsg.slice(0, 60)}`);
    } finally {
      setTimeout(() => {
        rec.forceStopBusy = false;
        btn.disabled = false;
        btn.classList.remove("armed");
        setTextIfChanged(btn, "整树强停");
        syncTreeStopRow(rec);
        if (typeof scheduleHudResize === "function") scheduleHudResize();
      }, 600);
    }
  });
}

export function renderCardDrawer(rec, schemaHealth) {
  const t = rec.task;
  const { drawerWrap, drawerContent, barHit } = rec.refs;
  const isCtxOpen = Boolean(t && rec.drawerMode === "ctx");

  if (!t || !rec.drawerMode) {
    drawerWrap.classList.remove("open");
    barHit.classList.remove("open");
    syncTreeStopRow(rec);
    return;
  }
  if (rec.drawerMode === "alert" && !t.hb.hasAlert && !t.hb.isStalled) {
    rec.drawerMode = "";
    drawerWrap.classList.remove("open");
    barHit.classList.remove("open");
    syncTreeStopRow(rec);
    return;
  }

  const html = buildDrawerHtml(rec.drawerMode, t, schemaHealth);
  if (!html) {
    drawerWrap.classList.remove("open");
    barHit.classList.remove("open");
    syncTreeStopRow(rec);
    return;
  }

  if (drawerContent.dataset.lastHtml !== html) {
    drawerContent.innerHTML = html;
    drawerContent.dataset.lastHtml = html;
  }
  barHit.classList.toggle("open", isCtxOpen);
  drawerWrap.classList.add("open");
  syncTreeStopRow(rec);
}
