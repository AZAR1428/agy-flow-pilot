#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Task classification, swarm members.json enrichment, summary finalization, and compact payload views."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Optional

from .proto_utils import (
    build_root_token_usage,
    build_subagent_token_usage,
    extract_subagent_name,
    humanize_context_driver,
    is_intentional_wait_step,
    is_quota_exhausted_text,
    live_tps,
    needs_model_label_refresh,
    normalize_tool_key,
    parse_iso_ts,
    safe_cid,
    short_run_status,
    stat_mtime_and_size,
    stat_mtime_ns,
    sum_usage_by_gm,
    to_int_safe,
    write_json_atomic,
)
from .reducer import (
    collect_hb_log_checks_locked,
    compute_token_speed_locked,
    extract_waiting_step_from_summary,
    find_active_bg_script_locked,
    find_foreground_running_step_locked,
    find_waiting_approval_step_locked,
)
from .tunables import ACTIVE_ROOT_STATUSES, NORMAL_TERM_KEYWORDS, TUNABLES

_OBSERVER_NAME_RE = re.compile(r"^(?:monitor|narrator)(?:-\d+)?$", re.IGNORECASE)


def is_subagent_summary(cid: str, summary: dict[str, Any]) -> bool:
    meta = summary.get("trajectoryMetadata")
    if not isinstance(meta, dict):
        return False
    parent_cid = str(meta.get("parentConversationId") or "").strip()
    root_cid = str(meta.get("rootConversationId") or "").strip()
    if (parent_cid and parent_cid != cid) or (root_cid and root_cid != cid):
        return True
    if int(meta.get("nestingDepth") or 0) > 0 or meta.get("subagentSpec"):
        return True
    script = meta.get("agentScript")
    return isinstance(script, dict) and bool(script.get("subagent"))


def classify_agent_kind(cid: str, summary: dict[str, Any]) -> str:
    if not is_subagent_summary(cid, summary):
        return "root"
    meta = summary.get("trajectoryMetadata") if isinstance(summary.get("trajectoryMetadata"), dict) else {}
    script = meta.get("agentScript") if isinstance(meta.get("agentScript"), dict) else {}
    spec = meta.get("subagentSpec") if isinstance(meta.get("subagentSpec"), dict) else {}
    script_name = str(script.get("name") or "").strip().lower()
    if script_name and _OBSERVER_NAME_RE.match(script_name):
        return "swarm_monitor"
    if str(spec.get("typeName") or "").strip().lower() == "worker" or bool(script.get("subagent")):
        return "swarm_worker"
    return "subagent"


def resolve_root_cid(cid: str, summaries: dict[str, dict[str, Any]]) -> str:
    cur = cid
    visited: set[str] = set()
    for _ in range(8):
        if not cur or cur in visited:
            break
        visited.add(cur)
        s = summaries.get(cur)
        if not isinstance(s, dict):
            break
        if not is_subagent_summary(cur, s):
            return cur
        meta = s.get("trajectoryMetadata") if isinstance(s.get("trajectoryMetadata"), dict) else {}
        r_cid = str(meta.get("rootConversationId") or "").strip()
        p_cid = str(meta.get("parentConversationId") or "").strip()
        if r_cid and r_cid != cur and r_cid in summaries and not is_subagent_summary(r_cid, summaries[r_cid]):
            return r_cid
        nxt = p_cid if (p_cid and p_cid != cur) else r_cid
        if not nxt or nxt == cur:
            break
        cur = nxt
    s0 = summaries.get(cid)
    if isinstance(s0, dict):
        meta0 = s0.get("trajectoryMetadata") if isinstance(s0.get("trajectoryMetadata"), dict) else {}
        fallback = str(meta0.get("rootConversationId") or meta0.get("parentConversationId") or "").strip()
        if fallback and fallback != cid:
            return fallback
    return ""


def is_subagent_abnormal(
    summary: dict[str, Any],
    s_status: str,
    term_reason: str,
    now: float,
    root_is_running: bool = False,
    root_status: str = "",
    root_last_mod: float = 0.0,
    root_last_user_input: float = 0.0,
) -> bool:
    is_err = s_status in ("ERROR", "FAILED", "ABORTED")
    if not is_err:
        if not term_reason or any(ok_kw in term_reason for ok_kw in NORMAL_TERM_KEYWORDS):
            return False
        if not (
            any(
                kw in term_reason
                for kw in ("ERROR", "DEADLINE", "QUOTA", "EXCEEDED", "INTERRUPTED", "PANIC", "RESOURCE_EXHAUSTED", "429", "RATE_LIMIT")
            )
            or is_quota_exhausted_text(term_reason)
        ):
            return False
    mod_ts = parse_iso_ts(str(summary.get("lastModifiedTime") or summary.get("createdTime") or ""))
    if mod_ts > 0.0:
        if (now - mod_ts) >= 1800.0:
            return False
        if root_last_user_input > 0.0 and root_last_user_input > mod_ts + 2.0:
            return False
        if (
            not root_is_running
            and root_status not in ("ERROR", "FAILED", "ABORTED")
            and root_last_mod > 0.0
            and root_last_mod > mod_ts + 5.0
        ):
            return False
    return True


def summary_sort_ts(summary: dict[str, Any]) -> float:
    ann = summary.get("annotations") if isinstance(summary.get("annotations"), dict) else {}
    return max(
        parse_iso_ts(str(ann.get("lastUserViewTime") or "")),
        parse_iso_ts(str(summary.get("lastUserInputTime") or "")),
        parse_iso_ts(str(summary.get("lastModifiedTime") or "")),
        parse_iso_ts(str(summary.get("createdTime") or "")),
    )


def extract_title(cid: str, summary: dict[str, Any]) -> str:
    ann = summary.get("annotations") if isinstance(summary.get("annotations"), dict) else {}
    for candidate in (ann.get("title"), summary.get("summary")):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return f"会话 {cid[:8]}"


def is_offline_remote_cache_summary(summary: Optional[dict[str, Any]]) -> bool:
    return isinstance(summary, dict) and bool(
        summary.get("offlineRemoteControlCache", False) or summary.get("offline_remote_control_cache", False)
    )


def load_swarm_members(
    app_data_dir: Path,
    root_cid: str,
    cache: dict[str, tuple[int, int, dict[str, dict[str, Any]]]],
) -> dict[str, dict[str, Any]]:
    """Best-effort mtime-cached lookup of /swarm roster metadata from .system_generated/swarm/members.json."""
    if not root_cid:
        return {}
    sk = safe_cid(root_cid)
    target = app_data_dir / "brain" / sk / ".system_generated" / "swarm" / "members.json"
    m_ns, sz = stat_mtime_and_size(str(target))
    if m_ns <= 0 or sz <= 0:
        cache.pop(sk, None)
        return {}

    sig = (m_ns, sz)
    cached = cache.get(sk)
    if cached is not None and cached[0] == sig[0] and cached[1] == sig[1]:
        return cached[2]

    members: dict[str, dict[str, Any]] = {}

    def _add_entry(v_obj: dict[str, Any], fallback_name: str = "") -> None:
        cid_v = str(
            v_obj.get("conversation_id")
            or v_obj.get("conversationId")
            or v_obj.get("cascadeId")
            or v_obj.get("id")
            or ""
        ).strip()
        if not cid_v:
            return
        lbl_v = str(
            v_obj.get("roster_name")
            or v_obj.get("rosterName")
            or v_obj.get("name")
            or fallback_name
            or ""
        ).strip()
        role_v = str(v_obj.get("role") or "").strip().lower()
        phase_v = str(v_obj.get("phase") or "").strip().upper()
        wake_v = str(v_obj.get("wake_mode") or v_obj.get("wakeMode") or "").strip().lower()
        killed_v = bool(v_obj.get("killed", False)) or phase_v == "KILLED"
        model_v = str(
            v_obj.get("applied_model")
            or v_obj.get("appliedModel")
            or v_obj.get("model")
            or v_obj.get("desired_model")
            or v_obj.get("desiredModel")
            or ""
        ).strip()
        members[cid_v] = {
            "name": lbl_v,
            "role": role_v,
            "phase": phase_v,
            "wakeMode": wake_v,
            "killed": killed_v,
            "model": model_v,
        }

    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        entries: list[Any] = []
        if isinstance(raw, list):
            entries = raw
        elif isinstance(raw, dict):
            if isinstance(raw.get("members"), list):
                entries = raw["members"]
            elif isinstance(raw.get("members"), dict):
                for k_name, v_obj in raw["members"].items():
                    if isinstance(v_obj, dict):
                        _add_entry(v_obj, str(k_name))
                    elif isinstance(v_obj, str) and v_obj.strip():
                        members[str(k_name).strip()] = {
                            "name": v_obj.strip(),
                            "role": "",
                            "phase": "",
                            "wakeMode": "",
                            "killed": False,
                        }
            else:
                for k_name, v_obj in raw.items():
                    if isinstance(v_obj, dict):
                        _add_entry(v_obj, str(k_name))
                    elif isinstance(v_obj, str) and v_obj.strip() and k_name:
                        members[str(k_name).strip()] = {
                            "name": v_obj.strip(),
                            "role": "",
                            "phase": "",
                            "wakeMode": "",
                            "killed": False,
                        }
        for item in entries:
            if isinstance(item, dict):
                _add_entry(item)
    except Exception:
        members = {}

    if len(cache) > 64:
        cache.clear()
    cache[sk] = (sig[0], sig[1], members)
    return members


def finalize_tasks_and_summary(tasks_out: list[dict[str, Any]]) -> dict[str, Any]:
    """Deterministic MAX_RECENT_CARDS cap, anti-jitter bucket sort, and global summary with waitingApprovalCount."""
    recent_tasks = [t for t in tasks_out if t.get("bucket") == "RECENT"]
    if len(recent_tasks) > TUNABLES.MAX_RECENT_CARDS:
        recent_tasks.sort(key=lambda x: float(x.get("justFinishedAt") or 0.0), reverse=True)
        demote_keys = {t.get("taskKey") for t in recent_tasks[TUNABLES.MAX_RECENT_CARDS :]}
        for t in tasks_out:
            if t.get("taskKey") in demote_keys:
                t["bucket"] = "IDLE"

    bucket_rank = {"ALERT": 0, "RUNNING": 2, "RECENT": 3, "IDLE": 4}

    def _sort_key(item: dict[str, Any]) -> tuple[int, float, str]:
        b = str(item.get("bucket") or "IDLE")
        rank = 0 if b == "ALERT" else (1 if item.get("isPinned") else bucket_rank.get(b, 4))
        if rank <= 2:
            return (
                rank,
                float(item.get("runBatchStartedAt") or item.get("lastModifiedAt") or 0.0),
                str(item.get("taskKey") or ""),
            )
        if rank == 3:
            return (rank, -float(item.get("justFinishedAt") or 0.0), str(item.get("taskKey") or ""))
        return (rank, -float(item.get("lastModifiedAt") or 0.0), str(item.get("taskKey") or ""))

    tasks_out.sort(key=_sort_key)
    total_live_tps = round(sum(float(t.get("effectiveLiveTps") or 0.0) for t in tasks_out), 1)
    waiting_approval_cnt = sum(
        1
        for t in tasks_out
        if bool((t.get("heartbeat") or {}).get("isWaitingApproval"))
        or str((t.get("heartbeat") or {}).get("state") or "") == "waiting_approval"
        or int((t.get("swarmSummary") or {}).get("waitingApprovalCount") or 0) > 0
        or any(bool(sub_i.get("isWaitingApproval")) for sub_i in (t.get("activeSubagents") or []))
    )
    return {
        "runningCount": sum(1 for t in tasks_out if t.get("bucket") == "RUNNING"),
        "alertCount": sum(1 for t in tasks_out if t.get("bucket") == "ALERT"),
        "waitingApprovalCount": waiting_approval_cnt,
        "recentCount": sum(1 for t in tasks_out if t.get("bucket") == "RECENT"),
        "idleCount": sum(1 for t in tasks_out if t.get("bucket") == "IDLE"),
        "totalLiveTps": total_live_tps,
        "anyWaitingTtft": any(
            bool(t.get("anyWaitingTtft"))
            or bool((t.get("tokenSpeed") or {}).get("active") and (t.get("tokenSpeed") or {}).get("phase") == "waiting_ttft")
            or bool((t.get("swarmSummary") or {}).get("anyWaitingTtft"))
            for t in tasks_out
        ),
        "anyGenerating": bool(
            total_live_tps > 0.0
            and any(
                bool(t.get("anyGenerating"))
                or bool(
                    (t.get("tokenSpeed") or {}).get("active")
                    and (t.get("tokenSpeed") or {}).get("phase") != "waiting_ttft"
                    and live_tps(t.get("tokenSpeed")) > 0.0
                )
                or bool((t.get("swarmSummary") or {}).get("anyGenerating"))
                for t in tasks_out
            )
        ),
    }


def build_compact_tasks_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Slim capsule payload omitting idle history list and topChildren/subagent detail bloat."""
    compact_tasks: list[dict[str, Any]] = []
    for t in payload.get("tasks") or []:
        if not isinstance(t, dict):
            continue
        bucket = str(t.get("bucket") or "IDLE")
        if bucket == "IDLE" and not bool(t.get("isPinned")):
            continue
        ctx = t.get("context") if isinstance(t.get("context"), dict) else {}
        ts = t.get("tokenSpeed") if isinstance(t.get("tokenSpeed"), dict) else {}
        hb = t.get("heartbeat") if isinstance(t.get("heartbeat"), dict) else {}
        sw = t.get("swarmSummary") if isinstance(t.get("swarmSummary"), dict) else {}
        mq = t.get("modelQuota") if isinstance(t.get("modelQuota"), dict) else None
        compact_item: dict[str, Any] = {
            "taskKey": t.get("taskKey", ""),
            "lsInstanceId": t.get("lsInstanceId", ""),
            "conversationId": t.get("conversationId", ""),
            "title": t.get("title", ""),
            "isPinned": bool(t.get("isPinned")),
            "bucket": bucket,
            "status": t.get("status", "IDLE"),
            "runBatchStartedAt": t.get("runBatchStartedAt", 0.0),
            "justFinishedAt": t.get("justFinishedAt", 0.0),
            "lastModifiedAt": t.get("lastModifiedAt", 0.0),
            "modelLabel": t.get("modelLabel", ""),
            "effectiveLiveTps": t.get("effectiveLiveTps", 0.0),
            "anyWaitingTtft": bool(t.get("anyWaitingTtft")),
            "anyGenerating": bool(t.get("anyGenerating")),
            "context": {
                "used": ctx.get("used", 0),
                "max": ctx.get("max", 0),
                "percent": ctx.get("percent", 0.0),
            },
            "tokenSpeed": {
                "active": bool(ts.get("active")),
                "phase": ts.get("phase", "idle"),
                "phaseLabel": ts.get("phaseLabel", ""),
                "displayTokensPerSec": ts.get("displayTokensPerSec", 0.0),
                "elapsedGenSec": ts.get("elapsedGenSec", 0.0),
                "isSilentThinking": bool(ts.get("isSilentThinking")),
                "thinkingElapsedSec": float(ts.get("thinkingElapsedSec") or 0.0),
            },
            "heartbeat": {
                "state": hb.get("state", "idle"),
                "stateLabel": hb.get("stateLabel", ""),
                "isRunning": bool(hb.get("isRunning")),
                "isWaitingApproval": bool(hb.get("isWaitingApproval")),
                "isStalled": bool(hb.get("isStalled")),
                "retryAlert": bool(hb.get("retryAlert")),
                "nativeRetry": hb.get("nativeRetry"),
            },
            "swarmSummary": {
                "isSwarm": bool(sw.get("isSwarm")),
                "totalCount": sw.get("totalCount", 0),
                "runningCount": sw.get("runningCount", 0),
                "waitingApprovalCount": int(sw.get("waitingApprovalCount") or 0),
                "errorCount": sw.get("errorCount", 0),
                "liveTokensPerSec": sw.get("liveTokensPerSec", 0.0),
                "anyWaitingTtft": bool(sw.get("anyWaitingTtft")),
                "anyGenerating": bool(sw.get("anyGenerating")),
            },
        }
        if mq is not None and mq.get("isLow"):
            compact_item["modelQuota"] = mq
        compact_tasks.append(compact_item)
    hud_status = payload.get("hudWindow") or {"running": False, "visible": False}
    return {
        "ok": True,
        "compact": True,
        "rev": payload.get("rev", 0),
        "timestamp": payload.get("timestamp", 0.0),
        "lsInstanceId": payload.get("lsInstanceId", ""),
        "schemaHealth": payload.get("schemaHealth") or {"degraded": False, "warnings": [], "jetboxActive": False},
        "summary": payload.get("summary") or {},
        "config": payload.get("config") or {},
        "hudWindow": hud_status,
        "hudRuntime": {
            "running": bool(hud_status.get("running")),
            "visible": bool(hud_status.get("visible")),
            "ownsHud": bool(hud_status.get("ownsHud")),
            "hostKind": hud_status.get("hostKind", "none"),
        },
        "fastIoStats": payload.get("fastIoStats") or {},
        "tasks": compact_tasks,
    }


def build_task_subagents_and_swarm(
    engine: Any,
    root_cid: str,
    child_entries: list[tuple[str, dict[str, Any]]],
    root_is_running: bool,
    root_last_mod: float,
    now_eval: float,
    ensure_streams: bool = False,
    stall_sec: int = 90,
    root_status: str = "",
    root_last_user_input: float = 0.0,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Build active subagents list (with /swarm members.json enrichment) and swarmSummary."""
    empty_swarm = {
        "isSwarm": False,
        "totalCount": 0,
        "totalChildren": 0,
        "runningCount": 0,
        "waitingCount": 0,
        "waitingApprovalCount": 0,
        "errorCount": 0,
        "monitorActive": False,
        "liveTokensPerSec": 0.0,
        "anyWaitingTtft": False,
        "anyGenerating": False,
    }
    if not root_cid or not child_entries:
        return [], empty_swarm

    swarm_members = load_swarm_members(engine.app_data_dir, root_cid, engine._swarm_members_cache)
    raw_children: list[
        tuple[
            str,
            dict[str, Any],
            str,
            str,
            str,
            bool,
            bool,
            bool,
            bool,
            Optional[dict[str, Any]],
            Optional[dict[str, Any]],
            bool,
            str,
            float,
        ]
    ] = []
    stall_log_checks: list[tuple[str, int, str, float]] = []
    monitor_active = has_swarm_worker = False
    running_children = waiting_workers = error_children = 0
    bg_stall_threshold = max(int(stall_sec) * 2, int(TUNABLES.BG_SCRIPT_STALL_SILENCE_SEC)) if stall_sec > 0 else 0

    with engine._lock:
        for sub_cid, summary in child_entries:
            member_info = swarm_members.get(sub_cid)
            if bool(summary.get("killed", False)) or (
                isinstance(member_info, dict) and bool(member_info.get("killed", False))
            ):
                continue
            agent_kind = classify_agent_kind(sub_cid, summary)
            if isinstance(member_info, dict):
                m_role = str(member_info.get("role") or "").strip().lower()
                m_name = str(member_info.get("name") or "").strip()
                if m_role in ("monitor", "narrator") or (m_name and _OBSERVER_NAME_RE.match(m_name)):
                    agent_kind = "swarm_monitor"
                elif agent_kind == "subagent":
                    agent_kind = "swarm_worker"
            s_status = short_run_status(str(summary.get("status") or "CASCADE_RUN_STATUS_IDLE"))
            sub_rt = engine._runtimes.get(sub_cid)
            term_reason = str(
                summary.get("latestExecutorTerminationReason")
                or (sub_rt.latest_termination_reason if sub_rt is not None else "")
                or ""
            ).upper()
            sum_mod = parse_iso_ts(str(summary.get("lastModifiedTime") or ""))
            sub_stream_live = bool(sub_rt is not None and sub_rt.stream_connected and sub_rt.stream_initial_seen)
            sub_wait_step = find_waiting_approval_step_locked(sub_rt) if sub_rt is not None else None
            if sub_wait_step is None:
                sum_wait_cand = extract_waiting_step_from_summary(summary)
                if sum_wait_cand is not None and (
                    not sub_stream_live or sum_mod > (sub_rt.last_stream_frame_at + 0.5)
                ):
                    sub_wait_step = sum_wait_cand
            sub_status_wait = False
            if sub_rt is not None and (
                short_run_status(sub_rt.raw_status) == "WAITING_FOR_USER"
                or short_run_status(sub_rt.raw_executor_loop_status) == "WAITING_FOR_USER"
            ):
                sub_status_wait = True
            elif s_status == "WAITING_FOR_USER" and (
                not sub_stream_live or sum_mod > (sub_rt.last_stream_frame_at + 0.5)
            ):
                sub_status_wait = True
            sub_is_waiting_approval = bool(sub_wait_step is not None or sub_status_wait)
            sub_waiting_tool = str(sub_wait_step.get("toolName") or "").strip() if isinstance(sub_wait_step, dict) else ""
            sub_waiting_started_at = (
                float(sub_wait_step.get("startedAt") or sub_wait_step.get("createdAt") or 0.0)
                if isinstance(sub_wait_step, dict)
                else 0.0
            )
            loop_running = engine._is_subagent_live_running_locked(sub_rt, summary, s_status)
            sub_fg = (
                find_foreground_running_step_locked(sub_rt, include_planner=False)
                if (sub_rt is not None and loop_running)
                else None
            )
            sub_fg_idx = int(sub_fg["idx"]) if isinstance(sub_fg, dict) else -1
            sub_bg = (
                find_active_bg_script_locked(
                    sub_rt,
                    exclude_step_idx=sub_fg_idx,
                    include_schedule=(agent_kind != "swarm_monitor"),
                )
                if sub_rt is not None
                else None
            )
            is_running = bool(loop_running or sub_bg is not None or sub_is_waiting_approval)
            is_abnormal = (
                False
                if is_running
                else is_subagent_abnormal(
                    summary,
                    s_status,
                    term_reason,
                    now_eval,
                    root_is_running=root_is_running,
                    root_status=root_status,
                    root_last_mod=root_last_mod,
                    root_last_user_input=root_last_user_input,
                )
            )

            if agent_kind == "swarm_monitor":
                if is_running or engine._has_active_schedule_timer_locked(sub_rt):
                    monitor_active = True
                if not is_running and not is_abnormal:
                    continue
                if is_running:
                    running_children += 1
                elif is_abnormal:
                    error_children += 1
                if stall_sec > 0 and not is_abnormal and is_running and isinstance(sub_fg, dict):
                    fg_tool = str(sub_fg.get("toolName") or "").strip()
                    fg_type = str(sub_fg.get("type") or "")
                    if fg_tool and not sub_fg.get("isDaemon") and not is_intentional_wait_step(fg_tool, fg_type):
                        eff_st = float(sub_fg.get("startedAt") or sub_fg.get("createdAt") or 0.0)
                        run_s = float(sub_fg.get("runningSince") or 0.0)
                        fg_start = max(eff_st, run_s) if run_s > 0.0 else eff_st
                        if fg_start > 0.0 and (now_eval - fg_start) >= stall_sec:
                            fg_log_uri = str(sub_fg.get("logUri") or "").strip()
                            if normalize_tool_key(fg_tool) == "run_command" or normalize_tool_key(fg_type) == "run_command" or fg_log_uri:
                                stall_log_checks.append((sub_cid, sub_fg_idx, fg_log_uri, 30.0))
                raw_children.append(
                    (
                        sub_cid,
                        summary,
                        agent_kind,
                        s_status,
                        term_reason,
                        is_running,
                        loop_running,
                        is_abnormal,
                        False,
                        sub_fg,
                        sub_bg,
                        sub_is_waiting_approval,
                        sub_waiting_tool,
                        sub_waiting_started_at,
                    )
                )
                continue

            if stall_sec > 0 and not is_abnormal and is_running:
                if isinstance(sub_fg, dict):
                    fg_tool = str(sub_fg.get("toolName") or "").strip()
                    fg_type = str(sub_fg.get("type") or "")
                    if fg_tool and not sub_fg.get("isDaemon") and not is_intentional_wait_step(fg_tool, fg_type):
                        eff_st = float(sub_fg.get("startedAt") or sub_fg.get("createdAt") or 0.0)
                        run_s = float(sub_fg.get("runningSince") or 0.0)
                        fg_start = max(eff_st, run_s) if run_s > 0.0 else eff_st
                        if fg_start > 0.0 and (now_eval - fg_start) >= stall_sec:
                            fg_log_uri = str(sub_fg.get("logUri") or "").strip()
                            if normalize_tool_key(fg_tool) == "run_command" or normalize_tool_key(fg_type) == "run_command" or fg_log_uri:
                                stall_log_checks.append((sub_cid, sub_fg_idx, fg_log_uri, 30.0))
                elif (not loop_running) and isinstance(sub_bg, dict) and sub_bg.get("kind") == "command" and bg_stall_threshold > 0:
                    bg_start = float(sub_bg.get("startedAt") or 0.0)
                    if bg_start > 0.0 and (now_eval - bg_start) >= bg_stall_threshold:
                        stall_log_checks.append(
                            (sub_cid, int(sub_bg.get("stepIndex", -1)), str(sub_bg.get("logUri") or ""), float(bg_stall_threshold))
                        )

            in_roster = bool(isinstance(member_info, dict) and not member_info.get("killed", False))
            # NEVER overwrite actively RUNNING trajectory state using members.json phase/wake_mode
            is_waiting_worker = (
                not is_running
                and not is_abnormal
                and agent_kind == "swarm_worker"
                and engine._is_waiting_swarm_worker_locked(sub_rt, summary, term_reason, in_roster=in_roster)
            )
            if agent_kind == "swarm_worker" and (is_running or is_abnormal or is_waiting_worker):
                has_swarm_worker = True
            if is_running:
                running_children += 1
            elif is_abnormal:
                error_children += 1
            elif is_waiting_worker:
                waiting_workers += 1
            raw_children.append(
                (
                    sub_cid,
                    summary,
                    agent_kind,
                    s_status,
                    term_reason,
                    is_running,
                    loop_running,
                    is_abnormal,
                    is_waiting_worker,
                    sub_fg,
                    sub_bg,
                    sub_is_waiting_approval,
                    sub_waiting_tool,
                    sub_waiting_started_at,
                )
            )

    log_fresh_map: dict[tuple[str, int], bool] = {}
    for s_cid_c, s_idx_c, s_uri_c, fresh_w in stall_log_checks:
        if s_idx_c >= 0:
            log_fresh_map[(s_cid_c, s_idx_c)] = engine._is_step_log_recently_modified_cached(
                s_cid_c, s_idx_c, s_uri_c, now_eval, fresh_sec=fresh_w
            )

    include_waiting = bool(
        root_is_running or running_children > 0 or error_children > 0 or (root_last_mod > 0 and (now_eval - root_last_mod) < 3600.0)
    )
    if ensure_streams or running_children > 0:
        for sub_cid, _s, _ak, _st, _tr, is_running, _lr, _abn, _wait, _fg, _bg, _wa, _wt, _ws in raw_children:
            if is_running:
                engine._ensure_stream(sub_cid, wait_sec=0.06)

    active_list: list[dict[str, Any]] = []
    swarm_live_tps = 0.0
    any_waiting_ttft = False
    any_generating = False
    root_rt = engine._get_or_create_runtime(root_cid)

    with engine._lock:
        for (
            sub_cid,
            summary,
            agent_kind,
            s_status,
            term_reason,
            is_running,
            loop_running,
            is_abnormal,
            is_waiting,
            sub_fg,
            sub_bg,
            sub_is_waiting_approval,
            sub_waiting_tool,
            sub_waiting_started_at,
        ) in raw_children:
            if not is_running and not is_abnormal and not (include_waiting and is_waiting):
                continue

            meta = summary.get("trajectoryMetadata") if isinstance(summary.get("trajectoryMetadata"), dict) else {}
            spec = meta.get("subagentSpec") if isinstance(meta.get("subagentSpec"), dict) else {}
            script = meta.get("agentScript") if isinstance(meta.get("agentScript"), dict) else {}
            ann = summary.get("annotations") if isinstance(summary.get("annotations"), dict) else {}
            m_info = swarm_members.get(sub_cid)
            roster_name = str(m_info.get("name") or "") if isinstance(m_info, dict) else ""
            name = (
                roster_name
                if (roster_name and agent_kind in ("swarm_worker", "swarm_monitor"))
                else extract_subagent_name(
                    roster_name, script.get("name"), spec.get("role"), spec.get("name"), spec.get("typeName"), ann.get("title"), fallback_cid=sub_cid
                )
            )

            sub_rt = engine._get_or_create_runtime(sub_cid)
            roster_model = str(m_info.get("model") or "").strip() if isinstance(m_info, dict) else ""
            spec_model = str(spec.get("model") or meta.get("model") or roster_model or "").strip()
            if spec_model and not sub_rt.model_id:
                engine._set_runtime_model_id_locked(sub_rt, spec_model)
                sub_rt.model_label = engine._resolve_model_label(sub_rt.model_id, sub_rt.model_name, sub_rt.model_display_name)
                if not sub_rt.max_tokens_exact:
                    sub_rt.max_tokens = engine._resolve_model_max_tokens_locked(sub_rt.model_id, sub_rt.model_name, sub_rt.model_label)
            elif (not is_running) and roster_model:
                old_cal_key = engine._model_cal_keys_locked(sub_rt.model_id, sub_rt.model_name, sub_rt.model_display_name)[0]
                new_cal_key = engine._model_cal_keys_locked(roster_model, "", "")[0]
                if (new_cal_key and old_cal_key and new_cal_key != old_cal_key) or (
                    not old_cal_key and roster_model != sub_rt.model_id
                ):
                    engine._set_runtime_model_id_locked(sub_rt, roster_model)
                    sub_rt.model_label = engine._resolve_model_label(sub_rt.model_id, sub_rt.model_name, sub_rt.model_display_name)
                    if not sub_rt.max_tokens_exact:
                        sub_rt.max_tokens = engine._resolve_model_max_tokens_locked(
                            sub_rt.model_id, sub_rt.model_name, sub_rt.model_label
                        )
                elif needs_model_label_refresh(sub_rt.model_label):
                    sub_rt.model_label = engine._resolve_model_label(sub_rt.model_id or spec_model, sub_rt.model_name, sub_rt.model_display_name)
            elif needs_model_label_refresh(sub_rt.model_label):
                sub_rt.model_label = engine._resolve_model_label(sub_rt.model_id or spec_model, sub_rt.model_name, sub_rt.model_display_name)

            sub_is_stalled = False
            sub_bg_stalled = False
            stall_tool_label = ""
            stall_elapsed = 0.0
            if stall_sec > 0 and not is_abnormal and is_running:
                if isinstance(sub_fg, dict):
                    fg_tool = str(sub_fg.get("toolName") or "").strip()
                    fg_type = str(sub_fg.get("type") or "")
                    fg_idx = int(sub_fg.get("idx", -1))
                    if fg_tool and not sub_fg.get("isDaemon") and not is_intentional_wait_step(fg_tool, fg_type):
                        eff_st = float(sub_fg.get("startedAt") or sub_fg.get("createdAt") or 0.0)
                        run_s = float(sub_fg.get("runningSince") or 0.0)
                        fg_start = max(eff_st, run_s) if run_s > 0.0 else eff_st
                        if fg_start > 0.0 and (now_eval - fg_start) >= stall_sec:
                            if not log_fresh_map.get((sub_cid, fg_idx), False):
                                sub_is_stalled = True
                                stall_tool_label = fg_tool
                                stall_elapsed = max(0.0, round(now_eval - fg_start, 1))
                elif (not loop_running) and isinstance(sub_bg, dict) and sub_bg.get("kind") == "command" and bg_stall_threshold > 0:
                    bg_start = float(sub_bg.get("startedAt") or 0.0)
                    bg_idx = int(sub_bg.get("stepIndex", -1))
                    if bg_start > 0.0 and (now_eval - bg_start) >= bg_stall_threshold:
                        if not log_fresh_map.get((sub_cid, bg_idx), False):
                            sub_is_stalled = True
                            sub_bg_stalled = True
                            stall_tool_label = f"{sub_bg.get('toolName') or 'run_command'} (后台)"
                            stall_elapsed = max(0.0, round(now_eval - bg_start, 1))

            sub_is_quota = bool(
                is_quota_exhausted_text(term_reason)
                or (isinstance(sub_rt.native_retry, dict) and sub_rt.native_retry.get("isQuotaExhausted"))
            )
            eff_abnormal = bool(is_abnormal or sub_is_stalled)
            if sub_is_stalled:
                err_clean = f"{stall_tool_label} 超时挂起" if stall_tool_label else "执行超时挂起"
            elif is_abnormal and sub_is_quota:
                err_clean = "配额耗尽"
            elif is_abnormal:
                err_clean = term_reason.replace("EXECUTOR_TERMINATION_REASON_", "")
            else:
                err_clean = ""
            sub_ts = compute_token_speed_locked(sub_rt, now_eval)
            eff_waiting_approval = bool(sub_is_waiting_approval and not eff_abnormal)
            step_started_at = 0.0
            if eff_waiting_approval:
                current_tool = f"待审批: {sub_waiting_tool}" if sub_waiting_tool else "等待审批"
                step_started_at = sub_waiting_started_at
            elif is_running:
                if loop_running and sub_ts.get("active") and sub_ts.get("phase") == "waiting_ttft":
                    current_tool = str(sub_ts.get("phaseLabel") or "等待首字")
                    wait_el = float(sub_ts.get("elapsedGenSec") or 0.0)
                    step_started_at = max(0.0, now_eval - wait_el) if wait_el > 0.0 else now_eval
                else:
                    current_tool, step_started_at = engine._extract_subagent_activity_locked(
                        sub_rt, sub_bg=sub_bg, loop_running=loop_running
                    )
            elif is_abnormal:
                current_tool = err_clean or s_status or "异常"
            else:
                current_tool = ""

            created_ts = parse_iso_ts(str(summary.get("createdTime") or meta.get("createdAt") or ""))
            mod_ts = parse_iso_ts(str(summary.get("lastModifiedTime") or ""))
            if sub_is_stalled and stall_elapsed > 0.0:
                elapsed = stall_elapsed
            elif is_running and step_started_at > 0 and (now_eval - step_started_at) >= -1.0:
                elapsed = max(0.0, round(now_eval - step_started_at, 1))
            else:
                ref_ts = mod_ts or created_ts
                elapsed = max(0.0, round(now_eval - ref_ts, 1)) if ref_ts > 0 else 0.0

            sub_max = (
                sub_rt.max_tokens
                if (sub_rt.max_tokens_exact and sub_rt.max_tokens > 0)
                else engine._resolve_model_max_tokens_locked(sub_rt.model_id or spec_model, sub_rt.model_name, sub_rt.model_label)
            )
            sub_used = max(0, sub_rt.tokens_used)
            sub_pct = round((sub_used / sub_max) * 100.0, 1) if sub_max > 0 else 0.0
            if is_running and not eff_abnormal:
                sub_live = live_tps(sub_ts)
                swarm_live_tps += sub_live
                if sub_ts.get("active"):
                    if sub_ts.get("phase") == "waiting_ttft":
                        any_waiting_ttft = True
                    elif sub_live > 0.0:
                        any_generating = True

            if sub_rt.usage_by_gm:
                sub_in = sum(u[0] for u in sub_rt.usage_by_gm.values())
                sub_cache = sum(u[1] for u in sub_rt.usage_by_gm.values())
                sub_out = sum(u[2] for u in sub_rt.usage_by_gm.values())
                sub_think = sum(u[3] for u in sub_rt.usage_by_gm.values())
            elif (arch_u := root_rt.archived_children_usage.get(sub_cid)) is not None:
                sub_in, sub_cache, sub_out, sub_think = arch_u[0], arch_u[1], arch_u[2], arch_u[3]
            else:
                sub_in = sub_cache = sub_out = sub_think = 0
            sub_token_usage = build_subagent_token_usage(
                sub_in,
                sub_cache,
                sub_out,
                last_turn=sub_rt.last_turn_usage,
                cache_miss_streak=sub_rt.cache_miss_streak,
                last_turn_cache_exempt=sub_rt.last_turn_cache_exempt,
                thinking_tok=sub_think,
            )

            state_str = "error" if eff_abnormal else ("running" if is_running else "waiting")
            fg_stall_step_idx = (
                int(sub_fg["idx"]) if (sub_is_stalled and isinstance(sub_fg, dict) and sub_fg.get("idx") is not None) else -1
            )
            sub_item: dict[str, Any] = {
                "conversationId": sub_cid,
                "parentConversationId": str(meta.get("parentConversationId") or root_cid),
                "rootConversationId": root_cid,
                "nestingDepth": max(1, int(meta.get("nestingDepth") or 1)),
                "agentKind": agent_kind,
                "name": name,
                "modelLabel": sub_rt.model_label,
                "state": state_str,
                "running": bool(is_running and not eff_abnormal),
                "isWaitingApproval": eff_waiting_approval,
                "waitingApprovalTool": sub_waiting_tool if eff_waiting_approval else "",
                "hasError": eff_abnormal,
                "isQuotaExhausted": bool(sub_is_quota and eff_abnormal),
                "isStalled": sub_is_stalled,
                "runningStepIndex": fg_stall_step_idx,
                "currentTool": current_tool,
                "stepCount": max(int(summary.get("stepCount") or 0), sub_rt.total_steps),
                "elapsedSec": elapsed,
                "errorReason": err_clean,
                "context": {"used": sub_used, "max": sub_max, "percent": sub_pct, "hasData": bool(sub_used > 0)},
                "tokenSpeed": sub_ts,
                "tokenUsage": sub_token_usage,
            }
            if isinstance(sub_bg, dict):
                sub_bg_out = dict(sub_bg)
                sub_bg_out["isStalled"] = sub_bg_stalled
                sub_item["bgScript"] = sub_bg_out
            active_list.append(sub_item)

    def _sub_sort_key(item: dict[str, Any]) -> tuple[int, int, str]:
        if item["state"] == "error":
            rank = 0
        elif item.get("isWaitingApproval"):
            rank = 1
        elif item["state"] == "running":
            rank = 2
        else:
            rank = 3
        return (rank, -item["stepCount"], item["name"])

    active_list.sort(key=_sub_sort_key)
    is_swarm = bool(
        monitor_active
        or has_swarm_worker
        or any(item["agentKind"] in ("swarm_worker", "swarm_monitor") for item in active_list)
    )
    return active_list, {
        "isSwarm": is_swarm,
        "totalCount": len(active_list),
        "totalChildren": len(active_list),
        "runningCount": sum(1 for item in active_list if item["state"] == "running"),
        "waitingCount": sum(1 for item in active_list if item["state"] == "waiting"),
        "waitingApprovalCount": sum(1 for item in active_list if item.get("isWaitingApproval")),
        "errorCount": sum(1 for item in active_list if item["state"] == "error"),
        "monitorActive": monitor_active,
        "liveTokensPerSec": round(swarm_live_tps, 1),
        "anyWaitingTtft": any_waiting_ttft,
        "anyGenerating": bool(any_generating and swarm_live_tps > 0.0),
    }


def build_local_tasks_payload(
    engine: Any, hint_conversation_id: str = "", now_override: Optional[float] = None
) -> dict[str, Any]:
    """Assemble the complete multi-task telemetry snapshot for all Root Cascades on this Language Server."""
    engine._load_config_safe(force=False)
    engine._sync_models_if_needed()
    hint_cid = (hint_conversation_id or "").strip()
    fs_mutated, fs_sig_before = engine._consume_fs_mutation_signal()
    with engine._lock:
        hint_missing = bool(hint_cid and hint_cid not in engine._trajectories and hint_cid not in engine._checked_hints)
        need_inline_sync = (not engine._poller_started) or (engine._last_trajectories_sync_at <= 0.0) or hint_missing
    did_sync = False
    if need_inline_sync:
        sync_reason = "fs" if fs_mutated else ("hint" if hint_missing else "poll")
        did_sync = engine._sync_trajectories(force=False, reason=sync_reason)
    elif fs_mutated:
        engine._sync_wake_event.set()

    now = float(now_override) if now_override is not None else time.time()
    cfg_snap = engine.get_config_snapshot()
    stall_sec = int(cfg_snap.get("stallThresholdSec") or 90)
    pinned_set = set((cfg_snap.get("hud") or {}).get("pinnedIds") or [])
    hidden_set = set((cfg_snap.get("hud") or {}).get("hiddenIds") or []) - pinned_set
    clear_before = float((cfg_snap.get("hud") or {}).get("clearIdleBeforeTs") or 0.0)

    pre_build_fs_sig = engine._compute_fast_fs_sig() if did_sync else fs_sig_before
    pre_build_conv_entries = engine._compute_conv_entry_sig(conv_dir_ns=pre_build_fs_sig[0])

    with engine._lock:
        if hint_cid:
            if len(engine._checked_hints) > 128:
                engine._checked_hints.clear()
            engine._checked_hints.add(hint_cid)
        summaries = dict(engine._trajectories)

    children_by_root: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    root_entries: list[tuple[float, str, dict[str, Any]]] = []
    for cid, s in summaries.items():
        if not isinstance(s, dict) or is_offline_remote_cache_summary(s):
            continue
        if is_subagent_summary(cid, s):
            if (r_cid := resolve_root_cid(cid, summaries)) and r_cid in summaries:
                children_by_root.setdefault(r_cid, []).append((cid, s))
        elif not engine.is_cid_known_removed(cid):
            root_entries.append((summary_sort_ts(s), cid, s))
    root_entries.sort(key=lambda x: x[0], reverse=True)

    selected_roots: list[tuple[float, str, dict[str, Any]]] = []
    for idx_pos, (sort_ts, cid, s) in enumerate(root_entries):
        with engine._lock:
            rt_chk = engine._runtimes.get(cid)
            is_hot = bool(
                rt_chk
                and (
                    rt_chk.composite_running
                    or (rt_chk.just_finished_at > 0 and (now - rt_chk.just_finished_at) <= engine.RECENT_HOLD_SEC)
                )
            )
        if idx_pos < 64 or is_hot or cid in pinned_set or cid == hint_cid or cid == engine.default_env_cid:
            selected_roots.append((sort_ts, cid, s))

    tasks_out: list[dict[str, Any]] = []
    auto_unhidden_cids: set[str] = set()
    hidden_active_count = 0
    for sort_ts, cid, s in selected_roots:
        engine._diagnose_sqlite_if_needed(cid, now, stall_sec)
        root_raw_stat = str(s.get("status") or "CASCADE_RUN_STATUS_IDLE")
        root_short_stat = short_run_status(root_raw_stat)
        root_mod = parse_iso_ts(str(s.get("lastModifiedTime") or ""))
        root_user_input_ts = parse_iso_ts(str(s.get("lastUserInputTime") or ""))
        with engine._lock:
            rt_pre = engine._runtimes.get(cid)
            comp_run = bool(rt_pre and rt_pre.composite_running)
            root_live_active = engine._is_root_live_active_locked(rt_pre, s, root_short_stat)

        subs, swarm_sum = build_task_subagents_and_swarm(
            engine=engine,
            root_cid=cid,
            child_entries=children_by_root.get(cid, []),
            root_is_running=root_live_active,
            root_last_mod=root_mod,
            now_eval=now,
            ensure_streams=(root_live_active or comp_run or cid in pinned_set),
            stall_sec=stall_sec,
            root_status=root_short_stat,
            root_last_user_input=root_user_input_ts,
        )

        rt = engine._get_or_create_runtime(cid)
        with engine._lock:
            hb_checks = collect_hb_log_checks_locked(rt, now, stall_sec)
        hb_log_fresh = engine._resolve_hb_log_fresh_map(cid, hb_checks, now) if hb_checks else {}

        with engine._lock:
            synced_lbl = (
                (engine._model_labels.get(rt.model_id) or engine._model_labels.get(rt.model_id.upper()) or "")
                if rt.model_id
                else ""
            )
            if needs_model_label_refresh(rt.model_label) or (synced_lbl and synced_lbl != rt.model_label):
                rt.model_label = engine._resolve_model_label(rt.model_id, rt.model_name, rt.model_display_name)
                if rt.model_name or rt.model_display_name:
                    rt.routed_model_label = engine._resolve_routed_model_label_locked(
                        rt.model_name, rt.model_label, rt.model_display_name
                    )

            max_tok = (
                rt.max_tokens
                if (rt.max_tokens_exact and rt.max_tokens > 0)
                else engine._resolve_model_max_tokens_locked(rt.model_id, rt.model_name, rt.model_label)
            )
            used_tok = max(0, rt.tokens_used)
            pct = round((used_tok / max_tok) * 100.0, 1) if max_tok > 0 else 0.0
            grp = rt.groups if isinstance(rt.groups, dict) else {}
            groups_copy = {
                "systemPrompt": max(0, int(grp.get("systemPrompt") or 0)),
                "extensions": max(0, int(grp.get("extensions") or 0)),
                "tools": max(0, int(grp.get("tools") or 0)),
                "chatMessages": max(0, int(grp.get("chatMessages") or 0)),
            }
            compaction_cnt = max(0, int(rt.compaction_count))
            token_speed = compute_token_speed_locked(rt, now)
            merged_children = dict(rt.archived_children_usage)
            for sub_cid, _ in children_by_root.get(cid, []):
                if (sub_rt := engine._runtimes.get(sub_cid)) is not None and sub_rt.usage_by_gm:
                    merged_children[sub_cid] = sum_usage_by_gm(
                        sub_rt.usage_by_gm, folded_turn_count=sub_rt.folded_turn_count
                    )
            token_usage = build_root_token_usage(
                rt.usage_by_gm,
                rt.last_turn_usage,
                merged_children,
                cache_miss_streak=rt.cache_miss_streak,
                folded_turn_count=rt.folded_turn_count,
                last_turn_cache_exempt=rt.last_turn_cache_exempt,
            )
            hb = engine._compute_heartbeat_locked(rt, now, stall_sec, log_fresh_map=hb_log_fresh)
            if (
                not hb.get("isWaitingApproval")
                and not hb.get("retryAlert")
                and not hb.get("nativeRetry")
                and not hb.get("isStalled")
            ):
                root_sum_wait = extract_waiting_step_from_summary(s)
                if root_sum_wait is not None and (
                    not (rt.stream_connected and rt.stream_initial_seen) or root_mod > (rt.last_stream_frame_at + 0.5)
                ):
                    w_tool = str(root_sum_wait.get("toolName") or "").strip()
                    hb["isWaitingApproval"] = True
                    hb["state"] = "waiting_approval"
                    hb["stateLabel"] = f"待审批: {w_tool}" if w_tool else "等待审批"
                    if w_tool:
                        hb["toolName"] = w_tool
                    hb["isRunning"] = True

            waiting_sub_approvals = [sub_i for sub_i in subs if sub_i.get("isWaitingApproval")]
            waiting_sub_cnt = len(waiting_sub_approvals)
            if waiting_sub_cnt > 0:
                hb["subagentWaitingApprovalCount"] = waiting_sub_cnt
                was_root_waiting = bool(hb.get("isWaitingApproval"))
                hb["isWaitingApproval"] = True
                if (
                    not was_root_waiting
                    and not hb.get("retryAlert")
                    and not hb.get("nativeRetry")
                    and not hb.get("isStalled")
                    and hb.get("state") != "quota_exhausted"
                ):
                    first_w = waiting_sub_approvals[0]
                    w_name = str(first_w.get("name") or "子代理").strip()
                    w_tool = str(first_w.get("waitingApprovalTool") or "").strip()
                    hb["state"] = "waiting_approval"
                    if waiting_sub_cnt == 1:
                        hb["stateLabel"] = (
                            f"子代理待审批: {w_name} ({w_tool})" if w_tool else f"子代理待审批: {w_name}"
                        )
                    else:
                        hb["stateLabel"] = f"{waiting_sub_cnt} 个子代理待审批 ({w_name} 等)"
                    if w_tool and not hb.get("toolName"):
                        hb["toolName"] = w_tool
                    hb["waitingApprovalSubagent"] = w_name

            running_sub_cnt = int(swarm_sum.get("runningCount") or 0)
            error_sub_cnt = int(swarm_sum.get("errorCount") or 0)
            bg_script = hb.get("bgScript") if isinstance(hb.get("bgScript"), dict) else None
            if (
                not hb["isRunning"]
                and not hb.get("isWaitingApproval")
                and running_sub_cnt > 0
                and not hb.get("retryAlert")
                and not hb.get("nativeRetry")
                and not hb.get("isStalled")
            ):
                hb["state"] = "waiting_subagents"
                hb["stateLabel"] = (
                    f"蜂群协作中 ({running_sub_cnt} 运行)"
                    if swarm_sum.get("isSwarm")
                    else f"等待子代理 ({running_sub_cnt} 运行)"
                )
            elif (
                not hb["isRunning"]
                and not hb.get("isWaitingApproval")
                and bg_script is not None
                and not hb.get("retryAlert")
                and not hb.get("nativeRetry")
                and not hb.get("isStalled")
            ):
                hb["state"] = "running_bg_script"
                hb["stateLabel"] = (
                    "工作流运行中"
                    if bg_script["kind"] == "workflow"
                    else ("定时等待中" if bg_script["kind"] == "schedule" else "后台脚本运行中")
                )

            root_live_now = engine._is_root_live_active_locked(rt, s, root_short_stat)
            effective_status = (
                "RUNNING"
                if (
                    hb["isRunning"]
                    or bool(hb.get("isWaitingApproval"))
                    or running_sub_cnt > 0
                    or waiting_sub_cnt > 0
                    or bg_script is not None
                    or root_live_now
                )
                else (
                    "IDLE"
                    if (rt.stream_connected and rt.stream_initial_seen and root_short_stat in ACTIVE_ROOT_STATUSES)
                    else root_short_stat
                )
            )
            self_live_tps = live_tps(token_speed)
            effective_live_tps = round(self_live_tps + float(swarm_sum.get("liveTokensPerSec") or 0.0), 1)
            ra_obj = hb.get("retryAlert")
            has_hb_alert = (
                bool(isinstance(ra_obj, dict) and not ra_obj.get("isServerRestart"))
                or hb.get("state") in ("interrupted", "retrying", "error", "quota_exhausted")
                or bool(hb.get("isStalled"))
            )
            is_recent = (
                rt.just_finished_at > 0.0
                and rt.just_finished_at > rt.dismissed_recent_at
                and (now - rt.just_finished_at) <= engine.RECENT_HOLD_SEC
            )

            if has_hb_alert or error_sub_cnt > 0:
                bucket = "ALERT"
            elif effective_status == "RUNNING" or bool(token_speed.get("active")):
                bucket = "RUNNING"
            elif is_recent:
                bucket = "RECENT"
            else:
                bucket = "IDLE"

            if bucket == "RUNNING" and rt.run_batch_started_at <= 0.0:
                rt.run_batch_started_at = (
                    (bg_script["startedAt"] if bg_script and bg_script.get("startedAt") else 0.0)
                    or rt.last_modified_at
                    or sort_ts
                    or now
                )

            eff_mod_ts = max(rt.last_modified_at, sort_ts)
            is_pinned_now = cid in pinned_set
            if bucket in ("RUNNING", "ALERT") or is_pinned_now:
                if cid in hidden_set:
                    auto_unhidden_cids.add(cid)
            elif bucket == "IDLE":
                if eff_mod_ts > 0.0 and (now - eff_mod_ts) > engine.IDLE_RECENT_WINDOW_SEC:
                    continue
                if cid in hidden_set or (clear_before > 0.0 and (eff_mod_ts <= 0.0 or eff_mod_ts <= clear_before)):
                    hidden_active_count += 1
                    continue
            elif cid in hidden_set:
                hidden_active_count += 1
                continue

            top_children_out = [
                {
                    "group": str(c.get("group") or ""),
                    "name": str(c.get("name") or ""),
                    "displayName": str(
                        c.get("displayName") or humanize_context_driver(str(c.get("group") or ""), str(c.get("name") or ""))
                    ),
                    "tokens": max(0, to_int_safe(c.get("tokens"))),
                }
                for c in rt.context_top_children
                if isinstance(c, dict)
            ]

            model_quota = engine._resolve_model_quota_locked(
                rt.model_id, rt.model_name, rt.model_label, rt.routed_model_label
            )
            tier_alias = engine._resolve_model_tier_alias_locked(rt.model_id, rt.model_name)
            thinking_level = engine._resolve_model_thinking_level_locked(rt.model_id, rt.model_name)
            serial_tool_exec = bool(rt.last_tool_batch_serial is True)

            tasks_out.append(
                {
                    "taskKey": f"{engine.ls_instance_id}:{cid}",
                    "lsInstanceId": engine.ls_instance_id,
                    "conversationId": cid,
                    "title": rt.title or extract_title(cid, s),
                    "workspaceName": rt.workspace_name,
                    "workspacePath": rt.workspace_path,
                    "branchName": rt.branch_name,
                    "isPinned": cid in pinned_set,
                    "bucket": bucket,
                    "runBatchStartedAt": round(rt.run_batch_started_at, 3) if rt.run_batch_started_at > 0 else 0.0,
                    "justFinishedAt": round(rt.just_finished_at, 3) if rt.just_finished_at > 0 else 0.0,
                    "finishedAgoSec": round(max(0.0, now - rt.just_finished_at), 1) if rt.just_finished_at > 0 else 0.0,
                    "lastModifiedAt": round(rt.last_modified_at or sort_ts, 3),
                    "modelLabel": rt.model_label,
                    "routedModelLabel": rt.routed_model_label,
                    "tierAlias": tier_alias,
                    "thinkingLevel": thinking_level,
                    "serialToolExec": serial_tool_exec,
                    "modelQuota": model_quota,
                    "status": effective_status,
                    "rootStatus": root_short_stat,
                    "streamConnected": rt.stream_connected,
                    "effectiveLiveTps": effective_live_tps,
                    "anyWaitingTtft": bool(
                        (token_speed.get("active") and token_speed.get("phase") == "waiting_ttft")
                        or swarm_sum.get("anyWaitingTtft")
                    ),
                    "anyGenerating": bool(
                        (token_speed.get("active") and token_speed.get("phase") != "waiting_ttft" and self_live_tps > 0.0)
                        or swarm_sum.get("anyGenerating")
                    ),
                    "context": {
                        "used": used_tok,
                        "max": max_tok,
                        "percent": pct,
                        "hasData": bool(used_tok > 0 or sum(groups_copy.values()) > 0),
                        "groups": groups_copy,
                        "rawGroups": [dict(g) for g in rt.raw_groups[:16]],
                        "compactionCount": compaction_cnt,
                        "estimatedAfterCompaction": bool(rt.estimated_after_compaction),
                        "topChildren": top_children_out,
                    },
                    "tokenSpeed": token_speed,
                    "tokenUsage": token_usage,
                    "heartbeat": hb,
                    "swarmSummary": swarm_sum,
                    "activeSubagents": subs,
                }
            )

    if auto_unhidden_cids:
        unhidden_snap: Optional[dict[str, Any]] = None
        with engine._lock:
            cur_hud = engine.config.get("hud")
            if isinstance(cur_hud, dict):
                old_h = list(cur_hud.get("hiddenIds") or [])
                new_h = [x for x in old_h if x not in auto_unhidden_cids]
                if new_h != old_h:
                    cur_hud["hiddenIds"] = new_h
                    engine._bump_rev_locked()
                    unhidden_snap = {
                        "stallThresholdSec": int(engine.config.get("stallThresholdSec", 90)),
                        "hud": {
                            **cur_hud,
                            "pinnedIds": list(cur_hud.get("pinnedIds") or []),
                            "hiddenIds": list(new_h),
                            "positionsByTopology": {
                                str(k): dict(v)
                                for k, v in (cur_hud.get("positionsByTopology") or {}).items()
                                if isinstance(v, dict)
                            },
                        },
                    }
                    cfg_snap = unhidden_snap
        if unhidden_snap is not None:
            write_json_atomic(engine.config_path, unhidden_snap)
            with engine._lock:
                engine._config_mtime_ns = stat_mtime_ns(str(engine.config_path))

    summary_block = finalize_tasks_and_summary(tasks_out)
    summary_block["hiddenCount"] = hidden_active_count
    fast_io_stats = engine.get_fast_io_stats()
    schema_health = engine._schema_canary.snapshot(jetbox_active=engine._jetbox_connected)
    recent_expiries = [
        float(t["justFinishedAt"]) + engine.RECENT_HOLD_SEC
        for t in tasks_out
        if t.get("bucket") == "RECENT" and float(t.get("justFinishedAt") or 0.0) > 0.0
    ]

    state_fp = (
        summary_block["runningCount"],
        summary_block["alertCount"],
        summary_block["waitingApprovalCount"],
        summary_block["recentCount"],
        summary_block["idleCount"],
        int(summary_block.get("hiddenCount") or 0),
        bool(summary_block["anyWaitingTtft"]),
        bool(summary_block["anyGenerating"]),
        bool(schema_health["degraded"]),
        bool(schema_health["jetboxActive"]),
        len(schema_health["warnings"]),
        tuple(
            (
                t["taskKey"],
                t["bucket"],
                t["status"],
                t["title"],
                t["workspaceName"],
                t["branchName"],
                t["modelLabel"],
                t["routedModelLabel"],
                t["tierAlias"],
                int(t.get("thinkingLevel") or 0),
                bool(t.get("serialToolExec")),
                (
                    (bool(t["modelQuota"].get("isLow")), int(t["modelQuota"].get("remainingPct") or 0))
                    if isinstance(t.get("modelQuota"), dict)
                    else None
                ),
                t["isPinned"],
                t["context"]["used"],
                t["context"]["max"],
                bool(t["context"]["hasData"]),
                t["context"]["compactionCount"],
                t["context"]["estimatedAfterCompaction"],
                tuple((g["name"], g["tokens"]) for g in t["context"]["rawGroups"]),
                tuple((c["group"], c["name"], c["tokens"]) for c in t["context"]["topChildren"]),
                bool(t["tokenSpeed"]["active"]),
                t["tokenSpeed"]["phase"],
                bool(t["tokenSpeed"].get("isSilentThinking")),
                t["tokenSpeed"]["outputTokens"],
                t["tokenSpeed"]["isExact"],
                t["tokenSpeed"]["ttftMs"],
                t["tokenUsage"]["netTokens"],
                t["tokenUsage"]["cacheReadTokens"],
                t["tokenUsage"]["lastTurnCacheHitPct"],
                t["tokenUsage"]["cacheMissStreak"],
                bool(t["tokenUsage"].get("isOverthinking")),
                t["heartbeat"]["state"],
                t["heartbeat"]["toolName"],
                t["heartbeat"]["stepIndex"],
                t["heartbeat"].get("runningStepIndex", -1),
                bool(t["heartbeat"].get("isWaitingApproval")),
                bool(t["heartbeat"]["retryAlert"]),
                bool(t["heartbeat"].get("nativeRetry")),
                bool(t["heartbeat"].get("isStalled")),
                bool((t["heartbeat"].get("bgScript") or {}).get("isStalled")),
                t["swarmSummary"]["totalCount"],
                t["swarmSummary"]["runningCount"],
                t["swarmSummary"]["waitingCount"],
                int(t["swarmSummary"].get("waitingApprovalCount") or 0),
                t["swarmSummary"]["errorCount"],
                tuple(
                    (
                        sub_i.get("conversationId"),
                        sub_i.get("state"),
                        bool(sub_i.get("isWaitingApproval")),
                        bool(sub_i.get("isStalled")),
                        sub_i.get("currentTool"),
                        bool((sub_i.get("tokenSpeed") or {}).get("active")),
                    )
                    for sub_i in (t.get("activeSubagents") or [])
                ),
            )
            for t in tasks_out
        ),
        cfg_snap,
        fast_io_stats,
    )
    stalled_cnt = sum(
        1
        for t in tasks_out
        if bool((t.get("heartbeat") or {}).get("isStalled"))
        or any(bool(sub_i.get("isStalled")) for sub_i in (t.get("activeSubagents") or []))
    )

    with engine._lock:
        engine._watched_fs_sig = pre_build_fs_sig
        engine._watched_conv_entry_sig = pre_build_conv_entries
        engine._last_running_count = int(summary_block["runningCount"])
        engine._last_stalled_count = stalled_cnt
        engine._last_total_live_tps = float(summary_block["totalLiveTps"])
        engine._next_recent_expiry_at = min(recent_expiries) if recent_expiries else 0.0
        engine._last_built_at = time.time()
        engine._has_built_once = True

        if engine._state_rev <= 0:
            engine._last_calm_fp = state_fp
            engine._bump_rev_locked()
        elif engine._state_rev != engine._last_built_rev:
            engine._last_calm_fp = state_fp
        elif state_fp != engine._last_calm_fp:
            engine._last_calm_fp = state_fp
            engine._bump_rev_locked()
        engine._last_built_rev = engine._state_rev
        rev = engine._state_rev

    return {
        "ok": True,
        "rev": rev,
        "timestamp": now,
        "lsInstanceId": engine.ls_instance_id,
        "schemaHealth": schema_health,
        "summary": summary_block,
        "config": cfg_snap,
        "fastIoStats": fast_io_stats,
        "tasks": tasks_out,
    }
