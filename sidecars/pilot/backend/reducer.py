#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Telemetry state container, frame distillation, cache-cliff reconstruction, token speed & heartbeat reducer."""

from __future__ import annotations

import json
import math
import re
import time
from typing import Any, Callable, Optional

from .proto_utils import (
    empty_token_speed,
    estimate_raw_text_tokens,
    extract_bg_task_step_indices,
    extract_full_usage,
    extract_schedule_duration_sec,
    extract_tool_calls_text,
    extract_usage_tokens,
    finite_float,
    humanize_context_driver,
    is_daemon_step_dict,
    is_intentional_wait_step,
    is_quota_exhausted_text,
    needs_model_label_refresh,
    normalize_tool_key,
    parse_iso_ts,
    parse_proto_duration_sec,
    short_run_status,
    strip_token_type_prefix,
    sum_usage_by_gm,
    to_int_safe,
)
from .tunables import (
    ACTIVE_PLANNER_STEP_STATUSES,
    ACTIVE_ROOT_STATUSES,
    NORMAL_TERM_KEYWORDS,
    SPEED_PHASE_LABELS,
    TUNABLES,
)


class ConversationRuntime:
    """Slotted in-memory telemetry state for a single conversation."""

    __slots__ = (
        "cid", "title", "workspace_name", "workspace_path", "branch_name",
        "last_modified_at", "sort_ts", "latest_termination_reason", "composite_running",
        "run_batch_started_at", "just_finished_at", "dismissed_recent_at",
        "snapshot_probed_steps", "raw_status", "raw_executor_loop_status",
        "native_retry", "compacted_step_indices",
        "stream_connected", "last_stream_frame_at", "model_id", "model_name", "model_display_name", "model_label", "routed_model_label",
        "tokens_used", "max_tokens", "max_tokens_exact", "last_step_index", "total_steps", "groups", "raw_groups", "compaction_count",
        "estimated_after_compaction", "context_top_children", "context_top_children_from_breakdown",
        "bg_tasks_by_idx", "steps_by_idx", "had_db_on_disk", "has_error_step_hint", "last_error_step_idx",
        "db_sig", "db_latest_error", "db_recent_steps", "db_bg_sig", "db_bg_script", "last_user_input_idx",
        "disk_hydrated", "dirty_state", "last_state_persist_at", "last_requested_at",
        "stream_initial_seen", "tok_calibration", "tok_cal_think", "tok_cal_resp",
        "ts_calibrated_once", "ts_cal_think_once", "ts_cal_resp_once", "ts_seen_step_indices",
        "ts_calibrated_step_indices",
        "ts_waiting_turn_since", "ts_active_step_idx", "ts_step_created_at", "ts_first_token_at",
        "ts_first_chunk_tokens", "ts_last_growth_at", "ts_baseline_at", "ts_baseline_tokens", "ts_baseline_raw", "ts_thinking_ended_at",
        "ts_joined_midstream", "ts_phase", "ts_raw_think_chars", "ts_raw_resp_chars", "ts_raw_tc_chars",
        "ts_est_think_tokens", "ts_est_resp_tokens", "ts_est_output_tokens", "ts_cum_points",
        "ts_window_ready", "ts_live_tps", "ts_peak_tps", "ts_ttft_ms",
        "ts_step_raw_chars_by_idx", "ts_step_peak_by_idx", "ts_last_completed",
        "usage_by_gm", "folded_turn_count", "usage_step_to_idx", "last_turn_usage",
        "archived_children_usage", "usage_hydrated",
        "cache_miss_streak", "last_cache_gm_key", "gm_exempt_cache_keys", "cache_exempt_next_turn",
        "last_turn_at", "last_turn_cache_exempt", "fork_parent_cid", "fork_exempt_applied",
        "evaluated_tool_batch_pidxs", "serial_tool_batches", "parallel_tool_batches", "last_tool_batch_serial",
        "probe_fail_count", "probe_retry_after",
    )

    def __init__(self, cid: str) -> None:
        self.cid = cid
        self.title = self.workspace_name = self.workspace_path = self.branch_name = ""
        self.last_modified_at = self.sort_ts = 0.0
        self.latest_termination_reason = ""
        self.composite_running = False
        self.run_batch_started_at = self.just_finished_at = self.dismissed_recent_at = 0.0
        self.snapshot_probed_steps = -1
        self.raw_status = self.raw_executor_loop_status = "CASCADE_RUN_STATUS_IDLE"
        self.native_retry: Optional[dict[str, Any]] = None
        self.compacted_step_indices: list[int] = []
        self.stream_connected = False
        self.last_stream_frame_at = 0.0
        self.model_id = self.model_name = self.model_display_name = self.model_label = self.routed_model_label = ""
        self.tokens_used, self.max_tokens = 0, 0
        self.max_tokens_exact = False
        self.last_step_index, self.total_steps = -1, 0
        self.groups = {"systemPrompt": 0, "extensions": 0, "tools": 0, "chatMessages": 0}
        self.raw_groups: list[dict[str, Any]] = []
        self.compaction_count: int = 0
        self.estimated_after_compaction: bool = False
        self.context_top_children: list[dict[str, Any]] = []
        self.context_top_children_from_breakdown: bool = False
        self.bg_tasks_by_idx: dict[int, tuple[int, ...]] = {}
        self.steps_by_idx: dict[int, dict[str, Any]] = {}
        self.had_db_on_disk = self.has_error_step_hint = False
        self.last_error_step_idx = -1
        self.db_sig: tuple[int, int, int] = (-1, -1, -1)
        self.db_latest_error: Optional[dict[str, Any]] = None
        self.db_recent_steps: list[dict[str, Any]] = []
        self.db_bg_sig: tuple[int, int, int] = (-1, -1, -1)
        self.db_bg_script: Optional[dict[str, Any]] = None
        self.last_user_input_idx = -1
        self.disk_hydrated = self.dirty_state = False
        self.last_state_persist_at = 0.0
        self.last_requested_at = time.time()
        self.stream_initial_seen = self.ts_calibrated_once = False
        self.ts_cal_think_once = self.ts_cal_resp_once = False
        self.tok_calibration = self.tok_cal_think = self.tok_cal_resp = 1.0
        self.ts_seen_step_indices: set[int] = set()
        self.ts_calibrated_step_indices: set[int] = set()
        self.ts_waiting_turn_since = 0.0
        self.ts_active_step_idx = -1
        self.ts_step_created_at = self.ts_first_token_at = self.ts_first_chunk_tokens = 0.0
        self.ts_last_growth_at = self.ts_baseline_at = self.ts_baseline_tokens = self.ts_thinking_ended_at = 0.0
        self.ts_baseline_raw: tuple[float, float] = (0.0, 0.0)
        self.ts_joined_midstream = self.ts_window_ready = False
        self.ts_phase = "idle"
        self.ts_raw_think_chars = self.ts_raw_resp_chars = self.ts_raw_tc_chars = 0
        self.ts_est_think_tokens = self.ts_est_resp_tokens = self.ts_est_output_tokens = 0
        self.ts_cum_points: list[tuple[float, float, float]] = []
        self.ts_live_tps = self.ts_peak_tps = 0.0
        self.ts_ttft_ms = 0
        self.ts_step_raw_chars_by_idx: dict[int, tuple[float, float]] = {}
        self.ts_step_peak_by_idx: dict[int, float] = {}
        self.ts_last_completed: Optional[dict[str, Any]] = None
        self.usage_by_gm: dict[str, tuple[int, int, int, int, int]] = {}
        self.folded_turn_count: int = 0
        self.usage_step_to_idx: dict[int, str] = {}
        self.last_turn_usage: Optional[tuple[int, int, int, int, int]] = None
        self.archived_children_usage: dict[str, tuple[int, int, int, int, int, int]] = {}
        self.usage_hydrated: bool = False
        self.cache_miss_streak: int = 0
        self.last_cache_gm_key: str = ""
        self.gm_exempt_cache_keys: set[str] = set()
        self.cache_exempt_next_turn: bool = False
        self.last_turn_at: float = 0.0
        self.last_turn_cache_exempt: bool = False
        self.fork_parent_cid: str = ""
        self.fork_exempt_applied: bool = False
        self.evaluated_tool_batch_pidxs: set[int] = set()
        self.serial_tool_batches: int = 0
        self.parallel_tool_batches: int = 0
        self.last_tool_batch_serial: Optional[bool] = None
        self.probe_fail_count: int = 0
        self.probe_retry_after: float = 0.0


# ------------------------------------------------------------------
# Frame Distillation & Native ExecutionStatus Extraction
# ------------------------------------------------------------------


def extract_top_children_from_groups(
    raw_groups: Any, limit: int = 6, fallback_non_chat_groups: bool = False
) -> list[dict[str, Any]]:
    if not isinstance(raw_groups, list):
        return []
    child_items: list[tuple[int, str, str]] = []
    fallback_items: list[tuple[int, str, str]] = []
    for g in raw_groups:
        if not isinstance(g, dict):
            continue
        g_name = str(g.get("name") or "").strip()
        g_type = str(g.get("type") or "").upper()
        g_label = g_name or strip_token_type_prefix(g_type).replace("_", " ").strip().title() or "Other"
        if isinstance(raw_children := g.get("children"), list):
            for ch in raw_children:
                if not isinstance(ch, dict):
                    continue
                ch_name = str(ch.get("name") or "").strip()
                ch_num = max(0, to_int_safe(ch.get("numTokens")))
                if ch_name and ch_num > 0:
                    child_items.append((ch_num, g_label[:32], ch_name[:64]))
        if fallback_non_chat_groups:
            g_num = max(0, to_int_safe(g.get("numTokens")))
            if g_num > 0 and "CHAT" not in g_type and g_name.lower() != "chat messages":
                fallback_items.append((g_num, g_label[:32], g_label[:64]))
    if child_items:
        child_items.sort(key=lambda x: (-x[0], x[2], x[1]))
        return [
            {
                "group": g_lbl,
                "name": c_name,
                "displayName": humanize_context_driver(g_lbl, c_name),
                "tokens": c_num,
            }
            for c_num, g_lbl, c_name in child_items[:limit]
        ]
    if fallback_non_chat_groups and fallback_items:
        fallback_items.sort(key=lambda x: (-x[0], x[2], x[1]))
        return [
            {
                "group": g_lbl,
                "name": c_name,
                "displayName": humanize_context_driver(g_lbl, c_name),
                "tokens": c_num,
            }
            for c_num, g_lbl, c_name in fallback_items[:limit]
        ]
    return []


def get_gm_token_breakdown_groups(gm_obj: dict[str, Any]) -> Optional[list[Any]]:
    cm = gm_obj.get("chatModel") if isinstance(gm_obj.get("chatModel"), dict) else gm_obj
    for holder in (cm, gm_obj):
        if not isinstance(holder, dict):
            continue
        csm = holder.get("chatStartMetadata")
        if not isinstance(csm, dict):
            continue
        cwm = csm.get("contextWindowMetadata")
        if not isinstance(cwm, dict):
            continue
        tb = cwm.get("tokenBreakdown")
        if isinstance(tb, dict) and isinstance(grps := tb.get("groups"), list) and grps:
            return grps
    return None


def slim_gm_item(g: dict[str, Any], keep_token_breakdown: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for gk in ("stepIndex", "stepIndices", "executionId", "messageId", "responseId", "timeToFirstToken", "streamingDuration", "usage"):
        if gk in g:
            out[gk] = g[gk]
    if isinstance(g_ris := g.get("retryInfos"), list):
        slim_g_ris: list[dict[str, Any]] = []
        for r in g_ris:
            if not isinstance(r, dict):
                continue
            sr = {rk: r[rk] for rk in ("responseId", "messageId", "usage", "error", "errorMessage", "statusCode", "status", "retryDelay", "duration") if rk in r}
            if isinstance(r_cm := r.get("chatModel"), dict) and isinstance(r_cm.get("usage"), dict):
                sr["chatModel"] = {"usage": r_cm["usage"]}
            slim_g_ris.append(sr)
        out["retryInfos"] = slim_g_ris
        out["retryCount"] = len(g_ris)
    if isinstance(cm := g.get("chatModel"), dict):
        cm_slim: dict[str, Any] = {}
        for ck in ("model", "responseModel", "modelDisplayName", "timeToFirstToken", "streamingDuration", "usage", "messageId", "responseId"):
            if ck in cm:
                cm_slim[ck] = cm[ck]
        if isinstance(ris := cm.get("retryInfos"), list):
            slim_cm_ris: list[dict[str, Any]] = []
            for r in ris:
                if not isinstance(r, dict):
                    continue
                sr = {rk: r[rk] for rk in ("responseId", "messageId", "usage", "error", "errorMessage", "statusCode", "status", "retryDelay", "duration") if rk in r}
                if isinstance(r_cm := r.get("chatModel"), dict) and isinstance(r_cm.get("usage"), dict):
                    sr["chatModel"] = {"usage": r_cm["usage"]}
                slim_cm_ris.append(sr)
            cm_slim["retryInfos"] = slim_cm_ris
            cm_slim["retryCount"] = len(ris)
        if keep_token_breakdown and (tb_groups := get_gm_token_breakdown_groups(g)):
            slim_groups: list[dict[str, Any]] = []
            for grp in tb_groups:
                if not isinstance(grp, dict):
                    continue
                sg: dict[str, Any] = {}
                for gk2 in ("name", "type", "numTokens"):
                    if gk2 in grp:
                        sg[gk2] = grp[gk2]
                if isinstance(grp_ch := grp.get("children"), list) and grp_ch:
                    sg["children"] = [
                        {ck2: ch[ck2] for ck2 in ("name", "numTokens") if ck2 in ch}
                        for ch in grp_ch
                        if isinstance(ch, dict)
                    ]
                if sg:
                    slim_groups.append(sg)
            if slim_groups:
                cm_slim["chatStartMetadata"] = {"contextWindowMetadata": {"tokenBreakdown": {"groups": slim_groups}}}
        out["chatModel"] = cm_slim
    return out


def slim_executor_metadata(exec_meta: dict[str, Any]) -> dict[str, Any]:
    """Keep plannerConfig model fields and terminationReason read by _apply_agent_state_update."""
    out: dict[str, Any] = {}
    if exec_meta.get("terminationReason"):
        out["terminationReason"] = exec_meta["terminationReason"]
    for cfg_key, keep_model_name in (("requestOverrideConfig", False), ("cascadeConfig", True)):
        cfg = exec_meta.get(cfg_key)
        if not isinstance(cfg, dict):
            continue
        pc = cfg.get("plannerConfig")
        if not isinstance(pc, dict):
            continue
        slim_pc: dict[str, Any] = {}
        if pc.get("planModel"):
            slim_pc["planModel"] = pc["planModel"]
        if isinstance(rm := pc.get("requestedModel"), dict) and rm.get("model"):
            slim_pc["requestedModel"] = {"model": rm["model"]}
        if keep_model_name and pc.get("modelName"):
            slim_pc["modelName"] = pc["modelName"]
        if slim_pc:
            out[cfg_key] = {"plannerConfig": slim_pc}
    return out


def extract_latest_executor_metadata(upd: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Return top-level executorMetadata if non-empty, else fallback to latest mtu.executorMetadatasUpdate entry."""
    em = upd.get("executorMetadata")
    if isinstance(em, dict) and em:
        return em
    mtu = upd.get("mainTrajectoryUpdate")
    if not isinstance(mtu, dict):
        return None
    emu = mtu.get("executorMetadatasUpdate")
    if not isinstance(emu, dict):
        return None
    items = emu.get("executorMetadatas")
    if not isinstance(items, list) or not items:
        return None
    idxs = emu.get("indices")
    if isinstance(idxs, list) and len(idxs) == len(items):
        best_idx = -1
        best_item: Optional[dict[str, Any]] = None
        for raw_i, item in zip(idxs, items):
            if not isinstance(item, dict) or not item:
                continue
            idx_val = raw_i if isinstance(raw_i, int) and not isinstance(raw_i, bool) else -1
            if best_item is None or idx_val >= best_idx:
                best_idx = idx_val
                best_item = item
        if best_item is not None:
            return best_item
    for item in reversed(items):
        if isinstance(item, dict) and item:
            return item
    return None


def _slim_execution_status(es: Any) -> Any:
    if not isinstance(es, dict):
        return es
    out: dict[str, Any] = {}
    for rk in ("modelRequest", "modelRetry", "retry"):
        sub = es.get(rk)
        if isinstance(sub, dict):
            out[rk] = {
                k: sub[k]
                for k in ("attempt", "maxAttempts", "retryAt", "statusCode", "reason", "error")
                if k in sub
            }
    return out


def distill_large_update_dict(upd: dict[str, Any], is_initial_snapshot: bool) -> dict[str, Any]:
    """Distill a large update into a compact telemetry dict preserving executionStatus."""
    slim: dict[str, Any] = {}
    for k in ("conversationId", "status", "executorLoopStatus", "fullyIdle", "contextWindowUsage"):
        if k in upd:
            slim[k] = upd[k]
    if "executionStatus" in upd:
        slim["executionStatus"] = _slim_execution_status(upd["executionStatus"])
    if isinstance(em := extract_latest_executor_metadata(upd), dict):
        if slim_em := slim_executor_metadata(em):
            slim["executorMetadata"] = slim_em
    if isinstance(ci := upd.get("compactionInfo"), dict) and isinstance(ci.get("compactedAtStepIndices"), list):
        slim["compactionInfo"] = {"compactedAtStepIndices": list(ci["compactedAtStepIndices"])}
    if isinstance(bg := upd.get("backgroundTasksUpdate"), dict):
        slim_bgs: list[dict[str, Any]] = []
        slim_idx: list[int] = []
        for i, t in zip(bg.get("indices") or [], bg.get("backgroundTasks") or []):
            if isinstance(i, int) and isinstance(t, dict):
                snap = t.get("taskSnapshot") if isinstance(t.get("taskSnapshot"), dict) else {}
                bg_entry: dict[str, Any] = {
                    "stepIndex": t.get("stepIndex"),
                    "idx": t.get("idx"),
                    "taskSnapshot": {
                        sk: snap[sk] for sk in ("stepIndex", "originStepIndex", "sourceStepIndex") if sk in snap
                    },
                }
                if isinstance(bg_step := t.get("step"), dict):
                    bg_meta = bg_step.get("metadata") if isinstance(bg_step.get("metadata"), dict) else {}
                    src_info = (
                        bg_meta.get("sourceTrajectoryStepInfo")
                        if isinstance(bg_meta.get("sourceTrajectoryStepInfo"), dict)
                        else {}
                    )
                    if isinstance(sv := src_info.get("stepIndex"), int) and not isinstance(sv, bool):
                        bg_entry["step"] = {"metadata": {"sourceTrajectoryStepInfo": {"stepIndex": sv}}}
                slim_idx.append(i)
                slim_bgs.append(bg_entry)
        slim["backgroundTasksUpdate"] = {
            "totalLength": bg.get("totalLength", 0),
            "indices": slim_idx,
            "backgroundTasks": slim_bgs,
        }
    if isinstance(mtu := upd.get("mainTrajectoryUpdate"), dict):
        slim_mtu: dict[str, Any] = {}
        if isinstance(su := mtu.get("stepsUpdate"), dict):
            tot = int(su.get("totalLength", 0) or 0)
            idxs = su.get("indices") or []
            stps = su.get("steps") or []
            n = min(len(idxs), len(stps))
            last_pr = -1
            for p in range(n - 1, -1, -1):
                if isinstance(stps[p], dict) and stps[p].get("type") == "CORTEX_STEP_TYPE_PLANNER_RESPONSE":
                    last_pr = p
                    break
            cutoff = 0
            if is_initial_snapshot and n > 80:
                cutoff = min(n - 80, last_pr if last_pr >= 0 else (n - 80))
            out_i: list[int] = []
            out_s: list[dict[str, Any]] = []
            max_old_ui_idx = -1
            max_old_ui_st: Optional[dict[str, Any]] = None
            for p in range(n):
                idx, st = idxs[p], stps[p]
                if not isinstance(idx, int) or not isinstance(st, dict):
                    continue
                if p < cutoff and str(st.get("status") or "") not in ("CORTEX_STEP_STATUS_RUNNING", "RUNNING"):
                    if st.get("type") == "CORTEX_STEP_TYPE_USER_INPUT" and idx >= max_old_ui_idx:
                        max_old_ui_idx = idx
                        max_old_ui_st = {"type": "CORTEX_STEP_TYPE_USER_INPUT", "status": st.get("status")}
                    continue
                meta = st.get("metadata") if isinstance(st.get("metadata"), dict) else {}
                tc = meta.get("toolCall") if isinstance(meta.get("toolCall"), dict) else {}
                s_slim: dict[str, Any] = {
                    "type": st.get("type"),
                    "status": st.get("status"),
                    "metadata": {
                        mk: meta[mk]
                        for mk in (
                            "createdAt",
                            "startedAt",
                            "completedAt",
                            "finishedGeneratingAt",
                            "viewableAt",
                            "generatorModel",
                            "modelUsage",
                            "logUri",
                        )
                        if mk in meta
                    },
                }
                if "name" in tc:
                    s_slim["metadata"]["toolCall"] = {"name": tc["name"]}
                if is_daemon_step_dict(st, tc):
                    s_slim["isDaemon"] = True
                if (sched_dur := extract_schedule_duration_sec(st, tc)) > 0.0:
                    s_slim["durationSec"] = round(sched_dur, 1)
                if isinstance(td_st := st.get("taskDetails"), dict) and td_st.get("logUri"):
                    s_slim["taskDetails"] = {"logUri": td_st["logUri"]}
                if isinstance(st.get("runWorkflow"), dict):
                    s_slim["runWorkflow"] = {}
                if isinstance(rc_st := st.get("runCommand"), dict):
                    s_slim["runCommand"] = {"logUri": rc_st["logUri"]} if rc_st.get("logUri") else {}
                keep_pr = (
                    (not is_initial_snapshot)
                    or (p == last_pr)
                    or (str(st.get("status") or "") in ACTIVE_PLANNER_STEP_STATUSES)
                )
                if (
                    keep_pr
                    and st.get("type") == "CORTEX_STEP_TYPE_PLANNER_RESPONSE"
                    and isinstance(pr := st.get("plannerResponse"), dict)
                ):
                    pr_slim: dict[str, Any] = {
                        pk: pr[pk]
                        for pk in ("thinking", "response", "modifiedResponse", "thinkingDuration")
                        if pk in pr
                    }
                    if isinstance(raw_tcs := pr.get("toolCalls"), list):
                        pr_slim["toolCalls"] = [
                            {tk: tci[tk] for tk in ("name", "argumentsJson", "arguments", "argsJson", "input") if tk in tci}
                            for tci in raw_tcs
                            if isinstance(tci, dict)
                        ]
                    s_slim["plannerResponse"] = pr_slim
                out_i.append(idx)
                out_s.append(s_slim)
            if max_old_ui_st is not None:
                out_i.insert(0, max_old_ui_idx)
                out_s.insert(0, max_old_ui_st)
            slim_mtu["stepsUpdate"] = {"totalLength": tot, "indices": out_i, "steps": out_s}
        gmu = (
            mtu.get("generatorMetadatasUpdate")
            if isinstance(mtu.get("generatorMetadatasUpdate"), dict)
            else mtu.get("generatorMetadataUpdate")
        )
        if isinstance(gmu, dict):
            slim_gmu: dict[str, Any] = {}
            if "totalLength" in gmu:
                slim_gmu["totalLength"] = gmu["totalLength"]
            if isinstance(gmu.get("indices"), list):
                slim_gmu["indices"] = gmu["indices"]
            if isinstance(gms := gmu.get("generatorMetadatas"), list):
                last_tb_i = -1
                for gi in range(len(gms) - 1, -1, -1):
                    if isinstance(gms[gi], dict) and get_gm_token_breakdown_groups(gms[gi]):
                        last_tb_i = gi
                        break
                slim_gmu["generatorMetadatas"] = [
                    slim_gm_item(g, keep_token_breakdown=(gi == last_tb_i)) if isinstance(g, dict) else g
                    for gi, g in enumerate(gms)
                ]
            elif isinstance(gm_single := gmu.get("generatorMetadata"), dict):
                slim_gmu["generatorMetadata"] = slim_gm_item(gm_single, keep_token_breakdown=True)
            elif isinstance(gm_list := gmu.get("generatorMetadata"), list):
                last_tb_i = -1
                for gi in range(len(gm_list) - 1, -1, -1):
                    if isinstance(gm_list[gi], dict) and get_gm_token_breakdown_groups(gm_list[gi]):
                        last_tb_i = gi
                        break
                slim_gmu["generatorMetadata"] = [
                    slim_gm_item(g, keep_token_breakdown=(gi == last_tb_i)) if isinstance(g, dict) else g
                    for gi, g in enumerate(gm_list)
                ]
            else:
                slim_gmu = gmu
            slim_mtu["generatorMetadatasUpdate"] = slim_gmu
        elif isinstance(mtu.get("generatorMetadata"), dict):
            slim_mtu["generatorMetadata"] = slim_gm_item(mtu["generatorMetadata"], keep_token_breakdown=True)
        ws = mtu.get("waitingSteps")
        if isinstance(ws, list) and ws:
            slim_mtu["waitingSteps"] = ws[:16]
        elif isinstance(ws, dict) and ws:
            slim_mtu["waitingSteps"] = dict(ws)
        slim["mainTrajectoryUpdate"] = slim_mtu
    return slim


def distill_large_update_bytes(upd: dict[str, Any], is_initial_snapshot: bool) -> bytes:
    slim = distill_large_update_dict(upd, is_initial_snapshot=is_initial_snapshot)
    return json.dumps(slim, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def parse_execution_status_retry(upd: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Parse native executionStatus.modelRequest / modelRetry retry telemetry."""
    es = upd.get("executionStatus")
    if not isinstance(es, dict) or not es:
        return None
    mr: Optional[dict[str, Any]] = None
    explicit_retry_key = False
    if isinstance(es.get("modelRequest"), dict) and es["modelRequest"]:
        mr = es["modelRequest"]
    elif isinstance(es.get("modelRetry"), dict) and es["modelRetry"]:
        mr = es["modelRetry"]
        explicit_retry_key = True
    elif isinstance(es.get("retry"), dict) and es["retry"]:
        mr = es["retry"]
        explicit_retry_key = True
    if not isinstance(mr, dict):
        return None
    attempt = max(0, to_int_safe(mr.get("attempt")))
    max_attempts = max(0, to_int_safe(mr.get("maxAttempts")))
    raw_retry_at = mr.get("retryAt")
    if isinstance(raw_retry_at, str):
        retry_at = parse_iso_ts(raw_retry_at)
    else:
        rf = finite_float(raw_retry_at)
        retry_at = float(rf) if (rf is not None and rf > 0.0) else 0.0
    if attempt >= 2 or retry_at > 0.0 or (explicit_retry_key and attempt >= 1):
        status_code = to_int_safe(mr.get("statusCode"))
        reason_txt = f"{mr.get('reason') or ''} {mr.get('error') or ''}"
        is_quota = status_code == 429 or is_quota_exhausted_text(reason_txt)
        return {
            "attempt": max(1, attempt),
            "maxAttempts": max_attempts,
            "retryAt": retry_at,
            "isQuotaExhausted": is_quota,
        }
    return None


# ------------------------------------------------------------------
# GeneratorMetadata Parsing & Cache-Cliff Historical Reconstruction
# ------------------------------------------------------------------


def extract_gm_raw_items(main_upd: dict[str, Any]) -> tuple[list[Any], Optional[list[Any]]]:
    gm_upd = (
        main_upd.get("generatorMetadatasUpdate")
        if isinstance(main_upd.get("generatorMetadatasUpdate"), dict)
        else main_upd.get("generatorMetadataUpdate")
    )
    raw_items: list[Any] = []
    indices: Optional[list[Any]] = None
    if isinstance(gm_upd, dict):
        if isinstance(raw_idx := gm_upd.get("indices"), list):
            indices = raw_idx
        candidates = (
            gm_upd.get("generatorMetadatas")
            if gm_upd.get("generatorMetadatas") is not None
            else gm_upd.get("generatorMetadata")
        )
        if isinstance(candidates, list):
            raw_items.extend(candidates)
        elif isinstance(candidates, dict):
            raw_items.append(candidates)
        elif "chatModel" in gm_upd or "usage" in gm_upd:
            raw_items.append(gm_upd)
    elif isinstance(main_upd.get("generatorMetadata"), dict):
        raw_items.append(main_upd["generatorMetadata"])
    return raw_items, indices


def gm_key_rank(gm_key: str) -> tuple[int, int]:
    if gm_key.startswith("idx:"):
        try:
            return (2, int(gm_key[4:]))
        except ValueError:
            pass
    elif gm_key.startswith("st:"):
        try:
            return (1, int(gm_key[3:]))
        except ValueError:
            pass
    return (0, -1)


def parse_generator_usage_items_with_steps(
    main_upd: dict[str, Any], is_initial: bool
) -> tuple[
    list[tuple[str, tuple[int, int, int, int, int]]],
    Optional[tuple[int, int, int, int, int]],
    bool,
    list[tuple[int, str]],
    dict[str, dict[str, Any]],
]:
    """Parse generatorMetadatasUpdate items for cumulative/last-turn usage, step->idx map, and per-gm meta."""
    raw_items, indices = extract_gm_raw_items(main_upd)
    parsed: list[tuple[str, tuple[int, int, int, int, int]]] = []
    step_idx_pairs: list[tuple[int, str]] = []
    gm_meta_by_key: dict[str, dict[str, Any]] = {}
    latest_usage: Optional[tuple[int, int, int, int, int]] = None
    best_order: Optional[tuple[int, int, int, int]] = None
    for pos_i, gm in enumerate(raw_items):
        if not isinstance(gm, dict):
            continue
        chat_m = gm.get("chatModel") if isinstance(gm.get("chatModel"), dict) else gm
        full_u = extract_full_usage(chat_m)
        if full_u is None and chat_m is not gm:
            full_u = extract_full_usage(gm)
        if full_u is None:
            continue
        u = (
            chat_m.get("usage")
            if isinstance(chat_m.get("usage"), dict)
            else (gm.get("usage") if isinstance(gm.get("usage"), dict) else {})
        )
        gm_model = str(
            chat_m.get("model")
            or (u.get("model") if isinstance(u, dict) else "")
            or gm.get("model")
            or ""
        ).strip()
        int_steps: list[int] = []
        max_step_idx = -1
        if isinstance(step_idxs_all := gm.get("stepIndices"), list):
            int_steps = [s for s in step_idxs_all if isinstance(s, int) and not isinstance(s, bool)]
            if int_steps:
                max_step_idx = max(int_steps)
        elif isinstance(gm.get("stepIndex"), int) and not isinstance(gm.get("stepIndex"), bool):
            int_steps = [int(gm["stepIndex"])]
            max_step_idx = int_steps[0]

        if indices is not None and pos_i < len(indices) and isinstance(indices[pos_i], int) and not isinstance(indices[pos_i], bool):
            gm_idx = int(indices[pos_i])
            gm_key = f"idx:{gm_idx}"
            order_key = (2, gm_idx, max_step_idx, pos_i)
            for si in int_steps:
                step_idx_pairs.append((si, gm_key))
        elif indices is None and is_initial:
            gm_key = f"idx:{pos_i}"
            order_key = (2, pos_i, max_step_idx, pos_i)
            for si in int_steps:
                step_idx_pairs.append((si, gm_key))
        elif max_step_idx >= 0:
            step_key = int_steps[0] if int_steps else max_step_idx
            gm_key = f"st:{step_key}"
            order_key = (1, max_step_idx, -1, pos_i)
        else:
            uid = u.get("messageId") or u.get("responseId") or gm.get("executionId")
            gm_key = f"id:{uid if uid else pos_i}"
            order_key = (0, pos_i, -1, pos_i)
        parsed.append((gm_key, full_u))
        gm_meta_by_key[gm_key] = {"stepIndices": int_steps, "model": gm_model}
        if best_order is None or order_key >= best_order:
            best_order = order_key
            latest_usage = full_u
    starts_from_zero = bool(parsed) and is_initial and (indices is None or (len(indices) > 0 and indices[0] == 0))
    return parsed, latest_usage, starts_from_zero, step_idx_pairs, gm_meta_by_key


def parse_generator_metadatas_update(
    main_upd: dict[str, Any], min_step_idx: int = 0
) -> tuple[dict[int, dict[str, Any]], Optional[dict[str, Any]]]:
    by_step: dict[int, dict[str, Any]] = {}
    latest: Optional[dict[str, Any]] = None
    latest_top_children: list[dict[str, Any]] = []
    raw_items, _ = extract_gm_raw_items(main_upd)

    for gm in raw_items:
        if not isinstance(gm, dict):
            continue
        chat_m = gm.get("chatModel") if isinstance(gm.get("chatModel"), dict) else gm
        usage_raw = chat_m.get("usage") if isinstance(chat_m.get("usage"), dict) else gm.get("usage")
        tokens_tuple = extract_usage_tokens(usage_raw)
        ris = (
            chat_m.get("retryInfos")
            if isinstance(chat_m.get("retryInfos"), list)
            else (gm.get("retryInfos") if isinstance(gm.get("retryInfos"), list) else None)
        )
        retry_cnt = (
            len(ris)
            if isinstance(ris, list)
            else max(
                0,
                to_int_safe(
                    chat_m.get("retryCount") if chat_m.get("retryCount") is not None else gm.get("retryCount")
                ),
            )
        )
        tb_groups = get_gm_token_breakdown_groups(gm)
        tb_top = (
            extract_top_children_from_groups(tb_groups, limit=6, fallback_non_chat_groups=False) if tb_groups else []
        )
        if tb_top:
            latest_top_children = tb_top
        info: dict[str, Any] = {
            "tokens": tokens_tuple,
            "ttftSec": parse_proto_duration_sec(chat_m.get("timeToFirstToken") or gm.get("timeToFirstToken")),
            "streamSec": parse_proto_duration_sec(chat_m.get("streamingDuration") or gm.get("streamingDuration")),
            "model": str(
                chat_m.get("model") or (usage_raw.get("model") if isinstance(usage_raw, dict) else "") or ""
            ).strip(),
            "responseModel": str(chat_m.get("responseModel") or "").strip(),
            "modelDisplayName": str(chat_m.get("modelDisplayName") or "").strip(),
            "retryCount": retry_cnt,
        }
        if tb_top:
            info["topChildren"] = tb_top
        if isinstance(step_indices := gm.get("stepIndices"), list):
            for si in step_indices:
                if isinstance(si, int) and si >= min_step_idx:
                    by_step[si] = info
        elif isinstance(gm.get("stepIndex"), int) and gm["stepIndex"] >= min_step_idx:
            by_step[int(gm["stepIndex"])] = info
        if tokens_tuple is not None or latest is None:
            latest = info
    if latest is not None and latest_top_children and not latest.get("topChildren"):
        latest = {**latest, "topChildren": latest_top_children}
    return by_step, latest


def reconstruct_initial_cache_exemptions(
    rt: ConversationRuntime,
    gm_meta_by_key: dict[str, dict[str, Any]],
    step_meta_map: dict[int, tuple[float, float, str]],
    compacted_indices: list[int],
) -> None:
    """Reconstruct historical cache-cliff exemptions on initial snapshot via step timestamps, model switches, and compaction."""
    ranked_keys = sorted(
        (k for k in rt.usage_by_gm.keys() if k != "_folded"),
        key=lambda k: (gm_key_rank(k), k),
    )
    if not ranked_keys:
        return

    comp_set = [int(c) for c in compacted_indices if isinstance(c, int) and not isinstance(c, bool)]
    prev_end_ts = 0.0
    prev_model = ""
    prev_max_step = -1
    latest_turn_ts = 0.0

    for pos, canon_key in enumerate(ranked_keys):
        gm_meta = gm_meta_by_key.get(canon_key) or {}
        gm_steps: list[int] = list(gm_meta.get("stepIndices") or [])
        if not gm_steps and canon_key.startswith("st:"):
            try:
                gm_steps = [int(canon_key[3:])]
            except ValueError:
                gm_steps = []

        start_candidates: list[float] = []
        end_candidates: list[float] = []
        step_models: list[str] = []
        for si in gm_steps:
            sm = step_meta_map.get(si)
            if sm is not None:
                c_ts, done_ts, s_model = sm
                if c_ts > 0.0:
                    start_candidates.append(c_ts)
                if done_ts > 0.0:
                    end_candidates.append(done_ts)
                elif c_ts > 0.0:
                    end_candidates.append(c_ts)
                if s_model:
                    step_models.append(s_model)
            elif (st := rt.steps_by_idx.get(si)) is not None:
                c_ts = float(st.get("createdAt") or st.get("startedAt") or 0.0)
                done_ts = float(st.get("completedAt") or c_ts or 0.0)
                if c_ts > 0.0:
                    start_candidates.append(c_ts)
                if done_ts > 0.0:
                    end_candidates.append(done_ts)

        cur_start_ts = min(start_candidates) if start_candidates else 0.0
        cur_end_ts = max(end_candidates) if end_candidates else cur_start_ts
        cur_model = str(gm_meta.get("model") or (step_models[-1] if step_models else "")).strip()
        cur_min_step = min(gm_steps) if gm_steps else -1
        cur_max_step = max(gm_steps) if gm_steps else -1

        exempt = False
        if pos == 0 and rt.fork_parent_cid:
            exempt = True
        if pos > 0:
            ttl_sec = TUNABLES.IDLE_CACHE_EXEMPT_SEC
            if prev_end_ts > 0.0 and cur_start_ts > 0.0 and (cur_start_ts - prev_end_ts) >= ttl_sec:
                exempt = True
            if prev_model and cur_model and prev_model.lower() != cur_model.lower():
                exempt = True
            if comp_set and prev_max_step >= 0 and cur_min_step >= 0:
                if any(prev_max_step <= ci <= cur_max_step for ci in comp_set):
                    exempt = True

        if exempt:
            rt.gm_exempt_cache_keys.add(canon_key)

        if cur_end_ts > 0.0:
            prev_end_ts = cur_end_ts
            latest_turn_ts = max(latest_turn_ts, cur_end_ts)
        elif cur_start_ts > 0.0:
            prev_end_ts = cur_start_ts
            latest_turn_ts = max(latest_turn_ts, cur_start_ts)
        if cur_model:
            prev_model = cur_model
        if cur_max_step >= 0:
            prev_max_step = cur_max_step

    if latest_turn_ts > rt.last_turn_at:
        rt.last_turn_at = latest_turn_ts


def update_turn_usage_and_cache_streak_locked(
    rt: ConversationRuntime,
    usage_items: list[tuple[str, tuple[int, int, int, int, int]]],
    fallback_latest: Optional[tuple[int, int, int, int, int]],
) -> None:
    if not usage_items and not rt.usage_by_gm:
        if fallback_latest is not None and not rt.last_cache_gm_key:
            rt.last_turn_usage = fallback_latest
        return
    ranked_items = [(k, v) for k, v in rt.usage_by_gm.items() if k != "_folded"]
    if ranked_items:
        ranked_items.sort(key=lambda kv: (gm_key_rank(kv[0]), kv[0]))
        newest_key, newest_u5 = ranked_items[-1]
        rt.last_cache_gm_key = newest_key
        rt.last_turn_usage = newest_u5
        rt.last_turn_cache_exempt = newest_key in rt.gm_exempt_cache_keys
        streak = 0
        for gm_key, u5 in reversed(ranked_items):
            if gm_key in rt.gm_exempt_cache_keys:
                break
            denom = int(u5[0]) + int(u5[1])
            if denom < 40_000:
                continue
            hit_pct = (float(u5[1]) / float(denom)) * 100.0
            if hit_pct < 10.0:
                streak += 1
            else:
                break
        rt.cache_miss_streak = streak
    elif fallback_latest is not None:
        rt.last_turn_usage = fallback_latest


# ------------------------------------------------------------------
# Model Slug Formatting & Calibration Parsing
# ------------------------------------------------------------------


def prettify_model_slug(raw: str, explicit_tier: str) -> str:
    tokens = [t for t in re.split(r"[-_]+", raw.strip()) if t]
    if not tokens:
        return raw.strip()
    if tokens[0].lower() == "model" and len(tokens) > 1:
        tokens = tokens[1:]
    if explicit_tier:
        while len(tokens) > 1 and tokens[-1].lower() in ("xhigh", "high", "low", "medium", "tiered"):
            tokens.pop()
    merged: list[str] = []
    i = 0
    while i < len(tokens):
        if (
            i + 1 < len(tokens)
            and tokens[i].isdigit()
            and tokens[i + 1].isdigit()
            and len(tokens[i]) <= 2
            and len(tokens[i + 1]) <= 2
        ):
            merged.append(f"{tokens[i]}.{tokens[i + 1]}")
            i += 2
        else:
            merged.append(tokens[i])
            i += 1
    acronyms = {"gpt": "GPT", "oss": "OSS", "ai": "AI", "o1": "o1", "o3": "o3", "o4": "o4"}
    parts = [
        acronyms[t.lower()]
        if t.lower() in acronyms
        else (t.upper() if re.fullmatch(r"\d+[bBkKmM]", t) else (t.capitalize() if t.isalpha() else t))
        for t in merged
    ]
    base = " ".join(parts).strip()
    if not base:
        return raw.strip()
    return f"{base} ({explicit_tier})" if explicit_tier else base


_LEGACY_GEMINI4_CAL_DISPLAY_RE = re.compile(
    r"^GEMINI\s+4\s+(NEON|CARBON|HYDROGEN|HELIUM|ARGON)\b",
    re.IGNORECASE,
)
_LEGACY_GEMINI4_CAL_SLUG_RE = re.compile(
    r"^GEMINI[-_]4[-_](NEON|CARBON|HYDROGEN|HELIUM|ARGON)\b",
    re.IGNORECASE,
)


def normalize_model_cal_key(key: str) -> str:
    ku = " ".join((key or "").strip().upper().split())
    if not ku:
        return ""
    ku = _LEGACY_GEMINI4_CAL_DISPLAY_RE.sub(r"GEMINI \1", ku)
    ku = _LEGACY_GEMINI4_CAL_SLUG_RE.sub(r"GEMINI-\1", ku)
    return ku


def is_poisoned_claude_cal(key_upper: str, item: dict[str, float]) -> bool:
    if any(tok in key_upper for tok in ("CLAUDE", "SONNET", "OPUS", "HAIKU")):
        if "think" not in item and float(item.get("resp") or 0.0) >= 2.0:
            return True
    return False


def parse_model_cal_dict(raw: Any) -> dict[str, dict[str, float]]:
    if not isinstance(raw, dict) or raw.get("v") != 1 or not isinstance(raw.get("models"), dict):
        return {}
    loaded: dict[str, dict[str, float]] = {}
    bounds = (
        ("overall", TUNABLES.CAL_OVERALL_BOUNDS[0], TUNABLES.CAL_OVERALL_BOUNDS[1]),
        ("think", TUNABLES.CAL_THINK_BOUNDS[0], TUNABLES.CAL_THINK_BOUNDS[1]),
        ("resp", TUNABLES.CAL_RESP_BOUNDS[0], TUNABLES.CAL_RESP_BOUNDS[1]),
    )
    for k, v in raw["models"].items():
        if (
            not isinstance(k, str)
            or not (ku := normalize_model_cal_key(k))
            or ku == "AUTO"
            or needs_model_label_refresh(ku)
            or not isinstance(v, dict)
        ):
            continue
        item: dict[str, float] = {}
        for dim, lo, hi in bounds:
            fv = finite_float(v.get(dim))
            if fv is not None and lo <= fv <= hi:
                item[dim] = round(fv, 4)
        if is_poisoned_claude_cal(ku, item):
            item.pop("resp", None)
        if "think" in item or "resp" in item:
            item.pop("overall", None)
        if item:
            u_ts = finite_float(v.get("updatedAt"))
            item["updatedAt"] = round(u_ts, 1) if (u_ts is not None and u_ts > 0.0) else 0.0
            existing = loaded.get(ku)
            if existing is None:
                if len(loaded) >= TUNABLES.MAX_MODEL_CALIBRATIONS:
                    continue
                loaded[ku] = item
            else:
                if float(item.get("updatedAt") or 0.0) >= float(existing.get("updatedAt") or 0.0):
                    combined = dict(existing)
                    combined.update(item)
                else:
                    combined = dict(item)
                    combined.update(existing)
                if "think" in combined or "resp" in combined:
                    combined.pop("overall", None)
                loaded[ku] = combined
    return loaded


_ASYNC_OR_META_BATCH_TOOLS = frozenset(
    {
        "run_command",
        "run_workflow",
        "schedule",
        "wait",
        "ask_question",
        "invoke_subagent",
        "send_message",
        "manage_task",
        "manage_subagents",
        "swarm",
        "swarm_wait",
        "post_message",
    }
)


def evaluate_completed_tool_batches_locked(
    rt: ConversationRuntime,
    bg_indices: set[int],
    conversation_idle: bool = False,
) -> None:
    if len(rt.steps_by_idx) < 3:
        return
    ordered_idxs = sorted(rt.steps_by_idx.keys())
    n = len(ordered_idxs)
    i = 0
    while i < n:
        p_idx = ordered_idxs[i]
        p_st = rt.steps_by_idx[p_idx]
        if p_st.get("type") != "CORTEX_STEP_TYPE_PLANNER_RESPONSE":
            i += 1
            continue
        j = i + 1
        batch_steps: list[dict[str, Any]] = []
        closed_by_boundary = False
        while j < n:
            s_idx = ordered_idxs[j]
            st = rt.steps_by_idx[s_idx]
            stype = str(st.get("type") or "")
            if stype in ("CORTEX_STEP_TYPE_PLANNER_RESPONSE", "CORTEX_STEP_TYPE_USER_INPUT"):
                closed_by_boundary = True
                break
            batch_steps.append(st)
            j += 1
        if batch_steps and p_idx not in rt.evaluated_tool_batch_pidxs:
            if p_st.get("status") not in ("RUNNING", "PENDING", "WAITING", "QUEUED") and (
                closed_by_boundary or conversation_idle
            ):
                all_terminal = all(
                    str(bs.get("status") or "") not in ("RUNNING", "PENDING", "WAITING", "QUEUED")
                    for bs in batch_steps
                )
                if all_terminal:
                    rt.evaluated_tool_batch_pidxs.add(p_idx)
                    sync_intervals: list[tuple[float, float]] = []
                    for bs in batch_steps:
                        if bs.get("status") != "DONE" or bs.get("isDaemon"):
                            continue
                        if int(bs.get("idx", -1)) in bg_indices:
                            continue
                        tname = normalize_tool_key(str(bs.get("toolName") or ""))
                        if tname in _ASYNC_OR_META_BATCH_TOOLS:
                            continue
                        raw_s = float(bs.get("rawStartedAt") or 0.0)
                        comp_s = float(bs.get("completedAt") or 0.0)
                        if raw_s > 0.0 and comp_s >= raw_s:
                            sync_intervals.append((raw_s, comp_s))
                    if len(sync_intervals) >= 2:
                        sync_intervals.sort(key=lambda pair: (pair[0], pair[1]))
                        has_overlap = False
                        max_end = sync_intervals[0][1]
                        for s_ts, e_ts in sync_intervals[1:]:
                            if s_ts < (max_end - 0.0005):
                                has_overlap = True
                                break
                            if e_ts > max_end:
                                max_end = e_ts
                        if has_overlap:
                            rt.parallel_tool_batches += 1
                            rt.last_tool_batch_serial = False
                        else:
                            rt.serial_tool_batches += 1
                            rt.last_tool_batch_serial = True
        i = j if j > i + 1 else (i + 1)
    if len(rt.evaluated_tool_batch_pidxs) > 240:
        rt.evaluated_tool_batch_pidxs = set(sorted(rt.evaluated_tool_batch_pidxs)[-160:])


# ------------------------------------------------------------------
# Step / Background Queries, Token Speed, and Heartbeat Computation
# ------------------------------------------------------------------


def active_planner_phase_label(rt: ConversationRuntime) -> str:
    return SPEED_PHASE_LABELS.get(rt.ts_phase, "等待首字") if rt.ts_phase != "idle" else "等待首字"


def reset_active_token_speed_locked(rt: ConversationRuntime) -> None:
    rt.ts_active_step_idx = -1
    rt.ts_step_created_at = rt.ts_first_token_at = rt.ts_first_chunk_tokens = 0.0
    rt.ts_last_growth_at = rt.ts_baseline_at = rt.ts_baseline_tokens = rt.ts_thinking_ended_at = 0.0
    rt.ts_baseline_raw = (0.0, 0.0)
    rt.ts_joined_midstream = rt.ts_window_ready = False
    rt.ts_phase = "idle"
    rt.ts_raw_think_chars = rt.ts_raw_resp_chars = rt.ts_raw_tc_chars = 0
    rt.ts_est_think_tokens = rt.ts_est_resp_tokens = rt.ts_est_output_tokens = 0
    rt.ts_cum_points = []
    rt.ts_live_tps = rt.ts_peak_tps = 0.0
    rt.ts_ttft_ms = 0


def update_planner_step_live_locked(
    rt: ConversationRuntime,
    eff_cal_think: float,
    eff_cal_resp: float,
    idx: int,
    think_str: str,
    resp_str: str,
    tc_str: str,
    created_ts: float,
    viewable_ts: float,
    now: float,
    is_initial: bool,
    was_seen_before: bool,
    has_thinking_done: bool = False,
) -> bool:
    """Update live streaming token-speed state. Returns True if text grew in this frame."""
    think_len, resp_len, tc_len = len(think_str), len(resp_str), len(tc_str)
    has_content = bool(think_str.strip() or resp_str.strip() or tc_str.strip())
    raw_think = estimate_raw_text_tokens(think_str)
    raw_resp = estimate_raw_text_tokens(resp_str) + estimate_raw_text_tokens(tc_str)
    rt.ts_step_raw_chars_by_idx[idx] = (raw_think, raw_resp)

    cal_think, cal_resp = raw_think * eff_cal_think, raw_resp * eff_cal_resp
    cal_total = cal_think + cal_resp
    est_think_int, est_resp_int = int(round(cal_think)), int(round(cal_resp))
    est_out_int = est_think_int + est_resp_int
    if has_content and est_out_int <= 0:
        if think_str.strip() and not (resp_str.strip() or tc_str.strip()):
            est_think_int = 1
        else:
            est_resp_int = 1
        est_out_int = est_think_int + est_resp_int

    if idx != rt.ts_active_step_idx:
        waiting_since = rt.ts_waiting_turn_since
        reset_active_token_speed_locked(rt)
        rt.ts_active_step_idx = idx
        rt.ts_waiting_turn_since = 0.0
        if created_ts > 0 and -2.0 <= (now - created_ts) < TUNABLES.PLANNER_CREATED_TS_MAX_AGE_SEC:
            rt.ts_step_created_at = min(now, created_ts)
        elif waiting_since > 0 and 0.0 <= (now - waiting_since) < TUNABLES.PLANNER_CREATED_TS_MAX_AGE_SEC:
            rt.ts_step_created_at = waiting_since
        else:
            rt.ts_step_created_at = now
        rt.ts_last_growth_at = rt.ts_baseline_at = now

        is_midstream_join = is_initial or (
            not was_seen_before and viewable_ts > 0.0 and (now - viewable_ts) >= 1.5 and cal_total > 45.0
        )
        if has_content and is_midstream_join:
            rt.ts_joined_midstream = True
            rt.ts_baseline_at, rt.ts_baseline_tokens = now, cal_total
            rt.ts_baseline_raw = (raw_think, raw_resp)
            rt.ts_first_token_at = viewable_ts if viewable_ts > 0 else now
            rt.ts_ttft_ms = (
                max(1, int(round((viewable_ts - created_ts) * 1000.0))) if (viewable_ts > created_ts > 0) else 0
            )
            rt.ts_phase = "tool_calls" if tc_str.strip() else ("generating" if resp_str.strip() else "thinking")
            if has_thinking_done and resp_len == 0 and tc_len == 0:
                rt.ts_thinking_ended_at = now
                rt.ts_phase = "generating"
            rt.ts_raw_think_chars, rt.ts_raw_resp_chars, rt.ts_raw_tc_chars = think_len, resp_len, tc_len
            rt.ts_est_think_tokens, rt.ts_est_resp_tokens, rt.ts_est_output_tokens = (
                est_think_int,
                est_resp_int,
                est_out_int,
            )
            rt.ts_cum_points = [(now, raw_think, raw_resp)]
            return True
        if not has_content:
            rt.ts_phase = "waiting_ttft"
            return False
    elif is_initial:
        if has_content:
            rt.ts_cum_points = [(now, raw_think, raw_resp)]
            if rt.ts_joined_midstream:
                rt.ts_baseline_tokens = (rt.ts_baseline_raw[0] * eff_cal_think) + (rt.ts_baseline_raw[1] * eff_cal_resp)
            rt.ts_raw_think_chars = max(rt.ts_raw_think_chars, think_len)
            rt.ts_raw_resp_chars = max(rt.ts_raw_resp_chars, resp_len)
            rt.ts_raw_tc_chars = max(rt.ts_raw_tc_chars, tc_len)
            rt.ts_est_think_tokens, rt.ts_est_resp_tokens, rt.ts_est_output_tokens = (
                est_think_int,
                est_resp_int,
                est_out_int,
            )
            rt.ts_last_growth_at = now
        else:
            if (
                created_ts > 0
                and rt.ts_first_token_at <= 0
                and -2.0 <= (now - created_ts) < TUNABLES.PLANNER_CREATED_TS_MAX_AGE_SEC
            ):
                rt.ts_step_created_at = (
                    min(rt.ts_step_created_at, created_ts) if rt.ts_step_created_at > 0 else min(now, created_ts)
                )
            rt.ts_phase = "waiting_ttft"
        return False

    if rt.ts_joined_midstream:
        rt.ts_baseline_tokens = (rt.ts_baseline_raw[0] * eff_cal_think) + (rt.ts_baseline_raw[1] * eff_cal_resp)

    if (
        created_ts > 0
        and rt.ts_first_token_at <= 0
        and -2.0 <= (now - created_ts) < TUNABLES.PLANNER_CREATED_TS_MAX_AGE_SEC
    ):
        rt.ts_step_created_at = (
            min(rt.ts_step_created_at, created_ts) if rt.ts_step_created_at > 0 else min(now, created_ts)
        )
    if not has_content:
        rt.ts_phase = "waiting_ttft"
        return False

    prev_had_resp_or_tc = (rt.ts_raw_resp_chars > 0) or (rt.ts_raw_tc_chars > 0)
    d_think = think_len - rt.ts_raw_think_chars
    d_resp = resp_len - rt.ts_raw_resp_chars
    d_tc = tc_len - rt.ts_raw_tc_chars
    grew = (d_think > 0) or (d_resp > 0) or (d_tc > 0)
    if d_tc > 0:
        rt.ts_phase = "tool_calls"
    elif d_resp > 0:
        rt.ts_phase = "generating"
    elif d_think > 0:
        rt.ts_phase = "thinking"
    elif has_thinking_done and not prev_had_resp_or_tc:
        if rt.ts_thinking_ended_at <= 0.0:
            rt.ts_thinking_ended_at = now
        rt.ts_phase = "generating"
    elif rt.ts_phase not in ("thinking", "generating", "tool_calls"):
        rt.ts_phase = "tool_calls" if tc_str.strip() else ("generating" if resp_str.strip() else "thinking")

    if has_thinking_done and rt.ts_thinking_ended_at <= 0.0 and not prev_had_resp_or_tc and resp_len == 0 and tc_len == 0:
        rt.ts_thinking_ended_at = now

    if rt.ts_first_token_at <= 0:
        rt.ts_first_token_at, rt.ts_first_chunk_tokens = now, cal_total
        if rt.ts_step_created_at > 0 and now > rt.ts_step_created_at:
            rt.ts_ttft_ms = max(1, int(round((now - rt.ts_step_created_at) * 1000.0)))
        elif viewable_ts > created_ts > 0:
            rt.ts_ttft_ms = max(1, int(round((viewable_ts - created_ts) * 1000.0)))
        rt.ts_cum_points = [(now, raw_think, raw_resp)]
        rt.ts_last_growth_at = now
        grew = True
    elif grew:
        pts = rt.ts_cum_points
        mono_th = max(pts[-1][1] if pts else 0.0, raw_think)
        mono_rs = max(pts[-1][2] if pts else 0.0, raw_resp)
        if (
            (d_resp > 0 or d_tc > 0)
            and not prev_had_resp_or_tc
            and rt.ts_thinking_ended_at > 0.0
            and now > rt.ts_thinking_ended_at
        ):
            anchor_th = pts[-1][1] if pts else raw_think
            anchor_rs = pts[-1][2] if pts else 0.0
            pts[:] = [(rt.ts_thinking_ended_at, anchor_th, anchor_rs), (now, mono_th, mono_rs)]
            rt.ts_last_growth_at = rt.ts_thinking_ended_at
        elif pts and now <= pts[-1][0]:
            pts[-1] = (pts[-1][0], mono_th, mono_rs)
        else:
            pts.append((now, mono_th, mono_rs))

        win_sec = 4.5 if rt.ts_phase == "thinking" else 2.0
        win_cutoff = now - win_sec
        while len(pts) >= 2 and pts[1][0] <= win_cutoff:
            pts.pop(0)
        if len(pts) >= 2 and pts[0][0] < win_cutoff < pts[1][0]:
            t0, th0, rs0 = pts[0]
            t1, th1, rs1 = pts[1]
            if (t1 - t0) > 1e-6:
                frac = (win_cutoff - t0) / (t1 - t0)
                pts[0] = (win_cutoff, th0 + frac * (th1 - th0), rs0 + frac * (rs1 - rs0))

        span = (pts[-1][0] - pts[0][0]) if len(pts) >= 2 else 0.0
        if len(pts) >= 2 and span >= 0.25:
            v_start = (pts[0][1] * eff_cal_think) + (pts[0][2] * eff_cal_resp)
            v_end = (pts[-1][1] * eff_cal_think) + (pts[-1][2] * eff_cal_resp)
            inst_tps = max(0.0, v_end - v_start) / max(0.25, span)
            prev_gap, prev_live = now - rt.ts_last_growth_at, rt.ts_live_tps
            decay_grace = (
                TUNABLES.THINK_DECAY_GRACE_SEC if rt.ts_phase == "thinking" else TUNABLES.GEN_DECAY_GRACE_SEC
            )
            if prev_gap > decay_grace and prev_live > 0.0:
                prev_live *= math.exp(-0.45 * (prev_gap - decay_grace))
            rt.ts_live_tps = (
                inst_tps
                if (not rt.ts_window_ready or prev_live <= 0.0)
                else ((0.45 * inst_tps) + (0.55 * prev_live))
            )
            rt.ts_window_ready = True
            rt.ts_peak_tps = max(rt.ts_peak_tps, rt.ts_live_tps)
            rt.ts_step_peak_by_idx[idx] = rt.ts_peak_tps
        rt.ts_last_growth_at = now
    elif not rt.ts_window_ready and len(rt.ts_cum_points) == 1:
        rt.ts_first_chunk_tokens = cal_total

    rt.ts_raw_think_chars = max(rt.ts_raw_think_chars, think_len)
    rt.ts_raw_resp_chars = max(rt.ts_raw_resp_chars, resp_len)
    rt.ts_raw_tc_chars = max(rt.ts_raw_tc_chars, tc_len)
    rt.ts_est_think_tokens, rt.ts_est_resp_tokens, rt.ts_est_output_tokens = est_think_int, est_resp_int, est_out_int
    return grew


def finalize_planner_step_locked(
    rt: ConversationRuntime,
    idx: int,
    st: Optional[dict[str, Any]],
    gm_info: Optional[dict[str, Any]],
    now: float,
    is_initial: bool,
    eff_cal_fn: Callable[[ConversationRuntime], tuple[float, float]],
    calibrate_fn: Callable[..., None],
) -> None:
    meta = st.get("metadata") if isinstance(st, dict) and isinstance(st.get("metadata"), dict) else {}
    pr = st.get("plannerResponse") if isinstance(st, dict) and isinstance(st.get("plannerResponse"), dict) else {}
    if pr:
        raw_think = estimate_raw_text_tokens(str(pr.get("thinking") or ""))
        raw_resp = estimate_raw_text_tokens(str(pr.get("modifiedResponse") or pr.get("response") or "")) + estimate_raw_text_tokens(
            extract_tool_calls_text(pr.get("toolCalls"))
        )
        if (raw_think + raw_resp) > 0:
            rt.ts_step_raw_chars_by_idx[idx] = (raw_think, raw_resp)

    created_ts = parse_iso_ts(str(meta.get("createdAt") or "")) or float(rt.steps_by_idx.get(idx, {}).get("createdAt") or 0.0)
    viewable_ts = parse_iso_ts(str(meta.get("viewableAt") or "")) or float(rt.steps_by_idx.get(idx, {}).get("viewableAt") or 0.0)
    finished_ts = parse_iso_ts(str(meta.get("finishedGeneratingAt") or meta.get("completedAt") or "")) or float(
        rt.steps_by_idx.get(idx, {}).get("completedAt") or 0.0
    )
    exact_tokens = (gm_info.get("tokens") if isinstance(gm_info, dict) else None) or extract_usage_tokens(meta.get("modelUsage"))
    prev_rec = (
        rt.ts_last_completed
        if (isinstance(rt.ts_last_completed, dict) and int(rt.ts_last_completed.get("stepIndex", -1)) == idx)
        else None
    )

    step_model = str(meta.get("generatorModel") or "").strip()
    if not step_model and isinstance(meta.get("modelUsage"), dict):
        step_model = str(meta["modelUsage"].get("model") or "").strip()

    is_exact = False
    if exact_tokens is not None:
        out_tokens, think_tokens, resp_tokens = exact_tokens
        is_exact = True
        calibrate_fn(
            rt,
            idx,
            out_tokens,
            exact_think_tokens=think_tokens,
            exact_resp_tokens=resp_tokens,
            gm_info=gm_info,
            step_model=step_model,
            is_initial=is_initial,
        )
        raw_pair_fin = rt.ts_step_raw_chars_by_idx.get(idx)
        if (
            think_tokens == 0
            and out_tokens > 0
            and resp_tokens >= int(out_tokens * 0.95)
            and raw_pair_fin is not None
            and raw_pair_fin[0] > 0.0
            and (raw_pair_fin[0] + raw_pair_fin[1]) > 0.0
        ):
            think_tokens = max(
                1, min(out_tokens, int(round(out_tokens * (raw_pair_fin[0] / (raw_pair_fin[0] + raw_pair_fin[1])))))
            )
            resp_tokens = max(0, out_tokens - think_tokens)
    elif prev_rec is not None and bool(prev_rec.get("isExact")):
        out_tokens = int(prev_rec.get("outputTokens") or 0)
        think_tokens = int(prev_rec.get("thinkingTokens") or 0)
        resp_tokens = int(prev_rec.get("responseTokens") or 0)
        is_exact = True
    elif idx == rt.ts_active_step_idx and rt.ts_est_output_tokens > 0:
        out_tokens, think_tokens, resp_tokens = rt.ts_est_output_tokens, rt.ts_est_think_tokens, rt.ts_est_resp_tokens
    elif idx in rt.ts_step_raw_chars_by_idx:
        rt_pair = rt.ts_step_raw_chars_by_idx[idx]
        eff_cal_think, eff_cal_resp = eff_cal_fn(rt)
        think_tokens, resp_tokens = int(round(rt_pair[0] * eff_cal_think)), int(round(rt_pair[1] * eff_cal_resp))
        out_tokens = think_tokens + resp_tokens
    elif prev_rec is not None:
        out_tokens = int(prev_rec.get("outputTokens") or 0)
        think_tokens = int(prev_rec.get("thinkingTokens") or 0)
        resp_tokens = int(prev_rec.get("responseTokens") or 0)
    else:
        out_tokens = think_tokens = resp_tokens = 0

    ttft_sec = float(gm_info.get("ttftSec") or 0.0) if isinstance(gm_info, dict) else 0.0
    stream_sec = float(gm_info.get("streamSec") or 0.0) if isinstance(gm_info, dict) else 0.0
    was_live_full = idx == rt.ts_active_step_idx and not rt.ts_joined_midstream
    live_ttft_ms = rt.ts_ttft_ms if (idx == rt.ts_active_step_idx and rt.ts_ttft_ms > 0) else 0
    live_first_at = rt.ts_first_token_at if was_live_full else 0.0
    live_last_at = rt.ts_last_growth_at if was_live_full else 0.0
    live_created_at = rt.ts_step_created_at if was_live_full else 0.0

    if live_ttft_ms > 0:
        ttft_ms = live_ttft_ms
    elif prev_rec is not None and int(prev_rec.get("ttftMs") or 0) > 0:
        ttft_ms = int(prev_rec["ttftMs"])
    elif viewable_ts > created_ts > 0:
        ttft_ms = max(1, int(round((viewable_ts - created_ts) * 1000.0)))
    elif ttft_sec > 0.0:
        ttft_ms = max(1, int(round(ttft_sec * 1000.0)))
    else:
        ttft_ms = 0

    gm_total_sec = (ttft_sec + stream_sec) if (ttft_sec > 0.0 or stream_sec > 0.0) else 0.0
    meta_total_sec = (finished_ts - created_ts) if (finished_ts > created_ts > 0.0) else 0.0
    meta_view_sec = (finished_ts - viewable_ts) if (finished_ts > viewable_ts > 0.0) else 0.0
    live_end_ts = finished_ts if (finished_ts > live_first_at > 0.0) else max(now, live_last_at)
    live_stream_sec = (live_end_ts - live_first_at) if (live_first_at > 0.0 and live_end_ts > live_first_at) else 0.0
    live_total_sec = (now - live_created_at) if (live_created_at > 0.0 and now > live_created_at) else 0.0

    raw_pair_known = rt.ts_step_raw_chars_by_idx.get(idx)
    invisible_thinking_only = bool(
        raw_pair_known is not None and raw_pair_known[0] <= 0.0 and think_tokens > 0 and resp_tokens > 0
    )

    gen_sec = 0.0
    avg_tps = 0.0
    if out_tokens > 0:
        if invisible_thinking_only and stream_sec >= 0.18 and (resp_tokens / stream_sec) <= 380.0:
            gen_sec = stream_sec
            avg_tps = round(resp_tokens / stream_sec, 1)
        elif stream_sec >= 0.25 and (out_tokens / stream_sec) <= 380.0:
            gen_sec = stream_sec
        elif live_stream_sec >= 0.35 and (out_tokens / live_stream_sec) <= 380.0:
            gen_sec = live_stream_sec
        elif meta_view_sec >= 0.35 and (out_tokens / meta_view_sec) <= 380.0:
            gen_sec = meta_view_sec
        elif gm_total_sec >= 0.20:
            gen_sec = gm_total_sec
        elif meta_total_sec >= 0.20:
            gen_sec = meta_total_sec
        elif live_total_sec >= 0.20:
            gen_sec = live_total_sec
        elif prev_rec is not None and float(prev_rec.get("elapsedGenSec") or 0.0) >= 0.20:
            gen_sec = float(prev_rec["elapsedGenSec"])
        else:
            gen_sec = max(stream_sec, gm_total_sec, meta_total_sec, live_stream_sec, 0.0)

    if avg_tps <= 0.0:
        avg_tps = round(out_tokens / gen_sec, 1) if (out_tokens > 0 and gen_sec >= 0.15) else 0.0
    if avg_tps <= 0.0 and prev_rec is not None and float(prev_rec.get("avgTokensPerSec") or 0.0) > 0.0:
        avg_tps = float(prev_rec["avgTokensPerSec"])

    recorded_peak = rt.ts_step_peak_by_idx.get(idx, 0.0)
    if idx == rt.ts_active_step_idx:
        recorded_peak = max(recorded_peak, rt.ts_peak_tps)
    if prev_rec is not None:
        recorded_peak = max(recorded_peak, float(prev_rec.get("peakTokensPerSec") or 0.0))
    peak_tps = round(max(recorded_peak, avg_tps), 1)

    if (out_tokens > 0 or prev_rec is not None) and idx >= int((rt.ts_last_completed or {}).get("stepIndex", -1)):
        rt.ts_last_completed = {
            "active": False,
            "phase": "idle",
            "phaseLabel": "最近一轮",
            "displayTokensPerSec": avg_tps,
            "liveTokensPerSec": 0.0,
            "avgTokensPerSec": avg_tps,
            "peakTokensPerSec": peak_tps,
            "outputTokens": int(out_tokens),
            "thinkingTokens": int(think_tokens),
            "responseTokens": int(resp_tokens),
            "isExact": bool(is_exact),
            "ttftMs": int(ttft_ms),
            "elapsedGenSec": round(gen_sec, 2),
            "stepIndex": int(idx),
            "isSilentThinking": False,
            "thinkingElapsedSec": 0.0,
        }
    if idx == rt.ts_active_step_idx:
        reset_active_token_speed_locked(rt)


def collect_bg_step_indices_locked(rt: ConversationRuntime) -> set[int]:
    bg_indices: set[int] = set()
    for indices in rt.bg_tasks_by_idx.values():
        bg_indices.update(indices)
    return bg_indices


def current_turn_floor_idx_locked(rt: ConversationRuntime) -> int:
    floor_idx = max(0, int(rt.last_user_input_idx))
    for idx, st in rt.steps_by_idx.items():
        if st.get("type") == "CORTEX_STEP_TYPE_PLANNER_RESPONSE" and st.get("status") == "DONE":
            if idx > floor_idx:
                floor_idx = idx
    return floor_idx


def find_foreground_running_step_locked(
    rt: ConversationRuntime, include_planner: bool = True
) -> Optional[dict[str, Any]]:
    bg_indices = collect_bg_step_indices_locked(rt)
    floor_idx = current_turn_floor_idx_locked(rt)
    tool_candidates: list[tuple[float, int, dict[str, Any]]] = []
    planner_candidate: Optional[dict[str, Any]] = None
    for idx in sorted(rt.steps_by_idx.keys(), reverse=True):
        if idx < floor_idx or idx in bg_indices:
            continue
        st = rt.steps_by_idx[idx]
        s_stat = st.get("status")
        stype = str(st.get("type") or "")
        if stype == "CORTEX_STEP_TYPE_PLANNER_RESPONSE":
            if include_planner and s_stat in ("GENERATING", "RUNNING", "PENDING") and planner_candidate is None:
                planner_candidate = st
            continue
        if s_stat == "RUNNING" and not st.get("isDaemon"):
            eff_started = float(st.get("startedAt") or st.get("createdAt") or 0.0)
            run_since = float(st.get("runningSince") or 0.0)
            started = max(eff_started, run_since) if run_since > 0.0 else eff_started
            tool_candidates.append((started if started > 0.0 else float("inf"), idx, st))
    if tool_candidates:
        tool_candidates.sort(key=lambda item: (item[0], item[1]))
        return tool_candidates[0][2]
    return planner_candidate


def has_foreground_active_tool_locked(rt: ConversationRuntime) -> bool:
    bg_indices = collect_bg_step_indices_locked(rt)
    floor_idx = current_turn_floor_idx_locked(rt)
    for idx, st in rt.steps_by_idx.items():
        if idx < floor_idx or idx in bg_indices:
            continue
        if st.get("type") == "CORTEX_STEP_TYPE_PLANNER_RESPONSE":
            continue
        if st.get("status") in ("RUNNING", "WAITING", "PENDING") and not st.get("isDaemon"):
            return True
    return False


def find_waiting_approval_step_locked(rt: ConversationRuntime) -> Optional[dict[str, Any]]:
    bg_step_indices = collect_bg_step_indices_locked(rt)
    seen_done_planner = False
    for idx in sorted(rt.steps_by_idx.keys(), reverse=True):
        st = rt.steps_by_idx[idx]
        st_status = st.get("status")
        if (
            not seen_done_planner
            and st_status == "WAITING"
            and st.get("type") != "CORTEX_STEP_TYPE_USER_INPUT"
            and idx not in bg_step_indices
            and idx >= rt.last_user_input_idx
        ):
            return st
        if st.get("type") == "CORTEX_STEP_TYPE_PLANNER_RESPONSE" and st_status == "DONE":
            seen_done_planner = True
    return None


def extract_waiting_step_from_summary(summary: dict[str, Any]) -> Optional[dict[str, Any]]:
    ws_list = summary.get("waitingSteps")
    if not isinstance(ws_list, list) or not ws_list:
        return None
    for entry in reversed(ws_list):
        if not isinstance(entry, dict):
            continue
        step_obj = entry.get("step") if isinstance(entry.get("step"), dict) else entry
        if not isinstance(step_obj, dict):
            continue
        step_idx = to_int_safe(entry.get("stepIndex")) if entry.get("stepIndex") is not None else -1
        stype = str(step_obj.get("type") or "").strip()
        if stype == "CORTEX_STEP_TYPE_USER_INPUT":
            continue
        meta = step_obj.get("metadata") if isinstance(step_obj.get("metadata"), dict) else {}
        tc = meta.get("toolCall") if isinstance(meta.get("toolCall"), dict) else {}
        tool_name = str(tc.get("name") or "").strip()
        if not tool_name:
            if isinstance(step_obj.get("runWorkflow"), dict):
                tool_name = "run_workflow"
            elif stype == "CORTEX_STEP_TYPE_RUN_COMMAND" or isinstance(step_obj.get("runCommand"), dict):
                tool_name = "run_command"
            elif stype:
                tool_name = normalize_tool_key(stype)
        started_at = parse_iso_ts(str(meta.get("startedAt") or meta.get("createdAt") or ""))
        return {
            "idx": step_idx,
            "type": stype,
            "status": "WAITING",
            "toolName": tool_name,
            "startedAt": started_at,
            "createdAt": started_at,
        }
    return None


def find_active_bg_script_locked(
    rt: ConversationRuntime,
    exclude_step_idx: int = -1,
    include_schedule: bool = True,
) -> Optional[dict[str, Any]]:
    for st in sorted(rt.steps_by_idx.values(), key=lambda item: int(item.get("idx") or 0), reverse=True):
        if st.get("status") != "RUNNING":
            continue
        st_idx = int(st.get("idx") or 0)
        if exclude_step_idx >= 0 and st_idx == exclude_step_idx:
            continue
        stype = str(st.get("type") or "")
        tool_name = str(st.get("toolName") or "").strip()
        if tool_name == "run_workflow":
            kind = "workflow"
            resolved_tool = "run_workflow"
        elif (tool_name == "run_command" or stype == "CORTEX_STEP_TYPE_RUN_COMMAND") and not st.get("isDaemon"):
            kind = "command"
            resolved_tool = tool_name or "run_command"
        elif include_schedule and tool_name == "schedule" and not st.get("isDaemon"):
            kind = "schedule"
            resolved_tool = "schedule"
        else:
            continue
        started_at = float(st.get("startedAt") or st.get("createdAt") or 0.0)
        dur_sec = float(st.get("durationSec") or 0.0)
        out: dict[str, Any] = {
            "kind": kind,
            "toolName": resolved_tool,
            "stepIndex": st_idx,
            "startedAt": round(started_at, 3) if started_at > 0 else 0.0,
            "logUri": str(st.get("logUri") or ""),
        }
        if dur_sec > 0.0:
            out["durationSec"] = round(dur_sec, 1)
        return out
    if isinstance(rt.db_bg_script, dict):
        if not include_schedule and str(rt.db_bg_script.get("kind") or "") == "schedule":
            return None
        bg_idx = int(rt.db_bg_script.get("stepIndex", -1))
        if exclude_step_idx >= 0 and bg_idx == exclude_step_idx:
            return None
        if bg_idx in rt.steps_by_idx and (
            rt.steps_by_idx[bg_idx].get("status") != "RUNNING" or bool(rt.steps_by_idx[bg_idx].get("isDaemon"))
        ):
            rt.db_bg_script = None
            return None
        if rt.stream_connected and rt.stream_initial_seen:
            bg_live_set = collect_bg_step_indices_locked(rt)
            if bg_idx not in bg_live_set and bg_idx not in rt.steps_by_idx:
                rt.db_bg_script = None
                return None
        db_started = float(rt.db_bg_script.get("startedAt") or 0.0)
        db_dur = float(rt.db_bg_script.get("durationSec") or 0.0)
        out_db: dict[str, Any] = {
            "kind": str(rt.db_bg_script.get("kind") or "command"),
            "toolName": str(rt.db_bg_script.get("toolName") or ""),
            "stepIndex": bg_idx,
            "startedAt": round(db_started, 3) if db_started > 0 else 0.0,
            "logUri": str(rt.db_bg_script.get("logUri") or ""),
        }
        if db_dur > 0.0:
            out_db["durationSec"] = round(db_dur, 1)
        return out_db
    return None


def max_known_step_idx_locked(rt: ConversationRuntime) -> int:
    max_idx = max(rt.total_steps - 1 if rt.total_steps > 0 else -1, rt.last_step_index)
    if rt.steps_by_idx:
        max_idx = max(max_idx, max(rt.steps_by_idx.keys()))
    if rt.db_recent_steps:
        max_idx = max(max_idx, max(int(d["idx"]) for d in rt.db_recent_steps))
    return max_idx


def infer_waiting_turn_since_locked(rt: ConversationRuntime, now: float) -> float:
    bg_indices = collect_bg_step_indices_locked(rt)
    for idx in sorted(rt.steps_by_idx.keys(), reverse=True):
        if idx in bg_indices:
            continue
        st = rt.steps_by_idx[idx]
        stype = str(st.get("type") or "")
        sstat = str(st.get("status") or "")
        if stype == "CORTEX_STEP_TYPE_PLANNER_RESPONSE" and sstat == "DONE":
            if short_run_status(rt.raw_executor_loop_status) != "RUNNING":
                return 0.0
            cand = float(st.get("completedAt") or st.get("startedAt") or st.get("createdAt") or 0.0)
            if cand > 0.0 and 0.0 <= (now - cand) <= TUNABLES.PLANNER_CREATED_TS_MAX_AGE_SEC:
                return min(now, cand)
            return 0.0
        cand = float(st.get("completedAt") or st.get("startedAt") or st.get("createdAt") or 0.0)
        if cand > 0.0 and -2.0 <= (now - cand) <= TUNABLES.PLANNER_CREATED_TS_MAX_AGE_SEC:
            return min(now, cand)
        break
    fallback = float(rt.last_stream_frame_at or rt.last_modified_at or 0.0)
    if fallback > 0.0 and 0.0 <= (now - fallback) <= 30.0:
        return min(now, fallback)
    return 0.0


def compute_token_speed_locked(rt: ConversationRuntime, now: float) -> dict[str, Any]:
    if rt.ts_active_step_idx >= 0:
        phase = rt.ts_phase if rt.ts_phase in ("waiting_ttft", "thinking", "generating", "tool_calls") else "waiting_ttft"
        cur_tok = float(rt.ts_est_output_tokens)
        if phase == "waiting_ttft" or cur_tok <= 0.0:
            avg_tps = 0.0
            elapsed_gen = max(0.0, now - rt.ts_step_created_at) if rt.ts_step_created_at > 0 else 0.0
        elif rt.ts_joined_midstream:
            dt_mid = max(0.0, now - rt.ts_baseline_at)
            d_mid_tok = max(0.0, cur_tok - float(rt.ts_baseline_tokens))
            if dt_mid >= 0.25 and d_mid_tok > 0.0:
                avg_tps = round(d_mid_tok / max(0.35, dt_mid), 1)
                elapsed_gen = dt_mid
            elif rt.ts_first_token_at > 0.0 and rt.ts_first_token_at < rt.ts_baseline_at and cur_tok > 0.0:
                dt_view = now - rt.ts_first_token_at
                if 0.25 <= dt_view <= 300.0:
                    est_mid = cur_tok / dt_view
                    avg_tps = round(est_mid, 1) if est_mid <= 380.0 else 0.0
                    elapsed_gen = dt_view
                else:
                    avg_tps = 0.0
                    elapsed_gen = dt_mid
            else:
                avg_tps = 0.0
                elapsed_gen = dt_mid
        else:
            dt_first = max(0.0, now - rt.ts_first_token_at) if rt.ts_first_token_at > 0 else 0.0
            if rt.ts_first_chunk_tokens > 25.0:
                if rt.ts_step_created_at > 0.0 and 0.0 < (rt.ts_first_token_at - rt.ts_step_created_at) <= 2.5:
                    decode_start = rt.ts_step_created_at
                else:
                    est_burst = min(1.5, max(0.25, rt.ts_first_chunk_tokens / 120.0))
                    decode_start = rt.ts_first_token_at - est_burst
            else:
                decode_start = (
                    max(rt.ts_step_created_at, rt.ts_first_token_at - 0.12)
                    if rt.ts_step_created_at > 0.0
                    else (rt.ts_first_token_at - 0.12)
                )
            first_silence = max(0.0, now - rt.ts_last_growth_at) if rt.ts_last_growth_at > 0 else 0.0
            chunk1_grace = 4.5 if phase == "thinking" else 2.5
            if not rt.ts_window_ready and cur_tok < 15.0 and first_silence > 0.5:
                avg_tps = 0.0
            elif not rt.ts_window_ready and first_silence <= chunk1_grace and rt.ts_last_growth_at > decode_start:
                avg_tps = round(cur_tok / max(0.25, rt.ts_last_growth_at - decode_start), 1)
            else:
                avg_tps = round(cur_tok / max(0.25, now - decode_start), 1)
            elapsed_gen = dt_first

        raw_live = rt.ts_live_tps if rt.ts_window_ready else 0.0
        silence_sec = max(0.0, now - rt.ts_last_growth_at) if rt.ts_last_growth_at > 0 else 0.0
        decay_grace = TUNABLES.THINK_DECAY_GRACE_SEC if phase == "thinking" else TUNABLES.GEN_DECAY_GRACE_SEC
        silence_zero = TUNABLES.THINK_SILENCE_ZERO_SEC if phase == "thinking" else TUNABLES.GEN_SILENCE_ZERO_SEC
        if silence_sec > silence_zero:
            live_tps = 0.0
        elif silence_sec > decay_grace and raw_live > 0.0:
            decayed = raw_live * math.exp(-0.45 * (silence_sec - decay_grace))
            live_tps = round(decayed, 1) if decayed >= 0.1 else 0.0
        else:
            live_tps = round(raw_live, 1)

        if silence_sec > silence_zero:
            display_tps = 0.0
        elif not rt.ts_window_ready:
            display_tps = avg_tps
        elif silence_sec <= (silence_zero - 2.0) and cur_tok > 0.0 and live_tps < 0.5:
            display_tps = round(max(live_tps, avg_tps), 1)
        else:
            display_tps = live_tps if live_tps > 0.0 else (avg_tps if silence_sec <= (silence_zero - 2.0) else 0.0)

        is_silent_thinking = bool(phase == "thinking" and silence_sec >= TUNABLES.THINK_SILENT_WARN_SEC)
        if phase == "thinking":
            think_origin = rt.ts_step_created_at or rt.ts_first_token_at or rt.ts_last_growth_at or now
            thinking_elapsed_sec = round(max(0.0, now - think_origin), 1)
            is_ts_active = silence_sec <= silence_zero
        else:
            if rt.ts_thinking_ended_at > rt.ts_step_created_at > 0.0:
                thinking_elapsed_sec = round(max(0.0, rt.ts_thinking_ended_at - rt.ts_step_created_at), 1)
            else:
                thinking_elapsed_sec = 0.0
            is_ts_active = True if phase == "waiting_ttft" else (silence_sec <= silence_zero and display_tps > 0.0)

        return {
            "active": is_ts_active,
            "phase": phase,
            "phaseLabel": SPEED_PHASE_LABELS.get(phase, "输出中"),
            "displayTokensPerSec": display_tps,
            "liveTokensPerSec": live_tps,
            "avgTokensPerSec": avg_tps,
            "peakTokensPerSec": round(max(rt.ts_peak_tps, live_tps), 1),
            "outputTokens": int(rt.ts_est_output_tokens),
            "thinkingTokens": int(rt.ts_est_think_tokens),
            "responseTokens": int(rt.ts_est_resp_tokens),
            "isExact": False,
            "ttftMs": int(rt.ts_ttft_ms),
            "elapsedGenSec": round(elapsed_gen, 2),
            "stepIndex": int(rt.ts_active_step_idx),
            "isSilentThinking": is_silent_thinking,
            "thinkingElapsedSec": thinking_elapsed_sec,
        }

    is_loop_running = (
        short_run_status(rt.raw_status) == "RUNNING" or short_run_status(rt.raw_executor_loop_status) == "RUNNING"
    )
    if is_loop_running and not has_foreground_active_tool_locked(rt):
        wait_since = rt.ts_waiting_turn_since
        if wait_since <= 0.0 and rt.stream_connected and rt.stream_initial_seen:
            wait_since = infer_waiting_turn_since_locked(rt, now)
        elif wait_since <= 0.0 and rt.last_modified_at > 0.0 and 0.0 <= (now - rt.last_modified_at) <= 60.0:
            wait_since = min(now, rt.last_modified_at)
        if wait_since > 0.0 and (now - wait_since) <= TUNABLES.PLANNER_CREATED_TS_MAX_AGE_SEC:
            return {
                "active": True,
                "phase": "waiting_ttft",
                "phaseLabel": SPEED_PHASE_LABELS["waiting_ttft"],
                "displayTokensPerSec": 0.0,
                "liveTokensPerSec": 0.0,
                "avgTokensPerSec": 0.0,
                "peakTokensPerSec": round(rt.ts_peak_tps, 1),
                "outputTokens": 0,
                "thinkingTokens": 0,
                "responseTokens": 0,
                "isExact": False,
                "ttftMs": 0,
                "elapsedGenSec": round(max(0.0, now - wait_since), 2),
                "stepIndex": -1,
                "isSilentThinking": False,
                "thinkingElapsedSec": 0.0,
            }

    if isinstance(rt.ts_last_completed, dict):
        avg_done = round(float(rt.ts_last_completed.get("avgTokensPerSec") or 0.0), 1)
        return {
            "active": False,
            "phase": "idle",
            "phaseLabel": "最近一轮",
            "displayTokensPerSec": avg_done,
            "liveTokensPerSec": 0.0,
            "avgTokensPerSec": avg_done,
            "peakTokensPerSec": round(float(rt.ts_last_completed.get("peakTokensPerSec") or avg_done), 1),
            "outputTokens": int(rt.ts_last_completed.get("outputTokens") or 0),
            "thinkingTokens": int(rt.ts_last_completed.get("thinkingTokens") or 0),
            "responseTokens": int(rt.ts_last_completed.get("responseTokens") or 0),
            "isExact": bool(rt.ts_last_completed.get("isExact", False)),
            "ttftMs": int(rt.ts_last_completed.get("ttftMs") or 0),
            "elapsedGenSec": round(float(rt.ts_last_completed.get("elapsedGenSec") or 0.0), 2),
            "stepIndex": int(rt.ts_last_completed.get("stepIndex", -1)),
            "isSilentThinking": False,
            "thinkingElapsedSec": 0.0,
        }
    return empty_token_speed()


def collect_hb_log_checks_locked(
    rt: ConversationRuntime, now: float, stall_sec: int
) -> list[tuple[int, str, float]]:
    if stall_sec <= 0:
        return []
    checks: list[tuple[int, str, float]] = []
    raw_short = short_run_status(rt.raw_status)
    is_loop_running = (
        short_run_status(rt.raw_executor_loop_status) == "RUNNING"
        or raw_short == "RUNNING"
        or rt.ts_active_step_idx >= 0
    )
    fg_step = find_foreground_running_step_locked(rt, include_planner=False) if is_loop_running else None
    if fg_step is None and is_loop_running and rt.db_recent_steps:
        bg_step_indices = collect_bg_step_indices_locked(rt)
        turn_floor_idx = current_turn_floor_idx_locked(rt)
        for dbs in rt.db_recent_steps:
            d_idx = int(dbs["idx"])
            known_st = rt.steps_by_idx.get(d_idx)
            if isinstance(known_st, dict) and (known_st.get("status") != "RUNNING" or bool(known_st.get("isDaemon"))):
                continue
            if bool(dbs.get("isDaemon")):
                continue
            if dbs.get("statusInt") == 2 and d_idx not in bg_step_indices and d_idx >= turn_floor_idx:
                fg_step = {
                    "idx": d_idx,
                    "type": str(dbs["stepTypeInt"]),
                    "status": "RUNNING",
                    "toolName": dbs.get("toolName") or "",
                    "startedAt": dbs.get("startedAt") or dbs.get("createdAt") or 0.0,
                }
                break
    if isinstance(fg_step, dict):
        fg_idx = int(fg_step.get("idx", -1))
        fg_tool = str(fg_step.get("toolName") or "").strip()
        fg_type = str(fg_step.get("type") or "")
        if fg_idx >= 0 and fg_tool and not is_intentional_wait_step(fg_tool, fg_type):
            eff_st = float(fg_step.get("startedAt") or fg_step.get("createdAt") or 0.0)
            run_s = float(fg_step.get("runningSince") or 0.0)
            started = max(eff_st, run_s) if run_s > 0.0 else eff_st
            if started > 0.0 and (now - started) >= stall_sec:
                step_uri = str(fg_step.get("logUri") or (rt.steps_by_idx.get(fg_idx) or {}).get("logUri") or "").strip()
                if normalize_tool_key(fg_tool) == "run_command" or normalize_tool_key(fg_type) == "run_command" or step_uri:
                    checks.append((fg_idx, step_uri, 30.0))
    elif not is_loop_running:
        bg = find_active_bg_script_locked(rt, exclude_step_idx=-1)
        bg_thresh = max(int(stall_sec) * 2, int(TUNABLES.BG_SCRIPT_STALL_SILENCE_SEC))
        if isinstance(bg, dict) and bg.get("kind") == "command":
            bg_idx = int(bg.get("stepIndex", -1))
            bg_start = float(bg.get("startedAt") or 0.0)
            if bg_idx >= 0 and bg_start > 0.0 and (now - bg_start) >= bg_thresh:
                checks.append((bg_idx, str(bg.get("logUri") or ""), float(bg_thresh)))
    return checks


def compute_heartbeat_locked(
    rt: ConversationRuntime,
    now: float,
    stall_sec: int,
    log_fresh_fn: Callable[[str, int, str, float, float], bool],
    log_fresh_map: Optional[dict[tuple[str, int], bool]] = None,
) -> dict[str, Any]:
    raw_short = short_run_status(rt.raw_status)
    exec_short = short_run_status(rt.raw_executor_loop_status)
    is_root_waiting_user = raw_short == "WAITING_FOR_USER" or exec_short == "WAITING_FOR_USER"
    is_loop_running = (
        exec_short in ("RUNNING", "QUEUED") or raw_short in ("RUNNING", "QUEUED") or rt.ts_active_step_idx >= 0
    )
    is_terminal_stop = raw_short in ("CANCELED", "CANCELLED", "ABORTED", "ERROR", "FAILED")
    bg_step_indices = collect_bg_step_indices_locked(rt)
    max_known_idx = max_known_step_idx_locked(rt)
    turn_floor_idx = current_turn_floor_idx_locked(rt)
    running_step: Optional[dict[str, Any]] = (
        find_foreground_running_step_locked(rt, include_planner=True) if is_loop_running else None
    )
    waiting_step: Optional[dict[str, Any]] = None
    latest_step: Optional[dict[str, Any]] = None
    seen_done_planner = False

    for idx in sorted(rt.steps_by_idx.keys(), reverse=True):
        st = rt.steps_by_idx[idx]
        if latest_step is None:
            latest_step = st
        st_status = st.get("status")
        if (
            waiting_step is None
            and not is_terminal_stop
            and not seen_done_planner
            and st_status == "WAITING"
            and st.get("type") != "CORTEX_STEP_TYPE_USER_INPUT"
            and idx not in bg_step_indices
            and idx >= rt.last_user_input_idx
        ):
            waiting_step = st
        if st.get("type") == "CORTEX_STEP_TYPE_PLANNER_RESPONSE" and st_status == "DONE":
            seen_done_planner = True

    if rt.db_recent_steps:
        if latest_step is None:
            d0 = rt.db_recent_steps[0]
            latest_step = {
                "idx": d0["idx"],
                "type": str(d0["stepTypeInt"]),
                "status": "RUNNING"
                if (
                    is_loop_running
                    and d0["statusInt"] == 2
                    and not d0.get("isDaemon")
                    and int(d0["idx"]) >= turn_floor_idx
                )
                else "DONE",
                "toolName": d0.get("toolName") or "",
                "startedAt": d0.get("startedAt") or d0.get("createdAt") or 0.0,
            }
        if running_step is None and is_loop_running:
            for dbs in rt.db_recent_steps:
                d_idx = int(dbs["idx"])
                known_st = rt.steps_by_idx.get(d_idx)
                if isinstance(known_st, dict) and (known_st.get("status") != "RUNNING" or bool(known_st.get("isDaemon"))):
                    continue
                if bool(dbs.get("isDaemon")):
                    continue
                if dbs.get("statusInt") == 2 and d_idx not in bg_step_indices and d_idx >= turn_floor_idx:
                    running_step = {
                        "idx": d_idx,
                        "type": str(dbs["stepTypeInt"]),
                        "status": "RUNNING",
                        "toolName": dbs.get("toolName") or "",
                        "startedAt": dbs.get("startedAt") or dbs.get("createdAt") or 0.0,
                    }
                    break

    is_waiting_approval = bool(
        (waiting_step is not None and not is_terminal_stop)
        or (is_root_waiting_user and not is_terminal_stop and rt.ts_active_step_idx < 0)
    )
    target = (waiting_step if (is_waiting_approval and waiting_step is not None) else None) or running_step or latest_step
    step_idx = int(target["idx"]) if target else max(0, max_known_idx)
    raw_tool_name = str(target.get("toolName") or "").strip() if target else ""
    step_type = str(target.get("type") or "") if target else ""
    fg_raw_tool = str(running_step.get("toolName") or "").strip() if running_step is not None else ""
    fg_step_type = str(running_step.get("type") or "") if running_step is not None else ""
    is_running_tool = bool(
        running_step is not None and fg_raw_tool and fg_step_type != "CORTEX_STEP_TYPE_PLANNER_RESPONSE"
    )

    if is_waiting_approval:
        tool_name = raw_tool_name or "等待审批"
        wait_started_at = float(target.get("startedAt") or target.get("createdAt") or 0.0) if target else 0.0
        elapsed = max(0.0, round(now - wait_started_at, 1)) if wait_started_at > 0 else 0.0
    elif is_loop_running:
        if raw_tool_name and running_step is not None:
            tool_name = raw_tool_name
        elif step_type == "CORTEX_STEP_TYPE_PLANNER_RESPONSE" or rt.ts_active_step_idx >= 0:
            tool_name = active_planner_phase_label(rt)
        else:
            tool_name = raw_tool_name or "执行中"
        if running_step is not None:
            eff_started_ts = float(running_step.get("startedAt") or running_step.get("createdAt") or 0.0)
            running_since = float(running_step.get("runningSince") or 0.0)
            started_at = max(eff_started_ts, running_since) if running_since > 0 else eff_started_ts
        elif rt.ts_active_step_idx >= 0 and rt.ts_step_created_at > 0.0:
            started_at = rt.ts_step_created_at
        elif rt.ts_waiting_turn_since > 0.0:
            started_at = rt.ts_waiting_turn_since
        else:
            started_at = 0.0
        elapsed = max(0.0, round(now - started_at, 1)) if started_at > 0 else 0.0
    else:
        tool_name, elapsed = "", 0.0

    # Native retry from executionStatus takes precedence over online SQLite lookup
    native_retry_out: Optional[dict[str, Any]] = None
    if isinstance(rt.native_retry, dict) and not is_terminal_stop:
        nr_retry_at = float(rt.native_retry.get("retryAt") or 0.0)
        expired = nr_retry_at > 0.0 and not is_loop_running and (now > nr_retry_at + 120.0)
        if not expired:
            rem_sec = round(max(0.0, nr_retry_at - now), 1) if nr_retry_at > 0.0 else 0.0
            native_retry_out = {
                "attempt": int(rt.native_retry.get("attempt") or 1),
                "maxAttempts": int(rt.native_retry.get("maxAttempts") or 0),
                "retryAt": round(nr_retry_at, 3) if nr_retry_at > 0.0 else 0.0,
                "remainingSec": rem_sec,
                "isQuotaExhausted": bool(rt.native_retry.get("isQuotaExhausted", False)),
            }

    effective_running = bool(is_loop_running or is_waiting_approval)
    retry_alert: Optional[dict[str, Any]] = None
    err = rt.db_latest_error
    term_upper = (rt.latest_termination_reason or "").upper()
    is_normal_term = any(kw in term_upper for kw in NORMAL_TERM_KEYWORDS)
    is_user_canceled_status = raw_short in ("CANCELED", "CANCELLED")
    if (
        native_retry_out is None
        and isinstance(err, dict)
        and not bool(err.get("isServerRestart", False))
        and not is_user_canceled_status
        and (effective_running or not is_normal_term)
    ):
        raw_consec = err.get("consecutiveErrors")
        if raw_consec is None or int(raw_consec or 0) > 0:
            err_idx = int(err.get("stepIndex", -1))
            has_recovered = False
            if rt.ts_active_step_idx > err_idx and (
                rt.ts_est_output_tokens > 0 or rt.ts_phase in ("thinking", "generating", "tool_calls")
            ):
                has_recovered = True
            if not has_recovered:
                for k, v in rt.steps_by_idx.items():
                    if k <= err_idx or not isinstance(v, dict):
                        continue
                    vstype = str(v.get("type") or "").upper()
                    vstat = str(v.get("status") or "").upper()
                    if "ERROR" in vstype or vstat in ("ERROR", "FAILED", "CANCELED", "CANCELLED", "ABORTED"):
                        continue
                    if vstype == "CORTEX_STEP_TYPE_PLANNER_RESPONSE":
                        if vstat in ("RUNNING", "GENERATING", "DONE") or bool(v.get("hasContent")):
                            has_recovered = True
                            break
                    elif vstype not in (
                        "CORTEX_STEP_TYPE_USER_INPUT",
                        "CORTEX_STEP_TYPE_CHECKPOINT",
                        "CORTEX_STEP_TYPE_CONVERSATION_HISTORY",
                        "CORTEX_STEP_TYPE_EPHEMERAL_MESSAGE",
                    ):
                        if v.get("toolName") or vstat in ("RUNNING", "GENERATING", "WAITING", "DONE"):
                            has_recovered = True
                            break
            if not has_recovered and rt.db_recent_steps:
                for d in rt.db_recent_steps:
                    d_idx = int(d["idx"])
                    if d_idx <= err_idx:
                        continue
                    d_type = int(d.get("stepTypeInt") or 0)
                    d_stat = int(d.get("statusInt") or 0)
                    if d_type == 15 and d_stat in (2, 3):
                        has_recovered = True
                        break
                    if d_type not in (14, 17) and d_stat in (2, 3) and bool(d.get("toolName")):
                        has_recovered = True
                        break
            if err_idx > rt.last_user_input_idx and not has_recovered:
                origin_turn = (
                    int(err["originTurnIdx"])
                    if err.get("originTurnIdx") is not None
                    else max(rt.last_user_input_idx, turn_floor_idx)
                )
                consec_val = int(raw_consec) if raw_consec is not None else 1
                err_msg = str(err.get("message") or "")
                retry_alert = {
                    **err,
                    "active": True,
                    "attempt": int(err.get("attempt") or 0),
                    "consecutiveErrors": consec_val,
                    "originTurnIdx": origin_turn,
                    "isTimeout": bool(err.get("isTimeout", False)),
                    "isServerRestart": False,
                    "isInterrupted": bool(err.get("isInterrupted", False)),
                    "isQuotaExhausted": bool(err.get("isQuotaExhausted", False)) or is_quota_exhausted_text(err_msg),
                    "ageSec": max(0.0, round(now - float(err.get("timestamp") or now), 1)),
                    "message": err_msg,
                }

    is_stalled = bool(
        not is_waiting_approval
        and native_retry_out is None
        and is_running_tool
        and stall_sec > 0
        and elapsed >= stall_sec
        and not is_intentional_wait_step(fg_raw_tool, fg_step_type)
    )
    fg_run_idx = int(running_step["idx"]) if is_running_tool and running_step is not None else -1
    if is_stalled and fg_run_idx >= 0 and running_step is not None:
        step_log_uri = str(
            running_step.get("logUri") or (rt.steps_by_idx.get(fg_run_idx) or {}).get("logUri") or ""
        ).strip()
        if normalize_tool_key(fg_raw_tool) == "run_command" or normalize_tool_key(fg_step_type) == "run_command" or step_log_uri:
            if log_fresh_map is not None and (rt.cid, fg_run_idx) in log_fresh_map:
                fg_log_fresh = log_fresh_map[(rt.cid, fg_run_idx)]
            else:
                fg_log_fresh = log_fresh_fn(rt.cid, fg_run_idx, step_log_uri, now, 30.0)
            if fg_log_fresh:
                is_stalled = False

    # Distinguish long silent thinking / TTFT wait from true planner stalls
    if (
        not is_stalled
        and not is_waiting_approval
        and not is_running_tool
        and native_retry_out is None
        and retry_alert is None
        and stall_sec > 0
        and rt.ts_active_step_idx >= 0
    ):
        planner_stall_limit = max(int(stall_sec) * 3, 300)
        p_ref = rt.ts_last_growth_at or rt.ts_step_created_at or 0.0
        if p_ref > 0.0 and (now - p_ref) >= planner_stall_limit:
            is_stalled = True

    raw_bg_script = find_active_bg_script_locked(rt, exclude_step_idx=fg_run_idx)
    bg_script: Optional[dict[str, Any]] = None
    bg_is_stalled = False
    if isinstance(raw_bg_script, dict):
        bg_script = dict(raw_bg_script)
        bg_start = float(bg_script.get("startedAt") or 0.0)
        bg_idx = int(bg_script.get("stepIndex", -1))
        bg_elapsed = max(0.0, round(now - bg_start, 1)) if bg_start > 0.0 else 0.0
        bg_script["elapsedSec"] = bg_elapsed
        bg_script["isStalled"] = False
        bg_stall_threshold = max(int(stall_sec) * 2, int(TUNABLES.BG_SCRIPT_STALL_SILENCE_SEC)) if stall_sec > 0 else 0
        if (
            not effective_running
            and not retry_alert
            and native_retry_out is None
            and bg_script.get("kind") == "command"
            and bg_stall_threshold > 0
            and bg_start > 0.0
            and (now - bg_start) >= bg_stall_threshold
        ):
            bg_log_uri = str(bg_script.get("logUri") or "")
            if log_fresh_map is not None and (rt.cid, bg_idx) in log_fresh_map:
                bg_log_fresh = log_fresh_map[(rt.cid, bg_idx)]
            elif bg_idx >= 0 or bg_log_uri:
                bg_log_fresh = log_fresh_fn(rt.cid, bg_idx, bg_log_uri, now, float(bg_stall_threshold))
            else:
                bg_log_fresh = False
            if not bg_log_fresh:
                bg_is_stalled = True
                bg_script["isStalled"] = True
                is_stalled = True
                tool_name = f"{bg_script.get('toolName') or 'run_command'} (后台)"
                elapsed = bg_elapsed
                if bg_idx >= 0:
                    step_idx = bg_idx

    is_term_quota = (not is_normal_term) and is_quota_exhausted_text(term_upper)
    if native_retry_out is not None:
        att = native_retry_out["attempt"]
        max_att = native_retry_out["maxAttempts"]
        hb_state = "retrying"
        if native_retry_out.get("isQuotaExhausted"):
            hb_label = f"配额受限重试 {att}/{max_att}" if max_att > 0 else f"配额受限重试 #{att}"
        else:
            hb_label = f"重试中 {att}/{max_att}" if max_att > 0 else f"重试中 #{att}"
    elif retry_alert and not effective_running:
        if retry_alert.get("isQuotaExhausted"):
            hb_state, hb_label = "quota_exhausted", "配额耗尽"
        elif retry_alert.get("isTimeout"):
            hb_state, hb_label = "interrupted", "超时中断"
        elif retry_alert.get("isInterrupted"):
            hb_state, hb_label = "interrupted", "断流待续"
        else:
            hb_state, hb_label = "error", "执行异常"
    elif is_term_quota and not effective_running and not is_user_canceled_status:
        hb_state, hb_label = "quota_exhausted", "配额耗尽"
    elif retry_alert:
        hb_state, hb_label = "retrying", ("配额受限重试" if retry_alert.get("isQuotaExhausted") else "重试告警")
    elif is_waiting_approval:
        hb_state, hb_label = "waiting_approval", "等待审批"
    elif is_stalled:
        hb_state, hb_label = "stalled", ("后台超时" if bg_is_stalled else "响应超时")
    elif is_loop_running:
        hb_state, hb_label = "running", "运行中"
    else:
        hb_state, hb_label = "idle", "空闲"

    hb_out: dict[str, Any] = {
        "state": hb_state,
        "stateLabel": hb_label,
        "isRunning": effective_running,
        "rootIsRunning": effective_running,
        "isWaitingApproval": bool(is_waiting_approval),
        "isStalled": is_stalled,
        "stepIndex": step_idx,
        "runningStepIndex": fg_run_idx,
        "toolName": tool_name,
        "elapsedSec": elapsed,
        "retryAlert": retry_alert,
        "nativeRetry": native_retry_out,
    }
    if bg_script is not None:
        hb_out["bgScript"] = bg_script
    return hb_out


def apply_agent_state_update(
    engine: Any,
    cid: str,
    upd: dict[str, Any],
    is_initial_snapshot: Optional[bool] = None,
    now_override: Optional[float] = None,
    from_live_stream: bool = True,
) -> None:
    """Apply an AgentStateUpdate frame (snapshot or incremental) to ConversationRuntime."""
    engine._schema_canary.observe_agent_update(upd)
    now = float(now_override) if now_override is not None else time.time()
    should_persist = False

    with engine._lock:
        rt = engine._get_or_create_runtime(cid)
        pre_rev_sig = (
            rt.raw_status,
            rt.raw_executor_loop_status,
            bool(rt.native_retry),
            int((rt.native_retry or {}).get("attempt", 0)),
            rt.tokens_used,
            rt.max_tokens,
            rt.compaction_count,
            rt.estimated_after_compaction,
            rt.model_label,
            rt.routed_model_label,
            rt.last_step_index,
            rt.total_steps,
            len(rt.bg_tasks_by_idx),
            len(rt.usage_by_gm),
            rt.last_turn_usage,
            rt.cache_miss_streak,
            rt.last_turn_cache_exempt,
            rt.ts_active_step_idx,
            rt.ts_phase,
            rt.has_error_step_hint,
            rt.latest_termination_reason,
            sum(1 for st in rt.steps_by_idx.values() if st.get("status") == "WAITING"),
            len(rt.raw_groups),
            int((rt.ts_last_completed or {}).get("stepIndex", -1)),
            int((rt.ts_last_completed or {}).get("outputTokens", 0)),
            rt.last_tool_batch_serial,
        )
        was_loop_active = (
            short_run_status(rt.raw_status) == "RUNNING"
            or short_run_status(rt.raw_executor_loop_status) == "RUNNING"
            or rt.ts_active_step_idx >= 0
        )
        if from_live_stream:
            rt.stream_connected = True
        rt.last_stream_frame_at = now
        is_initial = (not rt.stream_initial_seen) if is_initial_snapshot is None else bool(is_initial_snapshot)
        if from_live_stream:
            rt.stream_initial_seen = True

        if upd.get("status"):
            rt.raw_status = str(upd["status"])
        if upd.get("executorLoopStatus"):
            rt.raw_executor_loop_status = str(upd["executorLoopStatus"])

        has_exec_status_field = "executionStatus" in upd
        if has_exec_status_field:
            rt.native_retry = parse_execution_status_retry(upd)

        if isinstance(ci := upd.get("compactionInfo"), dict) and isinstance(
            indices := ci.get("compactedAtStepIndices"), list
        ):
            clean_comp = [int(x) for x in indices if isinstance(x, int) and not isinstance(x, bool)]
            new_comp = len(clean_comp)
            if not is_initial and new_comp > rt.compaction_count:
                rt.cache_exempt_next_turn = True
            rt.compaction_count = new_comp
            rt.compacted_step_indices = clean_comp
        elif is_initial and "compactionInfo" not in upd:
            rt.compaction_count = 0
            rt.compacted_step_indices = []

        had_exec_plan_model = False
        if isinstance(exec_meta := extract_latest_executor_metadata(upd), dict):
            if isinstance(exec_meta.get("terminationReason"), str) and exec_meta["terminationReason"].strip():
                rt.latest_termination_reason = exec_meta["terminationReason"].strip()
            override_pc = (
                exec_meta.get("requestOverrideConfig", {}).get("plannerConfig", {})
                if isinstance(exec_meta.get("requestOverrideConfig"), dict)
                else {}
            )
            base_pc = (
                exec_meta.get("cascadeConfig", {}).get("plannerConfig", {})
                if isinstance(exec_meta.get("cascadeConfig"), dict)
                else {}
            )
            req_ov_m = override_pc.get("requestedModel") if isinstance(override_pc.get("requestedModel"), dict) else {}
            req_bs_m = base_pc.get("requestedModel") if isinstance(base_pc.get("requestedModel"), dict) else {}
            plan_model = str(
                override_pc.get("planModel")
                or req_ov_m.get("model")
                or base_pc.get("planModel")
                or req_bs_m.get("model")
                or ""
            ).strip()
            m_name = str(base_pc.get("modelName") or "").strip()
            if plan_model:
                had_exec_plan_model = True
                engine._set_runtime_model_id_locked(rt, plan_model)
            if m_name:
                rt.model_name = m_name
                engine._seed_runtime_cal_from_model_locked(rt)
            if not rt.max_tokens_exact and (plan_model or m_name):
                rt.max_tokens = engine._resolve_model_max_tokens_locked(plan_model, m_name)

        cwu_reported_max = 0
        cwu = upd.get("contextWindowUsage")
        if isinstance(cwu, dict) and (
            cwu.get("estimatedTokensUsed") is not None
            or cwu.get("maxContextTokens") is not None
            or "estimatedAfterCompaction" in cwu
            or "tokenGroups" in cwu
        ):
            if cwu.get("estimatedTokensUsed") is not None:
                rt.tokens_used = max(0, to_int_safe(cwu.get("estimatedTokensUsed")))
            if (raw_cwu_max := int(cwu.get("maxContextTokens") or 0)) > 0:
                rt.max_tokens = raw_cwu_max
                rt.max_tokens_exact = True
                cwu_reported_max = raw_cwu_max
            elif rt.max_tokens <= 0:
                rt.max_tokens = engine._resolve_model_max_tokens_locked(rt.model_id, rt.model_name, rt.model_label)
            if "lastStepIndex" in cwu:
                rt.last_step_index = int(cwu.get("lastStepIndex") or 0)
            if "estimatedAfterCompaction" in cwu:
                rt.estimated_after_compaction = bool(cwu.get("estimatedAfterCompaction"))
            elif cwu.get("estimatedTokensUsed") is not None:
                rt.estimated_after_compaction = False
            if isinstance(raw_groups := cwu.get("tokenGroups"), list):
                sys_tok = ext_tok = tools_tok = chat_tok = 0
                raw_agg: dict[tuple[str, str], int] = {}
                raw_order: list[tuple[str, str]] = []
                for g in raw_groups:
                    if not isinstance(g, dict):
                        continue
                    g_name = str(g.get("name") or "").strip()
                    g_name_low = g_name.lower()
                    g_type = str(g.get("type") or "").upper()
                    g_num = max(0, to_int_safe(g.get("numTokens")))
                    if g_num <= 0:
                        continue
                    if "SYSTEM_PROMPT" in g_type or g_name_low == "system prompt":
                        sys_tok += g_num
                        g_cat, g_lbl = "sys", (g_name or "System Prompt")
                    elif "TOOLS" in g_type or g_name_low in ("tools", "mcp tools"):
                        tools_tok += g_num
                        g_cat = "tools"
                        g_lbl = g_name or ("MCP Tools" if "MCP" in g_type else "Tools")
                    elif "CHAT" in g_type or g_name_low == "chat messages":
                        chat_tok += g_num
                        g_cat, g_lbl = "chat", (g_name or "Chat Messages")
                    else:
                        ext_tok += g_num
                        g_cat = "ext"
                        g_lbl = (
                            g_name or strip_token_type_prefix(g_type).replace("_", " ").strip().title() or "Extensions"
                        )
                    rk = (g_lbl[:32], g_cat)
                    if rk not in raw_agg:
                        raw_order.append(rk)
                        raw_agg[rk] = g_num
                    else:
                        raw_agg[rk] += g_num
                rt.groups = {"systemPrompt": sys_tok, "extensions": ext_tok, "tools": tools_tok, "chatMessages": chat_tok}
                rt.raw_groups = [{"name": n, "cat": c, "tokens": raw_agg[(n, c)]} for n, c in raw_order[:16]]
                cwu_children = extract_top_children_from_groups(raw_groups, limit=6, fallback_non_chat_groups=False)
                if cwu_children:
                    rt.context_top_children = cwu_children
                    rt.context_top_children_from_breakdown = True
                elif not rt.context_top_children_from_breakdown:
                    fallback_top = extract_top_children_from_groups(raw_groups, limit=6, fallback_non_chat_groups=True)
                    if fallback_top:
                        rt.context_top_children = fallback_top

        if "backgroundTasksUpdate" in upd:
            prev_bg_indices = collect_bg_step_indices_locked(rt)
            bg_upd = upd.get("backgroundTasksUpdate")
            if not isinstance(bg_upd, dict):
                rt.bg_tasks_by_idx.clear()
            else:
                raw_bg_indices = bg_upd.get("indices") or []
                raw_bg_tasks = bg_upd.get("backgroundTasks") or []
                bg_len = int(bg_upd.get("totalLength", 0) or 0)
                if bg_len <= 0 and not raw_bg_tasks:
                    rt.bg_tasks_by_idx.clear()
                else:
                    eff_len = (
                        bg_len if bg_len > 0 else (max((i for i in raw_bg_indices if isinstance(i, int)), default=-1) + 1)
                    )
                    for i, task in zip(raw_bg_indices, raw_bg_tasks):
                        if isinstance(i, int) and isinstance(task, dict):
                            rt.bg_tasks_by_idx[i] = extract_bg_task_step_indices(i, task)
                    for old_bg_k in [k for k in rt.bg_tasks_by_idx if k >= eff_len]:
                        rt.bg_tasks_by_idx.pop(old_bg_k, None)
            new_bg_indices = collect_bg_step_indices_locked(rt)
            if (
                not is_initial
                and (new_bg_indices - prev_bg_indices)
                and rt.ts_active_step_idx < 0
                and not has_foreground_active_tool_locked(rt)
            ):
                rt.ts_waiting_turn_since = now
        elif is_initial:
            rt.bg_tasks_by_idx.clear()

        active_step_updated = False
        active_step_grew = False
        gm_by_step: dict[int, dict[str, Any]] = {}
        latest_gm: Optional[dict[str, Any]] = None
        latest_done_planner_idx = -1
        finalized_in_loop: set[int] = set()
        gm_mid_seen = False
        observed_resp_model = observed_resp_disp = last_step_resp_model = last_step_resp_disp = ""

        if isinstance(main_upd := upd.get("mainTrajectoryUpdate"), dict):
            steps_upd = main_upd.get("stepsUpdate") if isinstance(main_upd.get("stepsUpdate"), dict) else None
            min_gm_idx = 0
            if steps_upd is not None and is_initial:
                tot_hint = int(steps_upd.get("totalLength", 0) or 0)
                if tot_hint > 80:
                    min_gm_idx = max(0, tot_hint - 84)
            gm_by_step, latest_gm = parse_generator_metadatas_update(main_upd, min_step_idx=min_gm_idx)
            (
                usage_items,
                latest_u5,
                starts_from_zero,
                step_idx_pairs,
                gm_meta_by_key,
            ) = parse_generator_usage_items_with_steps(main_upd, is_initial=is_initial)

            if starts_from_zero:
                rt.usage_by_gm.clear()
                rt.folded_turn_count = 0
                rt.usage_step_to_idx.clear()
            for st_i, idx_key in step_idx_pairs:
                rt.usage_step_to_idx[st_i] = idx_key
                rt.usage_by_gm.pop(f"st:{st_i}", None)

            resolved_usage_items: list[tuple[str, tuple[int, int, int, int, int]]] = []
            resolved_gm_meta: dict[str, dict[str, Any]] = {}
            saw_new_live_turn = False
            for gm_key, u5 in usage_items:
                canon_key = gm_key
                if gm_key.startswith("st:"):
                    try:
                        st_num = int(gm_key[3:])
                        if (mapped_idx := rt.usage_step_to_idx.get(st_num)) is not None:
                            canon_key = mapped_idx
                    except ValueError:
                        pass
                if gm_key in gm_meta_by_key:
                    resolved_gm_meta[canon_key] = gm_meta_by_key[gm_key]
                if canon_key not in rt.usage_by_gm and not is_initial:
                    exempt_reason = False
                    if rt.cache_exempt_next_turn:
                        exempt_reason = True
                        rt.cache_exempt_next_turn = False
                    if rt.fork_parent_cid and not rt.fork_exempt_applied:
                        exempt_reason = True
                        rt.fork_exempt_applied = True
                    if rt.last_turn_at > 0.0:
                        ttl_sec = TUNABLES.IDLE_CACHE_EXEMPT_SEC
                        if engine._ls_start_ts > 0.0 and rt.last_turn_at < engine._ls_start_ts <= now:
                            exempt_reason = True
                        elif (now - rt.last_turn_at) >= ttl_sec:
                            exempt_reason = True
                    if exempt_reason:
                        rt.gm_exempt_cache_keys.add(canon_key)
                    rt.last_turn_at = now
                    saw_new_live_turn = True
                rt.usage_by_gm[canon_key] = u5
                resolved_usage_items.append((canon_key, u5))

            if latest_gm:
                if isinstance(gm_top := latest_gm.get("topChildren"), list) and gm_top:
                    rt.context_top_children = gm_top
                    rt.context_top_children_from_breakdown = True
                gm_mid = str(latest_gm.get("model") or "").strip()
                gm_resp = str(latest_gm.get("responseModel") or "").strip()
                gm_disp = str(latest_gm.get("modelDisplayName") or "").strip()
                if gm_mid:
                    gm_mid_seen = True
                if gm_resp:
                    observed_resp_model = gm_resp
                if gm_disp:
                    observed_resp_disp = gm_disp
                if gm_mid and (not is_initial or not rt.model_id):
                    engine._set_runtime_model_id_locked(rt, gm_mid)
                req_lbl_from_mid = engine._resolve_model_label(rt.model_id, "", "") if rt.model_id else ""
                is_routed_resp = bool(
                    req_lbl_from_mid
                    and not needs_model_label_refresh(req_lbl_from_mid)
                    and (gm_resp or gm_disp)
                    and engine._resolve_routed_model_label_locked(gm_resp, req_lbl_from_mid, gm_disp)
                )
                if gm_resp and not is_routed_resp and (not is_initial or not rt.model_name):
                    if not rt.model_id or rt.model_id.upper().startswith("MODEL_PLACEHOLDER_") or rt.model_id == gm_resp:
                        rt.model_name = gm_resp
                    engine._seed_runtime_cal_from_model_locked(rt)
                if gm_disp and not is_routed_resp and (not rt.model_id or not gm_mid or gm_mid == rt.model_id):
                    rt.model_display_name = gm_disp
                    engine._seed_runtime_cal_from_model_locked(rt)

            step_meta_map: dict[int, tuple[float, float, str]] = {}
            if steps_upd is not None:
                prev_steps_snap = dict(rt.steps_by_idx) if is_initial else None
                if is_initial:
                    rt.steps_by_idx.clear()
                    rt.evaluated_tool_batch_pidxs.clear()
                if "totalLength" in steps_upd:
                    total_len = max(0, int(steps_upd.get("totalLength") or 0))
                    rt.total_steps = total_len
                    rt.last_step_index = max(-1, total_len - 1) if is_initial else max(rt.last_step_index, total_len - 1)
                    for stale_k in [k for k in rt.steps_by_idx if k >= total_len]:
                        rt.steps_by_idx.pop(stale_k, None)
                elif (total_len := int(steps_upd.get("totalLength", rt.total_steps) or 0)) > 0:
                    rt.total_steps = total_len
                    rt.last_step_index = max(rt.last_step_index, total_len - 1)

                raw_indices = steps_upd.get("indices") or []
                raw_steps = steps_upd.get("steps") or []
                pair_len = min(len(raw_indices), len(raw_steps))
                full_cutoff_pos = 0
                if is_initial and pair_len > 80:
                    last_pr_pos = -1
                    for scan_p in range(pair_len - 1, -1, -1):
                        s_cand = raw_steps[scan_p]
                        if isinstance(s_cand, dict) and s_cand.get("type") == "CORTEX_STEP_TYPE_PLANNER_RESPONSE":
                            last_pr_pos = scan_p
                            break
                    full_cutoff_pos = min(pair_len - 80, last_pr_pos if last_pr_pos >= 0 else (pair_len - 80))

                last_hist_gen_model = ""
                for pos_i in range(pair_len):
                    idx, st = raw_indices[pos_i], raw_steps[pos_i]
                    if not isinstance(idx, int) or not isinstance(st, dict):
                        continue
                    meta_pre = st.get("metadata") if isinstance(st.get("metadata"), dict) else {}
                    if is_initial:
                        c_ts_pre = parse_iso_ts(str(meta_pre.get("createdAt") or meta_pre.get("startedAt") or ""))
                        d_ts_pre = parse_iso_ts(
                            str(meta_pre.get("completedAt") or meta_pre.get("finishedGeneratingAt") or "")
                        )
                        gm_pre = str(meta_pre.get("generatorModel") or "").strip()
                        if not gm_pre and isinstance(mu_pre := meta_pre.get("modelUsage"), dict):
                            gm_pre = str(mu_pre.get("model") or "").strip()
                        if c_ts_pre > 0.0 or d_ts_pre > 0.0 or gm_pre:
                            step_meta_map[idx] = (c_ts_pre, d_ts_pre or c_ts_pre, gm_pre)

                    if pos_i < full_cutoff_pos:
                        st_pre_short = short_run_status(str(st.get("status") or ""))
                        if st_pre_short != "RUNNING":
                            if st.get("type") == "CORTEX_STEP_TYPE_USER_INPUT":
                                s_st = str(st.get("status") or "")
                                if s_st not in (
                                    "CORTEX_STEP_STATUS_PENDING",
                                    "CORTEX_STEP_STATUS_QUEUED",
                                    "CORTEX_STEP_STATUS_WAITING",
                                ):
                                    rt.last_user_input_idx = max(rt.last_user_input_idx, idx)
                            continue

                    was_seen = idx in rt.ts_seen_step_indices
                    rt.ts_seen_step_indices.add(idx)

                    stype, sstatus = str(st.get("type") or ""), str(st.get("status") or "")
                    short_st = short_run_status(sstatus)
                    if short_st == "WAITING_FOR_USER":
                        short_st = "WAITING"
                    is_active_pr_step = stype == "CORTEX_STEP_TYPE_PLANNER_RESPONSE" and (
                        sstatus in ACTIVE_PLANNER_STEP_STATUSES or short_st in ACTIVE_PLANNER_STEP_STATUSES
                    )

                    meta = meta_pre
                    gen_model = str(meta.get("generatorModel") or "").strip()
                    step_mu = meta.get("modelUsage") if isinstance(meta.get("modelUsage"), dict) else {}
                    if not gen_model and step_mu:
                        gen_model = str(step_mu.get("model") or "").strip()
                    step_resp_m = str(step_mu.get("responseModel") or "").strip()
                    if not step_resp_m and (step_gm_r := gm_by_step.get(idx)):
                        step_resp_m = str(step_gm_r.get("responseModel") or "").strip()
                    if step_resp_m:
                        last_step_resp_model = step_resp_m
                    if gen_model:
                        if (not is_initial) or is_active_pr_step:
                            engine._set_runtime_model_id_locked(rt, gen_model)
                        else:
                            last_hist_gen_model = gen_model
                    if (step_gm := gm_by_step.get(idx)) and step_gm.get("modelDisplayName"):
                        s_gm_disp = str(step_gm["modelDisplayName"]).strip()
                        s_gm_resp = str(step_gm.get("responseModel") or "").strip()
                        if s_gm_disp:
                            last_step_resp_disp = s_gm_disp
                        s_req_lbl = engine._resolve_model_label(rt.model_id, "", "") if rt.model_id else ""
                        s_is_routed = bool(
                            s_req_lbl
                            and not needs_model_label_refresh(s_req_lbl)
                            and engine._resolve_routed_model_label_locked(s_gm_resp, s_req_lbl, s_gm_disp)
                        )
                        if not s_is_routed and (not rt.model_id or not step_gm.get("model") or step_gm["model"] == rt.model_id):
                            rt.model_display_name = s_gm_disp
                            engine._seed_runtime_cal_from_model_locked(rt)

                    tc = meta.get("toolCall") if isinstance(meta.get("toolCall"), dict) else {}
                    tool_name = str(tc.get("name") or "").strip()
                    if not tool_name:
                        if isinstance(st.get("runWorkflow"), dict):
                            tool_name = "run_workflow"
                        elif stype == "CORTEX_STEP_TYPE_RUN_COMMAND" or isinstance(st.get("runCommand"), dict):
                            tool_name = "run_command"
                        elif stype == "CORTEX_STEP_TYPE_WAIT":
                            tool_name = "wait"
                    is_daemon_step = bool(st.get("isDaemon")) or is_daemon_step_dict(st, tc)
                    sched_dur_sec = extract_schedule_duration_sec(st, tc)

                    if stype == "CORTEX_STEP_TYPE_USER_INPUT":
                        if sstatus not in (
                            "CORTEX_STEP_STATUS_PENDING",
                            "CORTEX_STEP_STATUS_QUEUED",
                            "CORTEX_STEP_STATUS_WAITING",
                        ):
                            if idx > rt.last_user_input_idx:
                                rt.last_user_input_idx = idx
                                rt.has_error_step_hint = False
                                rt.last_error_step_idx = -1
                            if not is_initial:
                                rt.ts_waiting_turn_since = now
                    elif stype != "CORTEX_STEP_TYPE_PLANNER_RESPONSE" and short_st == "DONE" and not is_initial:
                        rt.ts_waiting_turn_since = now

                    if ("ERROR" in stype or short_st in ("ERROR", "FAILED")) and idx >= rt.last_user_input_idx:
                        rt.has_error_step_hint = True
                        rt.last_error_step_idx = max(rt.last_error_step_idx, idx)
                    elif short_st == "DONE" and "ERROR" not in stype and rt.has_error_step_hint and idx > rt.last_error_step_idx:
                        rt.has_error_step_hint = False

                    created_ts = parse_iso_ts(str(meta.get("createdAt") or ""))
                    started_raw_ts = parse_iso_ts(str(meta.get("startedAt") or ""))
                    completed_ts = parse_iso_ts(str(meta.get("completedAt") or meta.get("finishedGeneratingAt") or ""))
                    eff_started_ts = (
                        (created_ts or started_raw_ts)
                        if stype == "CORTEX_STEP_TYPE_PLANNER_RESPONSE"
                        else (started_raw_ts or created_ts)
                    )
                    prev_step = prev_steps_snap.get(idx) if prev_steps_snap is not None else rt.steps_by_idx.get(idx)
                    prev_status = str(prev_step.get("status") or "") if isinstance(prev_step, dict) else ""
                    prev_running_since = float(prev_step.get("runningSince") or 0.0) if isinstance(prev_step, dict) else 0.0
                    prev_viewable_ts = float(prev_step.get("viewableAt") or 0.0) if isinstance(prev_step, dict) else 0.0
                    viewable_ts = parse_iso_ts(str(meta.get("viewableAt") or "")) or prev_viewable_ts
                    if short_st == "RUNNING":
                        if prev_status == "WAITING":
                            running_since = now
                        elif prev_status == "RUNNING" and prev_running_since > 0.0:
                            running_since = prev_running_since
                        elif is_initial and eff_started_ts > 0.0:
                            running_since = eff_started_ts
                        else:
                            running_since = now
                    else:
                        running_since = 0.0
                    step_log_uri = ""
                    if isinstance(td_st := st.get("taskDetails"), dict) and td_st.get("logUri"):
                        step_log_uri = str(td_st["logUri"]).strip()
                    elif isinstance(rc_st := st.get("runCommand"), dict) and rc_st.get("logUri"):
                        step_log_uri = str(rc_st["logUri"]).strip()
                    elif meta.get("logUri"):
                        step_log_uri = str(meta["logUri"]).strip()
                    rt.steps_by_idx[idx] = {
                        "idx": idx,
                        "type": stype,
                        "status": short_st,
                        "toolName": tool_name,
                        "isDaemon": is_daemon_step,
                        "durationSec": round(sched_dur_sec, 1) if sched_dur_sec > 0.0 else 0.0,
                        "createdAt": created_ts,
                        "rawStartedAt": started_raw_ts,
                        "startedAt": eff_started_ts,
                        "completedAt": completed_ts,
                        "viewableAt": viewable_ts,
                        "runningSince": running_since,
                        "logUri": step_log_uri,
                    }
                    if (
                        stype != "CORTEX_STEP_TYPE_PLANNER_RESPONSE"
                        and short_st in ("RUNNING", "WAITING", "PENDING")
                        and not is_daemon_step
                    ):
                        rt.ts_waiting_turn_since = 0.0

                    if stype == "CORTEX_STEP_TYPE_PLANNER_RESPONSE":
                        pr = st.get("plannerResponse") if isinstance(st.get("plannerResponse"), dict) else {}
                        think_str = str(pr.get("thinking") or "")
                        resp_str = str(pr.get("modifiedResponse") or pr.get("response") or "")
                        tc_str = extract_tool_calls_text(pr.get("toolCalls"))
                        has_thinking_done = bool(pr.get("thinkingDuration"))
                        rt.steps_by_idx[idx]["hasContent"] = bool(
                            think_str.strip() or resp_str.strip() or tc_str.strip()
                        )

                        if sstatus in ACTIVE_PLANNER_STEP_STATUSES or short_st in ACTIVE_PLANNER_STEP_STATUSES:
                            if idx >= rt.ts_active_step_idx:
                                if rt.ts_active_step_idx >= 0 and idx > rt.ts_active_step_idx and rt.ts_est_output_tokens > 0:
                                    engine._finalize_planner_step_locked(
                                        rt,
                                        idx=rt.ts_active_step_idx,
                                        st=None,
                                        gm_info=gm_by_step.get(rt.ts_active_step_idx),
                                        now=now,
                                        is_initial=is_initial,
                                    )
                                eff_cal_think, eff_cal_resp = engine._effective_tok_calibration_locked(rt)
                                grew = update_planner_step_live_locked(
                                    rt,
                                    eff_cal_think=eff_cal_think,
                                    eff_cal_resp=eff_cal_resp,
                                    idx=idx,
                                    think_str=think_str,
                                    resp_str=resp_str,
                                    tc_str=tc_str,
                                    created_ts=eff_started_ts,
                                    viewable_ts=viewable_ts,
                                    now=now,
                                    is_initial=is_initial,
                                    was_seen_before=was_seen,
                                    has_thinking_done=has_thinking_done,
                                )
                                active_step_updated = True
                                if grew:
                                    active_step_grew = True
                        else:
                            engine._finalize_planner_step_locked(
                                rt, idx=idx, st=st, gm_info=gm_by_step.get(idx), now=now, is_initial=is_initial
                            )
                            finalized_in_loop.add(idx)
                            latest_done_planner_idx = max(latest_done_planner_idx, idx)
                    elif rt.ts_active_step_idx >= 0 and idx > rt.ts_active_step_idx:
                        prev_active_idx = rt.ts_active_step_idx
                        if rt.ts_est_output_tokens > 0:
                            engine._finalize_planner_step_locked(
                                rt,
                                idx=prev_active_idx,
                                st=None,
                                gm_info=gm_by_step.get(prev_active_idx),
                                now=now,
                                is_initial=is_initial,
                            )
                            finalized_in_loop.add(prev_active_idx)
                            latest_done_planner_idx = max(latest_done_planner_idx, prev_active_idx)
                        else:
                            reset_active_token_speed_locked(rt)

                if is_initial and last_hist_gen_model and not had_exec_plan_model and not gm_mid_seen and not active_step_updated:
                    engine._set_runtime_model_id_locked(rt, last_hist_gen_model)
                if len(rt.steps_by_idx) > 80:
                    for old_k in sorted(rt.steps_by_idx.keys())[:-80]:
                        if rt.steps_by_idx[old_k].get("status") not in ("RUNNING", "WAITING"):
                            rt.steps_by_idx.pop(old_k, None)
                if len(rt.steps_by_idx) > 96:
                    for old_k in sorted(rt.steps_by_idx.keys())[:-96]:
                        rt.steps_by_idx.pop(old_k, None)
                if len(rt.ts_seen_step_indices) > 240:
                    rt.ts_seen_step_indices = set(sorted(rt.ts_seen_step_indices)[-160:])
                if len(rt.ts_calibrated_step_indices) > 240:
                    rt.ts_calibrated_step_indices = set(sorted(rt.ts_calibrated_step_indices)[-160:])
                if len(rt.ts_step_raw_chars_by_idx) > 40:
                    for old_k in sorted(rt.ts_step_raw_chars_by_idx.keys())[:-30]:
                        rt.ts_step_raw_chars_by_idx.pop(old_k, None)
                        rt.ts_step_peak_by_idx.pop(old_k, None)

            if is_initial and rt.usage_by_gm:
                reconstruct_initial_cache_exemptions(
                    rt,
                    gm_meta_by_key=resolved_gm_meta,
                    step_meta_map=step_meta_map,
                    compacted_indices=rt.compacted_step_indices,
                )
                if rt.last_turn_at <= 0.0 and rt.last_modified_at > 0.0:
                    rt.last_turn_at = rt.last_modified_at
            elif saw_new_live_turn and rt.last_turn_at <= 0.0:
                rt.last_turn_at = now
            if len(rt.gm_exempt_cache_keys) > 64:
                rt.gm_exempt_cache_keys = {k for k in rt.gm_exempt_cache_keys if k in rt.usage_by_gm}
            update_turn_usage_and_cache_streak_locked(rt, resolved_usage_items, latest_u5)

            if gm_by_step:
                for g_idx, g_info in sorted(gm_by_step.items()):
                    if g_idx in finalized_in_loop or g_info.get("tokens") is None:
                        continue
                    known_st = rt.steps_by_idx.get(g_idx)
                    if known_st is not None and known_st.get("type") != "CORTEX_STEP_TYPE_PLANNER_RESPONSE":
                        continue
                    if g_idx == rt.ts_active_step_idx and active_step_updated:
                        continue
                    if g_idx >= int((rt.ts_last_completed or {}).get("stepIndex", -1)):
                        engine._finalize_planner_step_locked(
                            rt, idx=g_idx, st=None, gm_info=g_info, now=now, is_initial=is_initial
                        )
            elif latest_gm is not None and latest_gm.get("tokens") is not None:
                fallback_idx = (
                    latest_done_planner_idx
                    if latest_done_planner_idx >= 0
                    else int((rt.ts_last_completed or {}).get("stepIndex", -1))
                )
                if fallback_idx >= 0 and fallback_idx != rt.ts_active_step_idx:
                    engine._finalize_planner_step_locked(
                        rt, idx=fallback_idx, st=None, gm_info=latest_gm, now=now, is_initial=is_initial
                    )

        explicit_stop = bool(upd.get("fullyIdle", False)) or (
            "status" in upd
            and short_run_status(str(upd["status"])) in ("IDLE", "CANCELED", "CANCELLED", "ABORTED", "ERROR", "FAILED")
            and (
                "executorLoopStatus" not in upd
                or short_run_status(str(upd["executorLoopStatus"])) not in ACTIVE_ROOT_STATUSES
            )
        )
        if rt.ts_active_step_idx >= 0 and explicit_stop and not active_step_updated:
            if rt.ts_est_output_tokens > 0:
                engine._finalize_planner_step_locked(
                    rt,
                    idx=rt.ts_active_step_idx,
                    st=None,
                    gm_info=gm_by_step.get(rt.ts_active_step_idx),
                    now=now,
                    is_initial=is_initial,
                )
            else:
                reset_active_token_speed_locked(rt)
        if explicit_stop and not active_step_updated:
            rt.raw_executor_loop_status = ""
            if bool(upd.get("fullyIdle", False)) and "status" not in upd:
                rt.raw_status = "CASCADE_RUN_STATUS_IDLE"
            rt.ts_waiting_turn_since = 0.0
            if not has_exec_status_field:
                rt.native_retry = None
        elif not has_exec_status_field and (active_step_grew or finalized_in_loop):
            rt.native_retry = None

        if isinstance(main_upd, dict) and (main_upd.get("stepsUpdate") is not None or explicit_stop):
            is_conv_idle = explicit_stop or (
                short_run_status(rt.raw_status) not in ACTIVE_ROOT_STATUSES
                and short_run_status(rt.raw_executor_loop_status) not in ACTIVE_ROOT_STATUSES
                and rt.ts_active_step_idx < 0
            )
            evaluate_completed_tool_batches_locked(
                rt,
                collect_bg_step_indices_locked(rt),
                conversation_idle=is_conv_idle,
            )

        if is_initial:
            rt.usage_hydrated = True
        if rt.usage_hydrated and rt.total_steps > 0:
            rt.snapshot_probed_steps = max(rt.snapshot_probed_steps, rt.total_steps)
        if rt.usage_by_gm:
            root_cid = engine._resolve_child_root_locked(cid)
            if root_cid and root_cid not in engine._removed_cids:
                summary_6 = sum_usage_by_gm(rt.usage_by_gm, folded_turn_count=rt.folded_turn_count)
                root_rt = engine._get_or_create_runtime(root_cid)
                if root_rt.archived_children_usage.get(cid) != summary_6:
                    root_rt.archived_children_usage[cid] = summary_6
                    root_rt.dirty_state = True

        rt.model_label = engine._resolve_model_label(rt.model_id, rt.model_name, rt.model_display_name)
        eff_resp_model = observed_resp_model or last_step_resp_model
        eff_resp_disp = observed_resp_disp or last_step_resp_disp
        if eff_resp_model or eff_resp_disp:
            rt.routed_model_label = engine._resolve_routed_model_label_locked(
                eff_resp_model, rt.model_label, eff_resp_disp
            )
        elif latest_gm is not None and gm_mid_seen:
            rt.routed_model_label = ""
        if cwu_reported_max > 0:
            engine._record_model_max_tokens_locked(cwu_reported_max, rt.model_id, rt.model_name, rt.model_label)
        elif not rt.max_tokens_exact and (rt.model_id or rt.model_name or rt.model_label):
            rt.max_tokens = engine._resolve_model_max_tokens_locked(rt.model_id, rt.model_name, rt.model_label)

        post_rev_sig = (
            rt.raw_status,
            rt.raw_executor_loop_status,
            bool(rt.native_retry),
            int((rt.native_retry or {}).get("attempt", 0)),
            rt.tokens_used,
            rt.max_tokens,
            rt.compaction_count,
            rt.estimated_after_compaction,
            rt.model_label,
            rt.routed_model_label,
            rt.last_step_index,
            rt.total_steps,
            len(rt.bg_tasks_by_idx),
            len(rt.usage_by_gm),
            rt.last_turn_usage,
            rt.cache_miss_streak,
            rt.last_turn_cache_exempt,
            rt.ts_active_step_idx,
            rt.ts_phase,
            rt.has_error_step_hint,
            rt.latest_termination_reason,
            sum(1 for st in rt.steps_by_idx.values() if st.get("status") == "WAITING"),
            len(rt.raw_groups),
            int((rt.ts_last_completed or {}).get("stepIndex", -1)),
            int((rt.ts_last_completed or {}).get("outputTokens", 0)),
            rt.last_tool_batch_serial,
        )
        structural_changed = (post_rev_sig != pre_rev_sig) or is_initial
        if structural_changed:
            rt.dirty_state = True
            engine._last_stream_rev_bump_at = time.monotonic()
            engine._bump_rev_locked()
        elif active_step_updated:
            rt.dirty_state = True
            now_m = time.monotonic()
            if (now_m - engine._last_stream_rev_bump_at) >= 0.25:
                engine._last_stream_rev_bump_at = now_m
                engine._bump_rev_locked()

        if not engine._is_subagent_cid(cid) and from_live_stream:
            if was_loop_active and explicit_stop and not active_step_updated:
                should_persist = True
            elif is_initial and rt.last_state_persist_at <= 0.0 and not rt.disk_hydrated and rt.tokens_used > 0:
                should_persist = True
        should_persist_cal = engine._model_cal_dirty
        should_persist_limits = getattr(engine, "_model_limits_dirty", False)

    if should_persist:
        engine._persist_runtime_state(cid)
    if should_persist_cal:
        engine._persist_model_calibrations(force=False)
    if should_persist_limits:
        engine._persist_model_context_limits(force=False)
