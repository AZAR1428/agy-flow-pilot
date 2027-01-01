/* Flow Pilot — Pure Formatters, Constants & Telemetry Normalization */

export const HUD_DEFAULT_WIDTH = 388;
export const HUD_MIN_WIDTH = 320;
export const HUD_MAX_WIDTH = 960;
export const HUD_PILL_HEIGHT = 36;
export const HUD_ICON_SIZE = 36;
export const HUD_STACK_MIN_H = 68;
export const HUD_CUSTOM_MAX_H = 4096;
export const HUD_DPI_SUBPIXEL_PAD = 2;
export const GLOBAL_TPS_HOLD_MS = 650;

export const POLL_STREAM_MS = 250;
export const POLL_RUNNING_MS = 500;
export const POLL_IDLE_MS = 2500;
export const POLL_SSE_ACTIVE_MS = 5000;
export const POLL_SSE_IDLE_MS = 10000;
export const TICK_INTERVAL_MS = 1000;
export const SSE_BACKOFF_MIN_MS = 1500;
export const SSE_BACKOFF_MAX_MS = 30000;

export const isValidHudCoord = (v) =>
  typeof v === "number" && Number.isFinite(v) && v > -10000 && v < 30000;

export const isValidPhysCoord = (v) =>
  typeof v === "number" && Number.isFinite(v) && v > -16000 && v < 32768;

export const num = (v, fb = 0) => {
  const n = Number(v);
  return Number.isFinite(n) && n >= 0 ? n : fb;
};

export const optNum = (v) => {
  if (v === null || v === undefined || v === "") return null;
  const n = Number(v);
  return Number.isFinite(n) && n >= 0 ? n : null;
};

export const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

export const fmtK = (t) => {
  const n = num(t, 0);
  if (n <= 0) return "0k";
  const k = n / 1000;
  return k >= 100 || Math.abs(k - Math.round(k)) < 0.05
    ? `${Math.round(k)}k`
    : `${k.toFixed(1)}k`;
};

export const fmtTok = (t) => {
  const v = num(t, 0);
  if (v < 1000) return `${Math.round(v)}`;
  if (v < 1000000) return `${(v / 1000).toFixed(v >= 100000 ? 0 : 1).replace(/\.0$/, "")}k`;
  return `${(v / 1000000).toFixed(2).replace(/\.?0+$/, "")}M`;
};

export const fmtDuration = (sec) => {
  const s = num(sec, 0);
  if (s < 60) return `${s.toFixed(1)}s`;
  const m = Math.floor(s / 60);
  const rem = Math.floor(s % 60);
  return m < 60 ? `${m}m ${rem}s` : `${Math.floor(m / 60)}h ${m % 60}m`;
};

export const fmtElapsed = (sec) => {
  const s = Math.max(0, Math.floor(num(sec, 0)));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return m < 60 ? `${m}m ${rem}s` : `${Math.floor(m / 60)}h ${m % 60}m`;
};

export const fmtPctCompact = (p) => {
  const v = num(p, 0);
  return Math.abs(v - Math.round(v)) < 0.05 ? `${Math.round(v)}%` : `${v.toFixed(1)}%`;
};

export const fmtRate = (r) => {
  const v = num(r, 0);
  return v >= 1000 ? `${Math.round(v)}` : v.toFixed(1);
};

export const fmtTtft = (ms) => {
  const v = num(ms, 0);
  return v <= 0 ? "--" : (v >= 1000 ? `${(v / 1000).toFixed(1)}s` : `${Math.round(v)}ms`);
};

export function fmtResetShort(isoStr) {
  const raw = String(isoStr || "").trim();
  if (!raw) return "";
  const ms = Date.parse(raw);
  if (!Number.isFinite(ms)) return "";
  const diffSec = Math.round((ms - Date.now()) / 1000);
  if (diffSec > 0 && diffSec < 86400) {
    const h = Math.floor(diffSec / 3600);
    const m = Math.max(1, Math.ceil((diffSec % 3600) / 60));
    return h > 0 ? `${h}h${m}m后` : `${m}m后`;
  }
  const dt = new Date(ms);
  const hh = String(dt.getHours()).padStart(2, "0");
  const mm = String(dt.getMinutes()).padStart(2, "0");
  return `${hh}:${mm}`;
}

export const shortCid = (cid) => (cid && cid.length > 8 ? cid.slice(0, 8) : cid || "");

export const esc = (s) =>
  String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");

export function setTextIfChanged(node, text) {
  if (node && node.textContent !== text) node.textContent = text;
}

const SHORT_TOOL_ALIASES = {
  run_command: "run_cmd",
  call_mcp_tool: "mcp_tool",
  fast_io_grep: "io_grep",
  fast_io_glob_tree: "io_glob",
  fast_io_outline: "io_outline",
  invoke_subagent: "subagent",
  command_status: "cmd_stat",
};

export function fmtShortToolName(raw) {
  const s = String(raw || "").trim();
  if (!s || s === "执行中") return "执行中";
  const mapped = SHORT_TOOL_ALIASES[s.toLowerCase()] || s;
  return mapped.length > 10 ? `${mapped.slice(0, 9)}…` : mapped;
}

export function isActiveFgRootTool(task) {
  if (!task || !task.hb || !task.hb.isRunning || task.hb.runningStepIndex < 0) return false;
  const tn = String(task.hb.toolName || "").trim().toLowerCase();
  return tn !== "invoke_subagent" && tn !== "swarm_wait";
}

export function computeNativeRetryRemainingSec(nativeRetry, nowMs = Date.now()) {
  if (!nativeRetry || typeof nativeRetry !== "object") return 0;
  if (nativeRetry.retryAt > 0) {
    return Math.max(0, Math.ceil(nativeRetry.retryAt - nowMs / 1000));
  }
  return Math.max(0, Math.ceil(num(nativeRetry.remainingSec, 0)));
}

export function fmtNativeRetryText(nativeRetry, remSec) {
  if (!nativeRetry) return "";
  const att = Math.max(1, Math.round(num(nativeRetry.attempt, 1)));
  const maxAtt = Math.round(num(nativeRetry.maxAttempts, 0));
  const head = maxAtt > 0 ? `重试 ${att}/${maxAtt}` : `重试 ${att}`;
  return `${head} · ${Math.max(0, Math.ceil(num(remSec, 0)))}s`;
}

export function normSpeed(sp) {
  const o = sp && typeof sp === "object" ? sp : {};
  const active = Boolean(o.active);
  const phase = typeof o.phase === "string" && o.phase ? o.phase : (active ? "generating" : "idle");
  const avg = num(o.avgTokensPerSec, 0);
  const peak = num(o.peakTokensPerSec, 0);
  const disp = num(o.displayTokensPerSec, avg);
  const live = active && phase !== "waiting_ttft"
    ? num(o.liveTokensPerSec !== undefined ? o.liveTokensPerSec : disp, disp)
    : 0;
  const out = Math.round(num(o.outputTokens, 0));
  const think = Math.round(num(o.thinkingTokens, 0));
  const resp = Math.round(num(o.responseTokens, 0));
  const elapsedGenSec = num(o.elapsedGenSec, 0);
  const thinkingElapsedSec = num(o.thinkingElapsedSec, elapsedGenSec);
  const isSilentThinking = Boolean(o.isSilentThinking);
  const hasHistory = !active && (avg > 0 || disp > 0 || out > 0);
  const phaseLabel = (typeof o.phaseLabel === "string" && o.phaseLabel.trim()) ||
    (phase === "waiting_ttft"
      ? "等待首字"
      : phase === "thinking"
        ? (isSilentThinking ? "静默推理" : "思考中")
        : active
          ? "输出中"
          : (hasHistory ? "已完成" : "空闲"));
  return {
    active,
    phase,
    phaseLabel,
    displayTokensPerSec: disp,
    liveTokensPerSec: live,
    avgTokensPerSec: avg,
    peakTokensPerSec: peak,
    outputTokens: out,
    thinkingTokens: think,
    responseTokens: resp,
    elapsedGenSec,
    thinkingElapsedSec,
    isSilentThinking,
    isExact: Boolean(o.isExact),
    ttftMs: Math.round(num(o.ttftMs, 0)),
    hasHistory,
  };
}

export function normSubTokenUsage(raw) {
  const o = raw && typeof raw === "object" ? raw : {};
  const inputTokens = Math.round(num(o.inputTokens, 0));
  const cacheReadTokens = Math.round(num(o.cacheReadTokens, 0));
  const outputTokens = Math.round(num(o.outputTokens, 0));
  const thinkingTokens = Math.round(num(o.thinkingTokens, 0));
  const netTokens = o.netTokens !== undefined ? Math.round(num(o.netTokens, 0)) : (inputTokens + outputTokens);
  const denom = inputTokens + cacheReadTokens;
  const hasCacheData = o.hasCacheData !== undefined ? Boolean(o.hasCacheData) : denom > 0;
  const cacheHitPct = o.cacheHitPct !== undefined
    ? num(o.cacheHitPct, 0)
    : (denom > 0 ? Math.round((cacheReadTokens / denom) * 1000) / 10 : 0);
  const lastTurnCacheTokens = Math.round(num(o.lastTurnCacheTokens, 0));
  const lastTurnInputTokens = Math.round(num(o.lastTurnInputTokens, 0));
  const lastTurnDenom = lastTurnInputTokens + lastTurnCacheTokens;
  const lastTurnTotalTokens = o.lastTurnTotalTokens !== undefined
    ? Math.round(num(o.lastTurnTotalTokens, 0))
    : lastTurnDenom;
  const rawLastPct = optNum(o.lastTurnCacheHitPct);
  const lastTurnCacheHitPct = rawLastPct !== null
    ? rawLastPct
    : (o.lastTurnCacheHitPct === null
      ? null
      : (lastTurnDenom > 0 ? Math.round((lastTurnCacheTokens / lastTurnDenom) * 1000) / 10 : null));
  const cacheMissStreak = Math.round(num(o.cacheMissStreak, 0));
  const lastTurnCacheExempt = Boolean(o.lastTurnCacheExempt);
  return {
    netTokens,
    inputTokens,
    cacheReadTokens,
    outputTokens,
    thinkingTokens,
    cacheHitPct,
    hasCacheData,
    lastTurnCacheHitPct,
    lastTurnCacheTokens,
    lastTurnInputTokens,
    lastTurnTotalTokens,
    cacheMissStreak,
    lastTurnCacheExempt,
  };
}

export function normTokenUsage(raw) {
  const o = raw && typeof raw === "object" ? raw : {};
  const base = normSubTokenUsage(o);
  const grossTokens = o.grossTokens !== undefined
    ? Math.round(num(o.grossTokens, 0))
    : (base.inputTokens + base.cacheReadTokens + base.outputTokens);
  const thinkingTokens = Math.round(num(o.thinkingTokens, base.thinkingTokens));
  const subagentsThinkingTokens = Math.round(num(o.subagentsThinkingTokens, 0));
  const selfThinkingTokens = o.selfThinkingTokens !== undefined
    ? Math.round(num(o.selfThinkingTokens, 0))
    : Math.max(0, thinkingTokens - subagentsThinkingTokens);
  const lastTurnThinkingTokens = Math.round(num(o.lastTurnThinkingTokens, 0));
  const lastTurnOutputTokens = Math.round(num(o.lastTurnOutputTokens, 0));
  const lastTurnThinkingShare = o.lastTurnThinkingShare !== undefined
    ? num(o.lastTurnThinkingShare, 0)
    : (lastTurnOutputTokens > 0 ? Math.round((lastTurnThinkingTokens / lastTurnOutputTokens) * 1000) / 10 : 0);
  return {
    ...base,
    grossTokens,
    thinkingTokens,
    selfThinkingTokens,
    subagentsThinkingTokens,
    lastTurnThinkingTokens,
    lastTurnOutputTokens,
    lastTurnThinkingShare,
    isOverthinking: Boolean(o.isOverthinking),
    responseTokens: Math.round(num(o.responseTokens, 0)),
    subNetTokens: Math.round(num(o.subNetTokens, 0)),
    subCacheReadTokens: Math.round(num(o.subCacheReadTokens, 0)),
    subCount: Math.round(num(o.subCount, 0)),
    turnCount: Math.round(num(o.turnCount, 0)),
  };
}

function normNativeRetry(raw) {
  if (!raw || typeof raw !== "object") return null;
  const attempt = Math.round(num(raw.attempt, 0));
  const maxAttempts = Math.round(num(raw.maxAttempts, 0));
  const retryAt = num(raw.retryAt, 0);
  const remainingSec = num(raw.remainingSec, 0);
  if (attempt <= 0 && maxAttempts <= 0 && retryAt <= 0 && remainingSec <= 0) return null;
  return {
    attempt: Math.max(1, attempt),
    maxAttempts,
    retryAt,
    remainingSec,
    isQuotaExhausted: Boolean(raw.isQuotaExhausted),
  };
}

export function normalizeSchemaHealth(raw) {
  const o = raw && typeof raw === "object" ? raw : {};
  const warnings = Array.isArray(o.warnings)
    ? o.warnings.map((w) => String(w || "").trim()).filter(Boolean)
    : [];
  return {
    degraded: Boolean(o.degraded),
    warnings,
    jetboxActive: Boolean(o.jetboxActive),
  };
}

export function normalizeTask(raw, nowSec, pinnedSet) {
  const d = raw && typeof raw === "object" ? raw : {};
  const cid = String(d.conversationId || "").trim();
  const lsId = String(d.lsInstanceId || "local").trim();
  const taskKey = String(d.taskKey || `${lsId}:${cid}`);
  const ctx = d.context || d.contextWindowUsage || {};
  const grp = ctx.groups || {};
  const used = num(ctx.used, 0);
  const max = num(ctx.max, 0);
  const ctxHasData = ctx.hasData !== undefined
    ? Boolean(ctx.hasData)
    : (used > 0 || num(grp.systemPrompt, 0) + num(grp.extensions, 0) + num(grp.tools, 0) + num(grp.chatMessages, 0) > 0);
  const rawPct = ctx.percent !== undefined ? num(ctx.percent, 0) : (max > 0 ? (used / max) * 100 : 0);
  const pct = max > 0 ? ((used > max) ? Math.max(rawPct, (used / max) * 100) : Math.max(0, rawPct)) : 0;

  const hb = d.heartbeat || {};
  const ra = hb.retryAlert;
  const raObj = ra && typeof ra === "object" ? ra : null;
  const alertMsg = typeof ra === "string"
    ? ra.trim()
    : (raObj && typeof raObj.message === "string" ? raObj.message.trim() : "");
  const retryAlert = (raObj || alertMsg || ra === true)
    ? {
        attempt: Math.round(num(raObj && raObj.attempt, ra === true ? 1 : 0)),
        consecutiveErrors: Math.round(num(raObj && raObj.consecutiveErrors, ra === true ? 1 : 0)),
        isTimeout: Boolean(raObj && raObj.isTimeout),
        isInterrupted: Boolean(raObj && raObj.isInterrupted),
        isServerRestart: Boolean(raObj && raObj.isServerRestart),
        isQuotaExhausted: Boolean(raObj && raObj.isQuotaExhausted),
        ageSec: optNum(raObj && raObj.ageSec),
        message: alertMsg,
      }
    : null;
  const nativeRetry = normNativeRetry(hb.nativeRetry);

  const rawSubs = Array.isArray(d.activeSubagents) ? d.activeSubagents : [];
  const subs = rawSubs
    .filter((s) => s && typeof s === "object" && (
      s.agentKind !== "swarm_monitor" ||
      s.hasError ||
      s.running ||
      s.isWaitingApproval ||
      String(s.state || "").toLowerCase() === "running" ||
      s.isStalled
    ))
    .map((s) => {
      const sState = String(s.state || (s.running ? "running" : "waiting")).toLowerCase();
      const sErr = Boolean(s.hasError || sState === "error");
      const sWaitApproval = Boolean(s.isWaitingApproval && !sErr);
      const sRunning = (s.running !== false && sState === "running" && !sErr) || sWaitApproval;
      const subUsed = num(s.context && s.context.used, 0);
      const subMax = num(s.context && s.context.max, 0);
      const subHasData = (s.context && s.context.hasData !== undefined) ? Boolean(s.context.hasData) : (subUsed > 0);
      const subRawPct = s.context && s.context.percent !== undefined
        ? num(s.context.percent, 0)
        : (subMax > 0 ? (subUsed / subMax) * 100 : 0);
      const sRawBg = s.bgScript && typeof s.bgScript === "object" ? s.bgScript : null;
      const sBgIdx = sRawBg ? optNum(sRawBg.stepIndex) : null;
      const sBgScript = sRawBg
        ? {
            kind: String(sRawBg.kind || "command"),
            toolName: String(sRawBg.toolName || "").replace(/^CORTEX_STEP_TYPE_/i, ""),
            stepIndex: sBgIdx !== null ? Math.round(sBgIdx) : null,
            startedAt: num(sRawBg.startedAt, 0),
            elapsedSec: num(sRawBg.elapsedSec, 0),
            durationSec: num(sRawBg.durationSec, 0),
            logUri: String(sRawBg.logUri || ""),
            isStalled: Boolean(sRawBg.isStalled),
          }
        : null;
      return {
        conversationId: String(s.conversationId || ""),
        agentKind: String(s.agentKind || "subagent"),
        name: String(s.name || shortCid(s.conversationId) || "子代理"),
        modelLabel: String(s.modelLabel || "Auto"),
        state: sErr ? "error" : (sRunning ? "running" : "waiting"),
        running: sRunning,
        isWaitingApproval: sWaitApproval,
        waitingApprovalTool: String(s.waitingApprovalTool || "").trim(),
        hasError: sErr,
        isQuotaExhausted: Boolean(s.isQuotaExhausted),
        isStalled: Boolean(s.isStalled),
        runningStepIndex: typeof s.runningStepIndex === "number" ? Math.round(s.runningStepIndex) : -1,
        currentTool: String(s.currentTool || (sWaitApproval ? "等待审批" : (sRunning ? "执行中" : ""))).replace(/^CORTEX_STEP_TYPE_/i, ""),
        stepCount: Math.round(num(s.stepCount, 0)),
        elapsedSec: num(s.elapsedSec, 0),
        errorReason: String(s.errorReason || ""),
        bgScript: sBgScript,
        context: {
          used: subUsed,
          max: subMax,
          hasData: subHasData,
          percent: subMax > 0 ? ((subUsed > subMax) ? Math.max(subRawPct, (subUsed / subMax) * 100) : Math.max(0, subRawPct)) : 0,
        },
        tokenSpeed: normSpeed(s.tokenSpeed),
        tokenUsage: normSubTokenUsage(s.tokenUsage),
      };
    });

  const rawSwarm = d.swarmSummary && typeof d.swarmSummary === "object" ? d.swarmSummary : {};
  let calcSubRun = 0;
  let calcSubWait = 0;
  let calcSubErr = 0;
  let calcSubWaitApproval = 0;
  let subLiveSum = 0;
  let calcSubWaitingTtft = false;
  let calcSubAnyGenerating = false;
  for (const s of subs) {
    if (s.isWaitingApproval) calcSubWaitApproval++;
    if (s.running) calcSubRun++;
    else if (s.hasError) calcSubErr++;
    else calcSubWait++;
    if (s.running && s.tokenSpeed.active && s.tokenSpeed.phase !== "waiting_ttft") {
      subLiveSum += s.tokenSpeed.displayTokensPerSec;
      calcSubAnyGenerating = true;
    }
    if (s.running && s.tokenSpeed.active && s.tokenSpeed.phase === "waiting_ttft") calcSubWaitingTtft = true;
  }
  const calcSubLiveTps = Math.round(subLiveSum * 10) / 10;

  const hasDetailedSubs = subs.length > 0;
  const rawSwarmRun = rawSwarm.runningCount !== undefined ? Math.max(0, Math.round(num(rawSwarm.runningCount, 0))) : 0;
  const rawSwarmErr = rawSwarm.errorCount !== undefined ? Math.max(0, Math.round(num(rawSwarm.errorCount, 0))) : 0;
  const rawSwarmWaitApproval = rawSwarm.waitingApprovalCount !== undefined ? Math.max(0, Math.round(num(rawSwarm.waitingApprovalCount, 0))) : 0;
  const rawSwarmTot = rawSwarm.totalCount !== undefined ? Math.max(0, Math.round(num(rawSwarm.totalCount, 0))) : 0;
  const rawSwarmWait = rawSwarm.waitingCount !== undefined
    ? Math.max(0, Math.round(num(rawSwarm.waitingCount, 0)))
    : Math.max(0, rawSwarmTot - rawSwarmRun - rawSwarmErr);

  const swarmSummary = {
    isSwarm: rawSwarm.isSwarm !== undefined
      ? Boolean(rawSwarm.isSwarm)
      : Boolean(subs.some((s) => s.agentKind === "swarm_worker") || subs.length >= 3),
    runningCount: hasDetailedSubs ? calcSubRun : rawSwarmRun,
    waitingCount: hasDetailedSubs ? calcSubWait : rawSwarmWait,
    waitingApprovalCount: hasDetailedSubs ? calcSubWaitApproval : rawSwarmWaitApproval,
    errorCount: hasDetailedSubs ? calcSubErr : rawSwarmErr,
    totalCount: hasDetailedSubs ? subs.length : rawSwarmTot,
    liveTokensPerSec: rawSwarm.liveTokensPerSec !== undefined ? num(rawSwarm.liveTokensPerSec, calcSubLiveTps) : calcSubLiveTps,
    anyWaitingTtft: rawSwarm.anyWaitingTtft !== undefined ? Boolean(rawSwarm.anyWaitingTtft) : calcSubWaitingTtft,
    anyGenerating: rawSwarm.anyGenerating !== undefined ? Boolean(rawSwarm.anyGenerating) : calcSubAnyGenerating,
  };

  const rawBg = hb.bgScript && typeof hb.bgScript === "object" ? hb.bgScript : null;
  const rawBgStepIdx = rawBg ? optNum(rawBg.stepIndex) : null;
  const bgScript = rawBg
    ? {
        kind: String(rawBg.kind || "command"),
        toolName: String(rawBg.toolName || "").replace(/^CORTEX_STEP_TYPE_/i, ""),
        stepIndex: rawBgStepIdx !== null ? Math.round(rawBgStepIdx) : null,
        startedAt: num(rawBg.startedAt, 0),
        elapsedSec: num(rawBg.elapsedSec, 0),
        durationSec: num(rawBg.durationSec, 0),
        logUri: String(rawBg.logUri || ""),
        isStalled: Boolean(rawBg.isStalled),
      }
    : null;

  const tokenSpeed = normSpeed(d.tokenSpeed);
  const hbStateLower = String(hb.state || "idle").toLowerCase();
  const isWaitingApproval = Boolean(
    hb.isWaitingApproval || hbStateLower === "waiting_approval" || swarmSummary.waitingApprovalCount > 0
  );
  const isServerRestartAlert = Boolean(raObj && raObj.isServerRestart);
  const hasHbAlert = !isServerRestartAlert && (
    Boolean(alertMsg) ||
    Boolean(retryAlert && (retryAlert.isTimeout || retryAlert.isInterrupted || retryAlert.isQuotaExhausted || retryAlert.attempt > 0 || retryAlert.consecutiveErrors > 0)) ||
    ["interrupted", "retrying", "error", "quota_exhausted"].includes(hbStateLower) ||
    hb.stateLabel === "断流待续" || hb.stateLabel === "重试告警" || hb.stateLabel === "超时中断" || hb.stateLabel === "异常中断" || hb.stateLabel === "配额耗尽"
  );

  let bucket = String(d.bucket || d.tier || "").toUpperCase();
  if (!["ALERT", "RUNNING", "RECENT", "IDLE"].includes(bucket)) {
    if (hasHbAlert || Boolean(hb.isStalled) || swarmSummary.errorCount > 0) bucket = "ALERT";
    else if (
      Boolean(hb.isRunning) ||
      hbStateLower === "running_bg_script" ||
      isWaitingApproval ||
      tokenSpeed.active ||
      swarmSummary.runningCount > 0 ||
      String(d.status || "").toUpperCase() === "RUNNING"
    ) bucket = "RUNNING";
    else if (d.justFinishedAt && (nowSec - num(d.justFinishedAt, 0)) <= 180) bucket = "RECENT";
    else bucket = "IDLE";
  }
  if (bucket === "IDLE" && (hasHbAlert || Boolean(hb.isStalled) || swarmSummary.errorCount > 0)) bucket = "ALERT";

  const justFinishedAt = num(d.justFinishedAt, 0);
  const rawGroupsRaw = Array.isArray(ctx.rawGroups) ? ctx.rawGroups : [];
  const rawGroups = rawGroupsRaw
    .filter((g) => g && typeof g === "object" && num(g.tokens, 0) > 0 && String(g.name || "").trim())
    .slice(0, 16)
    .map((g) => ({
      name: String(g.name || "").trim(),
      cat: String(g.cat || "ext").trim(),
      tokens: Math.round(num(g.tokens, 0)),
    }));
  const rawTopChildren = Array.isArray(ctx.topChildren) ? ctx.topChildren : [];
  const topChildren = rawTopChildren
    .filter((c) => c && typeof c === "object" && num(c.tokens, 0) > 0 && String(c.displayName || c.name || "").trim())
    .slice(0, 6)
    .map((c) => ({
      group: String(c.group || "").trim(),
      name: String(c.name || "").trim(),
      displayName: String(c.displayName || c.name || "").trim(),
      tokens: Math.round(num(c.tokens, 0)),
    }));

  const rawMq = d.modelQuota && typeof d.modelQuota === "object" ? d.modelQuota : null;
  const mqFrac = rawMq && rawMq.remainingFraction !== undefined ? clamp(num(rawMq.remainingFraction, 1), 0, 1) : null;
  const modelQuota = mqFrac !== null
    ? {
        remainingFraction: mqFrac,
        remainingPct: Math.round(num(rawMq.remainingPct, mqFrac * 100)),
        resetTime: String(rawMq.resetTime || "").trim(),
        isLow: Boolean(rawMq.isLow || mqFrac <= 0.2),
      }
    : null;

  return {
    taskKey,
    lsInstanceId: lsId,
    cid,
    title: String(d.title || `会话 ${shortCid(cid)}`),
    workspaceName: String(d.workspaceName || ""),
    branchName: String(d.branchName || ""),
    modelLabel: String(d.modelLabel || "Auto").trim() || "Auto",
    routedModelLabel: String(d.routedModelLabel || "").trim(),
    tierAlias: String(d.tierAlias || "").trim(),
    thinkingLevel: Math.max(0, Math.round(num(d.thinkingLevel, 0))),
    serialToolExec: Boolean(d.serialToolExec),
    modelQuota,
    bucket,
    isPinned: Boolean(d.isPinned || (pinnedSet && pinnedSet.has(cid))),
    runBatchStartedAt: num(d.runBatchStartedAt, 0),
    justFinishedAt,
    finishedAgoSec: justFinishedAt > 0 ? Math.max(0, nowSec - justFinishedAt) : 0,
    lastModifiedAt: num(d.lastModifiedAt, 0),
    used,
    max,
    pct,
    ctxHasData,
    groups: {
      sys: num(grp.systemPrompt, 0),
      ext: num(grp.extensions, 0),
      tools: num(grp.tools, 0),
      chat: num(grp.chatMessages, 0),
    },
    rawGroups,
    compactionCount: Math.max(0, Math.round(num(ctx.compactionCount, 0))),
    estimatedAfterCompaction: Boolean(ctx.estimatedAfterCompaction),
    topChildren,
    anyGenerating: d.anyGenerating !== undefined
      ? Boolean(d.anyGenerating)
      : Boolean((tokenSpeed.active && tokenSpeed.phase !== "waiting_ttft") || swarmSummary.anyGenerating),
    tokenSpeed,
    tokenUsage: normTokenUsage(d.tokenUsage),
    hb: {
      state: String(hb.state || "idle"),
      stateLabel: String(hb.stateLabel || ""),
      isRunning: Boolean(hb.isRunning),
      isWaitingApproval,
      subagentWaitingApprovalCount: Math.round(num(hb.subagentWaitingApprovalCount, 0)),
      waitingApprovalSubagent: String(hb.waitingApprovalSubagent || "").trim(),
      isStalled: Boolean(hb.isStalled),
      hasAlert: hasHbAlert,
      retryAlert,
      nativeRetry,
      stepIndex: Math.round(num(hb.stepIndex, 0)),
      runningStepIndex: typeof hb.runningStepIndex === "number" ? hb.runningStepIndex : -1,
      toolName: String(hb.toolName || "").replace(/^CORTEX_STEP_TYPE_/i, ""),
      elapsedSec: num(hb.elapsedSec, 0),
      alertMsg,
      bgScript,
    },
    swarmSummary,
    subs,
  };
}
