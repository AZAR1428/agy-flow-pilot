#!/usr/bin/env python3
"""Deterministic replay & unit verification harness for Flow Pilot v4.1.4.

Zero third-party dependencies. Run via:
    python -S -B tests/replay_fixture.py
"""

from __future__ import annotations

import copy
import json
import os
import pathlib
from pathlib import Path
import sys
import tempfile
import time

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
PILOT_DIR = REPO_ROOT / "sidecars" / "pilot"
if str(PILOT_DIR) not in sys.path:
    sys.path.insert(0, str(PILOT_DIR))

FIXTURE_PATH = REPO_ROOT / "tests" / "fixtures" / "replay_cases.json"


def _load_fixtures() -> dict:
    return json.loads(FIXTURE_PATH.read_text("utf-8"))


def test_version_single_source() -> None:
    ver_file = (REPO_ROOT / "VERSION").read_text("utf-8").strip()
    manifest = json.loads((REPO_ROOT / "plugin.json").read_text("utf-8"))
    assert ver_file == "4.1.4", f"Unexpected VERSION: {ver_file!r}"
    assert manifest.get("version") == ver_file, (
        f"plugin.json version {manifest.get('version')!r} != VERSION {ver_file!r}"
    )


def test_cold_start_backoff(cases: dict) -> None:
    from engine import FlowPilotEngine

    cfg = cases["cold_start_backoff"]
    with tempfile.TemporaryDirectory() as td:
        old_pd = os.environ.get("PLUGIN_DATA")
        old_ls = os.environ.get("ANTIGRAVITY_LS_ADDRESS")
        os.environ["PLUGIN_DATA"] = td
        os.environ["ANTIGRAVITY_LS_ADDRESS"] = "127.0.0.1:1"
        try:
            eng = FlowPilotEngine()
            call_times: list[float] = []

            def fake_rpc(method: str, body: dict, timeout: float = 2.0, allow_retry: bool = True) -> dict:
                if method == "GetAllCascadeTrajectories":
                    call_times.append(eng._test_clock)
                    raise RuntimeError("ls_booting")
                return {}

            eng.rpc_call = fake_rpc  # type: ignore[method-assign]
            # Simulate rapid caller loop over 52s (10 calls/sec) while LS fails during cold start
            t = 1000.0
            for _ in range(520):
                eng._test_clock = t
                eng._sync_trajectories(force=False, reason="poll", now_override=t)
                t += 0.1

            assert len(call_times) <= cfg["max_allowed_calls"], (
                f"Cold-start RPC storm not throttled: {len(call_times)} calls in 52s (max {cfg['max_allowed_calls']})"
            )
            assert len(call_times) >= 4, f"Expected at least 4 backoff attempts, got {len(call_times)}"
            # Check spacing grows cleanly with exponential backoff
            gaps = [round(call_times[i] - call_times[i - 1], 2) for i in range(1, min(5, len(call_times)))]
            assert gaps[0] >= 0.45 and gaps[1] >= 0.95 and gaps[2] >= 1.95, (
                f"Expected exponential backoff gaps, got {gaps}"
            )
        finally:
            if old_pd is None:
                os.environ.pop("PLUGIN_DATA", None)
            else:
                os.environ["PLUGIN_DATA"] = old_pd
            if old_ls is None:
                os.environ.pop("ANTIGRAVITY_LS_ADDRESS", None)
            else:
                os.environ["ANTIGRAVITY_LS_ADDRESS"] = old_ls


def test_cache_exemption_accuracy(cases: dict) -> None:
    from engine import FlowPilotEngine

    cset = cases["cache_exempt_ttl_and_history"]
    with tempfile.TemporaryDirectory() as td:
        old_pd = os.environ.get("PLUGIN_DATA")
        os.environ["PLUGIN_DATA"] = td
        try:
            eng = FlowPilotEngine()

            # 1) >300s idle gap on initial snapshot -> EXEMPT (no false cache cliff!)
            upd_ttl = cset["initial_snapshot_ttl_expired"]
            eng._apply_agent_state_update(upd_ttl["conversationId"], upd_ttl, is_initial_snapshot=True, now_override=1797000000.0)
            rt_ttl = eng._runtimes[upd_ttl["conversationId"]]
            assert rt_ttl.last_turn_cache_exempt is True, "TTL-expired turn (>300s) must be cache-exempt on initial load"
            assert rt_ttl.cache_miss_streak == 0, f"Expected 0 streak on TTL expiry, got {rt_ttl.cache_miss_streak}"

            # 2) <300s active same-model turn with <10% cache hit -> REAL cache cliff!
            upd_cliff = cset["initial_snapshot_active_true_cliff"]
            eng._apply_agent_state_update(upd_cliff["conversationId"], upd_cliff, is_initial_snapshot=True, now_override=1797000000.0)
            rt_cliff = eng._runtimes[upd_cliff["conversationId"]]
            assert rt_cliff.last_turn_cache_exempt is False, "Active same-model drop must NOT be exempt"
            assert rt_cliff.cache_miss_streak >= 1, f"Expected cache_miss_streak >= 1, got {rt_cliff.cache_miss_streak}"

            # 3) <300s model switch turn -> EXEMPT!
            upd_sw = cset["initial_snapshot_model_switch"]
            eng._apply_agent_state_update(upd_sw["conversationId"], upd_sw, is_initial_snapshot=True, now_override=1797000000.0)
            rt_sw = eng._runtimes[upd_sw["conversationId"]]
            assert rt_sw.last_turn_cache_exempt is True, "Model switch turn must be cache-exempt on initial load"
            assert rt_sw.cache_miss_streak == 0, f"Expected 0 streak on model switch, got {rt_sw.cache_miss_streak}"
        finally:
            if old_pd is None:
                os.environ.pop("PLUGIN_DATA", None)
            else:
                os.environ["PLUGIN_DATA"] = old_pd


def test_long_think_and_overthinking(cases: dict) -> None:
    from backend.proto_utils import build_root_token_usage, build_subagent_token_usage, humanize_context_driver
    from engine import FlowPilotEngine

    cset = cases["long_think_and_overthinking"]
    with tempfile.TemporaryDirectory() as td:
        old_pd = os.environ.get("PLUGIN_DATA")
        os.environ["PLUGIN_DATA"] = td
        try:
            eng = FlowPilotEngine()
            cid = cset["streaming_thinking_frame"]["conversationId"]
            t0 = 1796900405.0
            eng._apply_agent_state_update(cid, cset["streaming_thinking_frame"], is_initial_snapshot=False, now_override=t0)
            rt = eng._runtimes[cid]

            # 30s of silent thinking must NOT be zeroed out as idle/dead; should flag isSilentThinking
            ts_silent = eng._compute_token_speed_locked(rt, t0 + 30.0)
            assert ts_silent["active"] is True, f"Long silent thinking should stay active, got {ts_silent}"
            assert ts_silent["phase"] == "thinking", f"Expected phase=thinking, got {ts_silent['phase']}"
            assert ts_silent.get("isSilentThinking") is True, f"Expected isSilentThinking=True at 30s silence, got {ts_silent}"
            assert ts_silent.get("thinkingElapsedSec", 0.0) >= 25.0, f"Expected thinkingElapsedSec >= 25s, got {ts_silent}"

            # Now complete turn with 4400 / 5000 = 88% thinking output tokens -> overthinking triggered!
            eng._apply_agent_state_update(cid, cset["completed_overthinking_frame"], is_initial_snapshot=False, now_override=t0 + 95.0)
            usage = build_root_token_usage(
                rt.usage_by_gm,
                rt.last_turn_usage,
                {},
                cache_miss_streak=rt.cache_miss_streak,
                folded_turn_count=rt.folded_turn_count,
                last_turn_cache_exempt=rt.last_turn_cache_exempt,
            )
            assert usage["lastTurnThinkingTokens"] == 4400, f"Wrong lastTurnThinkingTokens: {usage}"
            assert usage["lastTurnOutputTokens"] == 5000, f"Wrong lastTurnOutputTokens: {usage}"
            assert usage["lastTurnThinkingShare"] >= 87.9, f"Wrong lastTurnThinkingShare: {usage}"
            assert usage["isOverthinking"] is True, f"Expected isOverthinking=True, got {usage}"

            # Subagent token usage must preserve thinkingTokens (fixed 5-tuple: in, cache, out, think, resp)
            sub_u = build_subagent_token_usage({"idx:0": (10000, 8000, 2000, 1500, 500)})
            assert sub_u["outputTokens"] == 2000 and sub_u["thinkingTokens"] == 1500, (
                f"Subagent 5-tuple unpack failed: {sub_u}"
            )
            # Regression: think > out must NEVER swap output/thinking fields
            sub_u_think = build_subagent_token_usage({"idx:1": (10000, 8000, 1200, 2500, 1200)})
            assert sub_u_think["outputTokens"] == 1200 and sub_u_think["thinkingTokens"] == 2500, (
                f"Subagent think > out regression: {sub_u_think}"
            )

            # Context driver humanizer translates '2706: GENERIC'
            lbl = humanize_context_driver("Tools", "2706: GENERIC")
            assert "GENERIC" not in lbl and len(lbl) > 0, f"Failed to humanize GENERIC label: {lbl!r}"
        finally:
            if old_pd is None:
                os.environ.pop("PLUGIN_DATA", None)
            else:
                os.environ["PLUGIN_DATA"] = old_pd


def test_native_execution_status_and_canary(cases: dict) -> None:
    from backend.schema_canary import SchemaCanary
    from engine import FlowPilotEngine

    upd = cases["native_execution_status_retry"]
    distilled = FlowPilotEngine._distill_large_update_dict(upd, is_initial_snapshot=False)
    assert "executionStatus" in distilled, "executionStatus must survive distillation whitelist"

    with tempfile.TemporaryDirectory() as td:
        old_pd = os.environ.get("PLUGIN_DATA")
        os.environ["PLUGIN_DATA"] = td
        try:
            eng = FlowPilotEngine()
            cid = upd["conversationId"]
            t_now = 1796904010.0  # 2026-12-10T12:00:10Z (15s before retryAt)
            eng._apply_agent_state_update(cid, upd, is_initial_snapshot=False, now_override=t_now)
            rt = eng._runtimes[cid]
            hb = eng._compute_heartbeat_locked(rt, t_now, stall_sec=90)
            nr = hb.get("nativeRetry")
            assert isinstance(nr, dict) and nr.get("attempt") == 2 and nr.get("maxAttempts") == 5, (
                f"Expected nativeRetry attempt 2/5, got {hb}"
            )
            assert hb["state"] == "retrying", f"Expected state=retrying when nativeRetry active, got {hb}"

            # Schema canary detects unknown fields/status drift cleanly
            canary = SchemaCanary()
            canary.observe_agent_update({"conversationId": "c1", "status": "CASCADE_RUN_STATUS_RUNNING"})
            assert canary.snapshot(jetbox_active=True)["degraded"] is False
            canary.observe_agent_update({"conversationId": "c1", "status": "CASCADE_RUN_STATUS_FUTURE_ALIEN_STATE"})
            snap = canary.snapshot(jetbox_active=True)
            assert snap["degraded"] is True and len(snap["warnings"]) >= 1
        finally:
            if old_pd is None:
                os.environ.pop("PLUGIN_DATA", None)
            else:
                os.environ["PLUGIN_DATA"] = old_pd


def test_json_patch_roundtrip_and_desync() -> None:
    from backend.sse_publisher import apply_json_patch, compute_json_patch, JsonPatchPublisher

    doc1 = {
        "ok": True,
        "rev": 1,
        "summary": {"runningCount": 1, "waitingApprovalCount": 0},
        "tasks": [
            {"taskKey": "ls:c1", "title": "Task A", "tokenSpeed": {"phase": "thinking", "displayTokensPerSec": 0.0}},
            {"taskKey": "ls:c2", "title": "Task B", "tokenSpeed": {"phase": "idle", "displayTokensPerSec": 12.3}},
        ],
    }
    doc2 = copy.deepcopy(doc1)
    doc2["rev"] = 2
    doc2["summary"]["waitingApprovalCount"] = 1
    doc2["tasks"][0]["tokenSpeed"]["phase"] = "generating"
    doc2["tasks"][0]["tokenSpeed"]["displayTokensPerSec"] = 84.5
    doc2["tasks"].pop(1)

    ops = compute_json_patch(doc1, doc2)
    assert len(ops) > 0, "Expected non-empty JSON Patch ops"
    patched = apply_json_patch(doc1, ops)
    assert patched == doc2, f"JSON Patch round-trip mismatch:\n{patched}\nvs\n{doc2}"

    pub = JsonPatchPublisher()
    ev1 = pub.publish("full", 1, doc1)
    assert ev1["event"] == "snapshot"
    ev2 = pub.publish("full", 2, doc2, client_rev=1)
    assert ev2["event"] in ("patch", "snapshot")
    if ev2["event"] == "patch":
        assert apply_json_patch(doc1, ev2["data"]["ops"]) == doc2
    # Client with stale/mismatched rev MUST receive full snapshot!
    ev_desync = pub.publish("full", 2, doc2, client_rev=99)
    assert ev_desync["event"] == "snapshot"


def test_topology_config_seam() -> None:
    from backend.proto_utils import sanitize_hud_config

    raw = {
        "theme": "dark",
        "positionsByTopology": {
            "2|0,0,2160,1440@144;2160,0,1920,1080@96": {
                "left": 1750,
                "top": 60,
                "dock": "right",
                "width": 388,
                "height": 420,
                "anchorCorner": "top-right",
                "updatedAtMs": 1797000000123,
            }
        },
    }
    clean = sanitize_hud_config(raw)
    assert "theme" not in clean, "Legacy theme field must be stripped"
    entry = clean["positionsByTopology"]["2|0,0,2160,1440@144;2160,0,1920,1080@96"]
    assert entry["left"] == 1750 and entry["top"] == 60 and entry["dock"] == "right"
    assert entry["width"] == 388 and entry["height"] == 420 and entry["updatedAtMs"] == 1797000000123


def test_resolve_app_data_dir() -> None:
    from engine import _resolve_app_data_dir

    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        (root / "brain").mkdir()
        sidecar_exec = root / "sidecar_data" / "agy-flow-pilot" / "pilot"
        sidecar_exec.mkdir(parents=True)

        resolved = _resolve_app_data_dir({"ANTIGRAVITY_EXECUTABLE_DATA_DIR": str(sidecar_exec)})
        assert resolved == root, f"Expected sidecar_data parent {root}, got {resolved}"

        resolved_sidecar_env = _resolve_app_data_dir({"ANTIGRAVITY_SIDECAR_APP_DATA_DIR": str(root / "custom")})
        assert resolved_sidecar_env == root / "custom"

        resolved_app_env = _resolve_app_data_dir({"ANTIGRAVITY_APP_DATA_DIR": str(root / "app")})
        assert resolved_app_env == root / "app"


def test_parallel_and_subagent_waiting_approval(cases: dict) -> None:
    from engine import FlowPilotEngine

    with tempfile.TemporaryDirectory() as td:
        app_root = pathlib.Path(td)
        (app_root / "brain").mkdir()
        (app_root / "conversations").mkdir()
        pd_dir = app_root / "plugin_data" / "agy-flow-pilot"
        pd_dir.mkdir(parents=True)

        old_env = {k: os.environ.get(k) for k in ("PLUGIN_DATA", "ANTIGRAVITY_SIDECAR_APP_DATA_DIR", "ANTIGRAVITY_EXECUTABLE_DATA_DIR", "ANTIGRAVITY_LS_ADDRESS")}
        os.environ["PLUGIN_DATA"] = str(pd_dir)
        os.environ["ANTIGRAVITY_SIDECAR_APP_DATA_DIR"] = str(app_root)
        os.environ.pop("ANTIGRAVITY_EXECUTABLE_DATA_DIR", None)
        os.environ.pop("ANTIGRAVITY_LS_ADDRESS", None)
        try:
            eng = FlowPilotEngine()
            # 1) Root parallel tool (step 1 RUNNING + step 2 WAITING) must report waiting_approval
            p_upd = cases["parallel_tool_waiting_approval"]
            p_cid = p_upd["conversationId"]
            t_now = 1796907610.0
            eng._apply_agent_state_update(p_cid, p_upd, is_initial_snapshot=False, now_override=t_now)
            p_hb = eng._compute_heartbeat_locked(eng._runtimes[p_cid], t_now, stall_sec=90)
            assert p_hb["isWaitingApproval"] is True, f"Parallel tool blocked waiting approval: {p_hb}"
            assert p_hb["state"] == "waiting_approval", f"Expected waiting_approval, got {p_hb}"
            assert p_hb["toolName"] == "run_command", f"Expected toolName=run_command, got {p_hb}"

            # 2) Subagent waitingSteps + members.json snake_case + RUNNING preservation + RESOURCE_EXHAUSTED
            root_cid = "root-swarm-01"
            sub_wait_cid = "sub-wait-01"
            sub_run_cid = "sub-run-02"
            sub_idle_roster_cid = "sub-idle-03"
            sub_killed_cid = "sub-killed-04"
            sub_quota_cid = "sub-quota-05"
            sub_fresh_roster_cid = "sub-idle-fresh-06"

            swarm_dir = app_root / "brain" / root_cid / ".system_generated" / "swarm"
            swarm_dir.mkdir(parents=True)
            (swarm_dir / "members.json").write_text(
                json.dumps(
                    {
                        "title": "Test Swarm",
                        "members": {
                            "builder": {"conversation_id": sub_wait_cid, "roster_name": "builder", "role": "worker", "phase": "RUNNING", "wake_mode": "working", "killed": False},
                            "runner": {"conversation_id": sub_run_cid, "roster_name": "runner", "role": "worker", "phase": "RUNNING", "wake_mode": "mentions", "killed": False},
                            "sleeper": {"conversation_id": sub_idle_roster_cid, "roster_name": "sleeper", "role": "worker", "phase": "RUNNING", "wake_mode": "mentions", "killed": False},
                            "fresh_sleeper": {"conversation_id": sub_fresh_roster_cid, "roster_name": "fresh_sleeper", "role": "worker", "phase": "RUNNING", "wake_mode": "mentions", "killed": False},
                            "ghost": {"conversation_id": sub_killed_cid, "roster_name": "ghost", "role": "worker", "phase": "KILLED", "killed": True},
                        },
                    }
                ),
                encoding="utf-8",
            )
            # Create dummy DB files so conversations are not considered removed
            for c in (root_cid, sub_wait_cid, sub_run_cid, sub_idle_roster_cid, sub_fresh_roster_cid, sub_killed_cid, sub_quota_cid):
                (app_root / "conversations" / f"{c}.db").write_bytes(b"")

            eng._ls_start_ts = t_now - 10.0  # sleeper modified way before LS start
            eng._trajectories = {
                root_cid: {
                    "status": "CASCADE_RUN_STATUS_IDLE",
                    "stepCount": 4,
                    "lastModifiedTime": "2026-12-10T13:00:05Z",
                    "annotations": {"title": "Root Swarm Task"},
                },
                sub_wait_cid: {
                    "status": "CASCADE_RUN_STATUS_RUNNING",
                    "stepCount": 3,
                    "lastModifiedTime": "2026-12-10T13:00:08Z",
                    "trajectoryMetadata": {"rootConversationId": root_cid, "parentConversationId": root_cid, "nestingDepth": 1, "subagentSpec": {"typeName": "worker"}},
                    "waitingSteps": [
                        {
                            "stepIndex": 2,
                            "step": {
                                "type": "CORTEX_STEP_TYPE_RUN_COMMAND",
                                "metadata": {"startedAt": "2026-12-10T13:00:07Z", "toolCall": {"name": "run_command"}},
                            },
                        }
                    ],
                },
                sub_run_cid: {
                    "status": "CASCADE_RUN_STATUS_RUNNING",
                    "stepCount": 5,
                    "lastModifiedTime": "2026-12-10T13:00:09Z",
                    "trajectoryMetadata": {"rootConversationId": root_cid, "parentConversationId": root_cid, "nestingDepth": 1, "subagentSpec": {"typeName": "worker"}},
                },
                sub_idle_roster_cid: {
                    "status": "CASCADE_RUN_STATUS_IDLE",
                    "stepCount": 2,
                    "lastModifiedTime": "2026-12-10T12:00:00Z",
                    "trajectoryMetadata": {"rootConversationId": root_cid, "parentConversationId": root_cid, "nestingDepth": 1, "subagentSpec": {"typeName": "worker"}},
                },
                sub_fresh_roster_cid: {
                    "status": "CASCADE_RUN_STATUS_IDLE",
                    "stepCount": 2,
                    "lastModifiedTime": "2026-12-10T13:00:02Z",
                    "trajectoryMetadata": {"rootConversationId": root_cid, "parentConversationId": root_cid, "nestingDepth": 1, "subagentSpec": {"typeName": "worker"}},
                },
                sub_killed_cid: {
                    "status": "CASCADE_RUN_STATUS_IDLE",
                    "stepCount": 2,
                    "lastModifiedTime": "2026-12-10T13:00:01Z",
                    "trajectoryMetadata": {"rootConversationId": root_cid, "parentConversationId": root_cid, "nestingDepth": 1, "subagentSpec": {"typeName": "worker"}},
                },
                sub_quota_cid: {
                    "status": "CASCADE_RUN_STATUS_IDLE",
                    "stepCount": 2,
                    "lastModifiedTime": "2026-12-10T13:00:06Z",
                    "latestExecutorTerminationReason": "EXECUTOR_TERMINATION_REASON_RESOURCE_EXHAUSTED",
                    "trajectoryMetadata": {"rootConversationId": root_cid, "parentConversationId": root_cid, "nestingDepth": 1, "subagentSpec": {"typeName": "worker"}},
                },
            }
            eng._last_trajectories_sync_at = t_now
            eng._poller_started = True
            payload = eng.get_local_tasks_payload(now_override=t_now)
            assert payload["summary"]["waitingApprovalCount"] == 1, f"Expected waitingApprovalCount=1, got {payload['summary']}"
            root_task = next(t for t in payload["tasks"] if t["conversationId"] == root_cid)
            assert root_task["heartbeat"]["isWaitingApproval"] is True, f"Subagent approval did not bubble: {root_task['heartbeat']}"
            assert root_task["heartbeat"]["state"] == "waiting_approval", f"Root state overwritten: {root_task['heartbeat']}"
            assert root_task["swarmSummary"]["waitingApprovalCount"] == 1
            subs_by_id = {s["conversationId"]: s for s in root_task["activeSubagents"]}
            assert sub_killed_cid not in subs_by_id, "Killed member from members.json must be excluded"
            assert subs_by_id[sub_wait_cid]["name"] == "builder" and subs_by_id[sub_wait_cid]["isWaitingApproval"] is True
            assert subs_by_id[sub_wait_cid]["waitingApprovalTool"] == "run_command"
            assert subs_by_id[sub_run_cid]["state"] == "running", "Active RUNNING worker must not be overwritten by members.json wake_mode"
            assert sub_idle_roster_cid not in subs_by_id, "Pre-restart stale roster IDLE worker must not resurrect across LS restart"
            assert subs_by_id[sub_fresh_roster_cid]["state"] == "waiting", "Same-session un-killed roster IDLE worker must stay waiting"
            assert subs_by_id[sub_quota_cid]["hasError"] is True and subs_by_id[sub_quota_cid]["errorReason"] == "配额耗尽"
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


def test_protocol_alignment_bg_idx_token_type_and_placeholder_guard(cases: dict) -> None:
    from backend.proto_utils import extract_bg_task_step_indices, humanize_context_driver, strip_token_type_prefix
    from backend.reducer import is_poisoned_claude_cal, parse_model_cal_dict, slim_executor_metadata
    from backend.schema_canary import SchemaCanary
    from engine import FlowPilotEngine

    # 1) extract_bg_task_step_indices returns () when no explicit stepIndex exists
    assert extract_bg_task_step_indices(7, {"status": "RUNNING", "taskId": "bg-1"}) == ()
    assert extract_bg_task_step_indices(7, {"stepIndex": 12}) == (12,)

    # 2) TOKEN_TYPE_* stripping & new labels (keeping view_file/code_action)
    assert strip_token_type_prefix("TOKEN_TYPE_PLUGINS") == "PLUGINS"
    assert strip_token_type_prefix("TOKEN_TYPE_MCP_TOOLS") == "MCP_TOOLS"
    assert strip_token_type_prefix("TOKEN_GROUP_TYPE_CHAT_MESSAGES") == "CHAT_MESSAGES"
    assert humanize_context_driver("TOKEN_TYPE_PLUGINS", "plugins") == "插件说明"
    assert humanize_context_driver("TOKEN_TYPE_FLOWS", "flows") == "流程配置"
    assert humanize_context_driver("Tools", "read_file") == "文件读取内容"
    assert humanize_context_driver("Tools", "write_file") == "文件写入记录"
    assert humanize_context_driver("Tools", "edit_file") == "代码编辑记录"
    assert humanize_context_driver("Tools", "view_file") == "文件读取内容"
    assert humanize_context_driver("Tools", "code_action") == "代码编辑记录"

    # 3) slim_executor_metadata keeps terminationReason & SchemaCanary whitelists new fields
    slim_em = slim_executor_metadata({"terminationReason": "EXECUTOR_TERMINATION_REASON_RESOURCE_EXHAUSTED", "huge": "x" * 99})
    assert slim_em.get("terminationReason") == "EXECUTOR_TERMINATION_REASON_RESOURCE_EXHAUSTED"
    canary = SchemaCanary()
    canary.observe_agent_update(cases["token_type_context_frame"])
    assert canary.snapshot(jetbox_active=True)["degraded"] is False, f"Unexpected canary degradation: {canary.snapshot()}"

    # 4) Placeholder keys blocked in model_calibration while is_poisoned_claude_cal guard stays active
    cal_parsed = parse_model_cal_dict(
        {
            "v": 1,
            "models": {
                "MODEL_PLACEHOLDER_UNMAPPED": {"think": 0.9, "resp": 0.8},
                "CLAUDE OPUS 4.6": {"think": 1.0, "resp": 3.5},
                "GEMINI 3 PRO": {"think": 1.05, "resp": 0.92},
            },
        }
    )
    assert "MODEL_PLACEHOLDER_UNMAPPED" not in cal_parsed, f"Placeholder leaked into cal: {cal_parsed}"
    assert "resp" not in cal_parsed.get("CLAUDE OPUS 4.6", {}), "is_poisoned_claude_cal guard broken!"
    assert is_poisoned_claude_cal("CLAUDE SONNET 4.6", {"resp": 3.0}) is True
    assert "GEMINI 3 PRO" in cal_parsed

    # 5) Persisted maxContextTokens + low-quota badge payload
    with tempfile.TemporaryDirectory() as td:
        old_pd = os.environ.get("PLUGIN_DATA")
        old_ls = os.environ.get("ANTIGRAVITY_LS_ADDRESS")
        os.environ["PLUGIN_DATA"] = td
        os.environ["ANTIGRAVITY_LS_ADDRESS"] = "127.0.0.1:1"
        try:
            eng = FlowPilotEngine()
            # Unstreamed unknown model returns 0 (no hardcoded 200k/512k)
            assert eng._resolve_model_max_tokens_locked("unknown-model-xyz") == 0
            # Placeholder must not generate cal keys
            assert eng._model_cal_keys_locked("MODEL_PLACEHOLDER_UNMAPPED", "", "") == ("", [])

            # Stream TOKEN_TYPE_* frame with maxContextTokens=1048576 -> persists to model_context_limits.json
            upd_tt = cases["token_type_context_frame"]
            eng._apply_agent_state_update(upd_tt["conversationId"], upd_tt, is_initial_snapshot=False, now_override=1796908000.0)
            eng._persist_model_context_limits(force=True)
            rt_tt = eng._runtimes[upd_tt["conversationId"]]
            assert rt_tt.max_tokens == 1048576 and rt_tt.groups["extensions"] >= 8000 + 6000 + 5000
            assert rt_tt.latest_termination_reason == "EXECUTOR_TERMINATION_REASON_RESOURCE_EXHAUSTED"
            hb_tt = eng._compute_heartbeat_locked(rt_tt, 1796908005.0, stall_sec=90)
            assert hb_tt["state"] == "quota_exhausted", f"Expected quota_exhausted state, got {hb_tt}"

            # Fresh engine reloads persisted maxContextTokens
            eng2 = FlowPilotEngine()
            assert eng2._resolve_model_max_tokens_locked("Model Omega") == 1048576

            # Low-quota extraction from GetCascadeModelConfigData
            eng2.rpc_call = lambda m, b, timeout=3.0, allow_retry=True: (  # type: ignore[method-assign]
                cases["model_config_with_low_quota"] if m == "GetCascadeModelConfigData" else {}
            )
            eng2._sync_models_if_needed(force=True)
            q_low = eng2._resolve_model_quota_locked("model-low-quota")
            q_ok = eng2._resolve_model_quota_locked("model-healthy")
            assert q_low is not None and q_low["isLow"] is True and q_low["remainingPct"] == 15
            assert q_ok is not None and q_ok["isLow"] is False and q_ok["remainingPct"] == 85
        finally:
            if old_pd is None:
                os.environ.pop("PLUGIN_DATA", None)
            else:
                os.environ["PLUGIN_DATA"] = old_pd
            if old_ls is None:
                os.environ.pop("ANTIGRAVITY_LS_ADDRESS", None)
            else:
                os.environ["ANTIGRAVITY_LS_ADDRESS"] = old_ls


def test_fast_io_mcp_uri_and_rg() -> None:
    scripts_dir = str(REPO_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import fast_io_mcp  # type: ignore[import-not-found]

    ok1, p1, err1 = fast_io_mcp.check_safe_local_path("file://localhost/C:/Temp/hello%20world.py")
    assert ok1 and "hello world.py" in p1 and "localhost" not in p1.lower(), f"Bad file://localhost parse: {(ok1, p1, err1)}"
    ok2, p2, err2 = fast_io_mcp.check_safe_local_path("file://C:/Temp/my%20file.py")
    assert ok2 and "my file.py" in p2, f"Bad file:// parse: {(ok2, p2, err2)}"

    old_dis = os.environ.get("FAST_IO_DISABLE_RG")
    os.environ["FAST_IO_DISABLE_RG"] = "1"
    try:
        assert fast_io_mcp._find_rg_executable() is None
    finally:
        if old_dis is None:
            os.environ.pop("FAST_IO_DISABLE_RG", None)
        else:
            os.environ["FAST_IO_DISABLE_RG"] = old_dis


def test_jetbox_partial_getall_merge_and_delete() -> None:
    from engine import FlowPilotEngine

    t_now = 1796908800.0
    with tempfile.TemporaryDirectory() as td:
        app_root = pathlib.Path(td) / "appdata"
        pd_dir = pathlib.Path(td) / "plugin_data"
        (app_root / "conversations").mkdir(parents=True)
        (pd_dir / "state").mkdir(parents=True)

        old_env = {k: os.environ.get(k) for k in ("ANTIGRAVITY_APP_DATA_DIR", "PLUGIN_DATA", "ANTIGRAVITY_LS_ADDRESS")}
        os.environ["ANTIGRAVITY_APP_DATA_DIR"] = str(app_root)
        os.environ["PLUGIN_DATA"] = str(pd_dir)
        os.environ["ANTIGRAVITY_LS_ADDRESS"] = "127.0.0.1:1"
        try:
            eng = FlowPilotEngine()
            jb_only_cids = [f"conv-jb-{i:02d}" for i in range(10)]
            shared_cid = "conv-shared-01"
            mem_only_cid = "conv-mem-only-01"

            for c in jb_only_cids + [shared_cid, mem_only_cid]:
                (app_root / "conversations" / f"{c}.db").write_bytes(b"db")
                (pd_dir / "state" / f"{c}.json").write_text("{}", encoding="utf-8")

            eng.config["hud"]["pinnedIds"] = ["conv-jb-03"]

            # 1) Jetbox Frame 0 pushes 11 trajectories
            jb_frame0 = {
                c: {
                    "status": "CASCADE_RUN_STATUS_IDLE",
                    "stepCount": 3,
                    "lastModifiedTime": "2026-12-10T12:55:00Z",
                    "summary": f"Title {c}",
                    "hasActivity": False,
                }
                for c in jb_only_cids
            }
            jb_frame0[shared_cid] = {
                "status": "CASCADE_RUN_STATUS_IDLE",
                "stepCount": 4,
                "lastModifiedTime": "2026-12-10T12:59:00Z",
                "summary": "Shared Title",
                "hasActivity": True,
            }
            eng._on_jetbox_state_change(True)
            eng._apply_jetbox_summaries_frame(jb_frame0, [], now_override=t_now)
            assert len(eng._trajectories) == 11

            # 2) Fallback GetAllCascadeTrajectories returns only 2 in-memory cascades
            eng.rpc_call = lambda m, b, timeout=2.2, allow_retry=True: (  # type: ignore[method-assign]
                {
                    "trajectorySummaries": {
                        shared_cid: {
                            "status": "CASCADE_RUN_STATUS_RUNNING",
                            "stepCount": 9,
                            "lastModifiedTime": "2026-12-10T13:00:00Z",
                            "summary": "",
                        },
                        mem_only_cid: {
                            "status": "CASCADE_RUN_STATUS_RUNNING",
                            "stepCount": 1,
                            "lastModifiedTime": "2026-12-10T13:00:00Z",
                            "summary": "Ephemeral Mem Task",
                        },
                    }
                }
                if m == "GetAllCascadeTrajectories"
                else {}
            )
            assert eng._sync_trajectories_inner(now_override=t_now + 1.0) is True
            for c in jb_only_cids:
                assert c in eng._trajectories, f"Jetbox-only conversation {c} was purged by partial GetAll poll"
            assert shared_cid in eng._trajectories
            assert eng._trajectories[shared_cid]["stepCount"] == 9
            assert eng._trajectories[shared_cid]["hasActivity"] is True
            assert eng._trajectories[shared_cid]["summary"] == "Shared Title"
            assert mem_only_cid in eng._trajectories
            assert "conv-jb-03" in eng.config["hud"]["pinnedIds"], "Pinned Jetbox-only conversation lost pin"
            assert not eng._removed_cids, f"Unexpected removed CIDs: {eng._removed_cids}"
            assert (pd_dir / "state" / "conv-jb-03.json").is_file(), "Disk state cache for Jetbox-only CID was unlinked"

            # 3) Transient disconnect (<30s) during reconnect must also preserve Jetbox mirror
            eng._on_jetbox_state_change(False)
            eng._jetbox_disconnected_at = t_now + 2.0
            assert eng._sync_trajectories_inner(now_override=t_now + 3.0) is True
            assert "conv-jb-03" in eng._trajectories

            # 4) Explicit Jetbox delete purges target cleanly
            eng._on_jetbox_state_change(True)
            eng._apply_jetbox_summaries_frame({}, ["conv-jb-03"], now_override=t_now + 4.0)
            assert "conv-jb-03" not in eng._trajectories
            assert "conv-jb-03" not in eng._jetbox_summaries
            assert "conv-jb-03" in eng._removed_cids
            assert "conv-jb-03" not in eng.config["hud"]["pinnedIds"]
            assert not (pd_dir / "state" / "conv-jb-03.json").is_file()

            # 5) Reconnect Frame 0 omitting conv-jb-09 cleans it up
            eng._on_jetbox_state_change(True)
            reconnect_frame = {k: v for k, v in jb_frame0.items() if k not in ("conv-jb-03", "conv-jb-09")}
            eng._apply_jetbox_summaries_frame(reconnect_frame, [], now_override=t_now + 5.0)
            assert "conv-jb-09" not in eng._trajectories
            assert "conv-jb-09" not in eng._jetbox_summaries
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


def test_swarm_roster_ls_start_ts_guard() -> None:
    from engine import FlowPilotEngine

    with tempfile.TemporaryDirectory() as td:
        old_pd = os.environ.get("PLUGIN_DATA")
        os.environ["PLUGIN_DATA"] = td
        try:
            eng = FlowPilotEngine()
            eng._ls_start_ts = 1796908800.0  # 2026-12-10T13:20:00Z
            stale_sum = {"lastModifiedTime": "2026-11-10T10:00:00Z"}
            empty_sum = {"lastModifiedTime": ""}
            fresh_sum = {"lastModifiedTime": "2026-12-10T13:20:05Z"}

            assert eng._is_waiting_swarm_worker_locked(None, stale_sum, "EXECUTOR_TERMINATION_REASON_TERMINAL_CUSTOM_HOOK", in_roster=True) is False
            assert eng._is_waiting_swarm_worker_locked(None, empty_sum, "", in_roster=True) is False
            assert eng._is_waiting_swarm_worker_locked(None, fresh_sum, "", in_roster=True) is True
            assert eng._is_waiting_swarm_worker_locked(None, fresh_sum, "EXECUTOR_TERMINATION_REASON_TERMINAL_CUSTOM_HOOK", in_roster=False) is True
            assert eng._is_waiting_swarm_worker_locked(None, stale_sum, "EXECUTOR_TERMINATION_REASON_TERMINAL_CUSTOM_HOOK", in_roster=False) is False
        finally:
            if old_pd is None:
                os.environ.pop("PLUGIN_DATA", None)
            else:
                os.environ["PLUGIN_DATA"] = old_pd


def test_stream_executor_metadatas_update_and_canary() -> None:
    from backend.reducer import distill_large_update_dict, extract_latest_executor_metadata
    from backend.schema_canary import SchemaCanary
    from engine import FlowPilotEngine

    frame = {
        "conversationId": "conv-exec-meta-01",
        "trajectoryId": "traj-exec-meta-01",
        "status": "CASCADE_RUN_STATUS_IDLE",
        "executableStatus": "CASCADE_RUN_STATUS_IDLE",
        "executorLoopStatus": "CASCADE_RUN_STATUS_IDLE",
        "executorMetadata": {},
        "artifactSnapshotsUpdate": {"totalLength": 0},
        "accumulatedSectionsUpdate": {"totalLength": 1},
        "turnsUpdate": {"totalLength": 2},
        "mainTrajectoryUpdate": {
            "trajectoryType": "CORTEX_TRAJECTORY_TYPE_CASCADE",
            "metadata": {"workspaceUris": []},
            "lastStepType": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
            "executorMetadatasUpdate": {
                "totalLength": 6,
                "indices": [0, 5, 2],
                "executorMetadatas": [
                    {
                        "terminationReason": "EXECUTOR_TERMINATION_REASON_NO_TOOL_CALL",
                        "cascadeConfig": {"plannerConfig": {"modelName": "Older Model"}},
                    },
                    {
                        "terminationReason": "EXECUTOR_TERMINATION_REASON_RESOURCE_EXHAUSTED",
                        "cascadeConfig": {
                            "plannerConfig": {"modelName": "Latest Model Alpha", "planModel": "model-alpha"},
                            "declarativeMixinConfig": {"hugePayload": "x" * 1024},
                        },
                    },
                    {
                        "terminationReason": "EXECUTOR_TERMINATION_REASON_COMPLETED",
                        "cascadeConfig": {"plannerConfig": {"modelName": "Middle Model"}},
                    },
                ],
            },
        },
    }

    latest = extract_latest_executor_metadata(frame)
    assert isinstance(latest, dict)
    assert latest["terminationReason"] == "EXECUTOR_TERMINATION_REASON_RESOURCE_EXHAUSTED"

    distilled = distill_large_update_dict(frame, is_initial_snapshot=True)
    assert distilled.get("executorMetadata", {}).get("terminationReason") == "EXECUTOR_TERMINATION_REASON_RESOURCE_EXHAUSTED"
    assert distilled.get("executorMetadata", {}).get("cascadeConfig", {}).get("plannerConfig", {}).get("modelName") == "Latest Model Alpha"
    assert "declarativeMixinConfig" not in distilled.get("executorMetadata", {}).get("cascadeConfig", {})
    assert "executorMetadatasUpdate" not in distilled.get("mainTrajectoryUpdate", {})

    canary = SchemaCanary()
    canary.observe_agent_update(frame)
    assert canary.snapshot(jetbox_active=True)["degraded"] is False, f"Unexpected canary warning: {canary.snapshot()}"

    bad_canary = SchemaCanary()
    bad_canary.observe_agent_update(
        {
            "conversationId": "conv-bad-01",
            "accumulatedSectionsUpdate": "bad-str",
            "mainTrajectoryUpdate": {"executorMetadatasUpdate": ["bad-list"]},
        }
    )
    bad_snap = bad_canary.snapshot()
    assert bad_snap["degraded"] is True
    assert "unexpected_accumulatedSectionsUpdate_type" in bad_snap["warnings"]
    assert "unexpected_executorMetadatasUpdate_type" in bad_snap["warnings"]

    with tempfile.TemporaryDirectory() as td:
        old_pd = os.environ.get("PLUGIN_DATA")
        os.environ["PLUGIN_DATA"] = td
        try:
            eng = FlowPilotEngine()
            eng._apply_agent_state_update("conv-exec-meta-01", frame, is_initial_snapshot=True, now_override=1796908800.0)
            rt = eng._runtimes["conv-exec-meta-01"]
            assert rt.latest_termination_reason == "EXECUTOR_TERMINATION_REASON_RESOURCE_EXHAUSTED"
            assert rt.model_name == "Latest Model Alpha"
            assert rt.model_id == "model-alpha"
        finally:
            if old_pd is None:
                os.environ.pop("PLUGIN_DATA", None)
            else:
                os.environ["PLUGIN_DATA"] = old_pd


def test_sse_since_rev_and_hint_cid_isolation() -> None:
    import http.client
    import threading
    from backend.sse_publisher import JsonPatchPublisher, apply_json_patch
    from engine import FlowPilotEngine
    from server import _ReusableThreadingHTTPServer, make_handler

    # 1) Verify JsonPatchPublisher bounds distinct mode keys (LRU eviction)
    lru_pub = JsonPatchPublisher(ring_size=4, max_modes=4)
    for i in range(8):
        lru_pub.record(f"full:cid-{i}", 1, {"rev": 1, "id": i})
    assert len(lru_pub._buffers) == 4
    assert lru_pub.has_rev("full:cid-7", 1) is True
    assert lru_pub.has_rev("full:cid-0", 1) is False

    # 2) Verify /api/events ?sinceRev= patch + hintConversationId ring-buffer isolation over real loopback HTTP
    with tempfile.TemporaryDirectory() as td:
        app_root = pathlib.Path(td) / "appdata"
        pd_dir = pathlib.Path(td) / "plugin_data"
        (app_root / "conversations").mkdir(parents=True)
        pd_dir.mkdir(parents=True)

        old_env = {k: os.environ.get(k) for k in ("ANTIGRAVITY_APP_DATA_DIR", "PLUGIN_DATA", "ANTIGRAVITY_LS_ADDRESS")}
        os.environ["ANTIGRAVITY_APP_DATA_DIR"] = str(app_root)
        os.environ["PLUGIN_DATA"] = str(pd_dir)
        os.environ["ANTIGRAVITY_LS_ADDRESS"] = ""
        srv = None
        t = None
        try:
            eng = FlowPilotEngine()
            for c in ("conv-sse-a", "conv-sse-b"):
                (app_root / "conversations" / f"{c}.db").write_bytes(b"db")
            eng._trajectories = {
                "conv-sse-a": {
                    "status": "CASCADE_RUN_STATUS_RUNNING",
                    "stepCount": 3,
                    "lastModifiedTime": "2026-12-10T13:00:00Z",
                    "annotations": {"title": "SSE Task A"},
                },
                "conv-sse-b": {
                    "status": "CASCADE_RUN_STATUS_IDLE",
                    "stepCount": 2,
                    "lastModifiedTime": "2026-12-10T12:59:00Z",
                    "annotations": {"title": "SSE Task B"},
                },
            }
            eng._last_trajectories_sync_at = 1796908800.0
            eng._poller_started = True
            eng.bump_rev()

            pub = JsonPatchPublisher(ring_size=8, max_modes=8)
            handler_cls = make_handler(eng, "", [None], [None], patch_publisher=pub)
            srv = _ReusableThreadingHTTPServer(("127.0.0.1", 0), handler_cls, engine=eng)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()

            def _get_json(path: str) -> dict:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
                try:
                    conn.request("GET", path)
                    resp = conn.getresponse()
                    assert resp.status == 200
                    return json.loads(resp.read().decode("utf-8"))
                finally:
                    conn.close()

            def _read_first_sse(path: str) -> tuple[str, dict]:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
                try:
                    conn.request("GET", path)
                    resp = conn.getresponse()
                    assert resp.status == 200
                    ev_name = ""
                    ev_data = ""
                    while True:
                        raw_line = resp.readline()
                        if not raw_line:
                            break
                        line = raw_line.decode("utf-8", errors="replace").strip()
                        if not line:
                            if ev_name and ev_data:
                                break
                            continue
                        if line.startswith("event:"):
                            ev_name = line.split(":", 1)[1].strip()
                        elif line.startswith("data:"):
                            ev_data = line.split(":", 1)[1].strip()
                    return ev_name, json.loads(ev_data)
                finally:
                    conn.close()

            snap1 = _get_json("/api/tasks?compact=0")
            rev1 = int(snap1["rev"])
            _get_json("/api/tasks?compact=0&hintConversationId=conv-sse-a")
            assert pub.has_rev("full", rev1) is True
            assert pub.has_rev("full:conv-sse-a", rev1) is True
            assert pub.has_rev("full:conv-sse-b", rev1) is False

            # Advance rev with a small state change so patch < 65% of full snapshot
            eng._trajectories["conv-sse-a"]["stepCount"] = 4
            eng.bump_rev()

            ev_name, ev_payload = _read_first_sse(f"/api/events?compact=0&sinceRev={rev1}")
            assert ev_name == "patch", f"Expected SSE patch via ?sinceRev=, got {ev_name}"
            assert ev_payload["baseRev"] == rev1
            reconstructed = apply_json_patch(snap1, ev_payload["ops"])
            assert reconstructed["rev"] == ev_payload["rev"]

            # Isolated hintConversationId without rev1 in its own buffer must receive a full snapshot
            ev_iso_name, ev_iso_payload = _read_first_sse(
                f"/api/events?compact=0&hintConversationId=conv-sse-b&sinceRev={rev1}"
            )
            assert ev_iso_name == "snapshot", f"Expected full snapshot for isolated hintConversationId, got {ev_iso_name}"
            assert "tasks" in ev_iso_payload
        finally:
            if srv is not None:
                srv.stop()
            if t is not None:
                t.join(timeout=2.0)
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


def test_default_hud_enabled_fresh_install() -> None:
    from backend.tunables import DEFAULT_HUD_CONFIG
    from engine import FlowPilotEngine

    assert DEFAULT_HUD_CONFIG["enabled"] is True
    with tempfile.TemporaryDirectory() as td:
        old_pd = os.environ.get("PLUGIN_DATA")
        os.environ["PLUGIN_DATA"] = td
        try:
            eng = FlowPilotEngine()
            snap = eng.get_config_snapshot()
            assert snap["hud"]["enabled"] is True, f"Fresh install should enable desktop HUD by default: {snap}"
        finally:
            if old_pd is None:
                os.environ.pop("PLUGIN_DATA", None)
            else:
                os.environ["PLUGIN_DATA"] = old_pd


def test_jetbox_fs_convergence_and_ntfs_wal_filter() -> None:
    from backend.tunables import TUNABLES
    from engine import FlowPilotEngine

    with tempfile.TemporaryDirectory() as td:
        pd_dir = Path(td) / "plugin_data"
        app_dir = Path(td) / "app_data"
        conv_dir = app_dir / "conversations"
        conv_dir.mkdir(parents=True, exist_ok=True)
        pd_dir.mkdir(parents=True, exist_ok=True)
        (conv_dir / "conv-a.pb").write_bytes(b"pb-a")

        old_env = {
            k: os.environ.get(k)
            for k in ("PLUGIN_DATA", "ANTIGRAVITY_APP_DATA_DIR", "ANTIGRAVITY_EXECUTABLE_DATA_DIR", "ANTIGRAVITY_LS_ADDRESS")
        }
        os.environ["PLUGIN_DATA"] = str(pd_dir)
        os.environ["ANTIGRAVITY_APP_DATA_DIR"] = str(app_dir)
        os.environ.pop("ANTIGRAVITY_EXECUTABLE_DATA_DIR", None)
        os.environ.pop("ANTIGRAVITY_LS_ADDRESS", None)
        try:
            eng = FlowPilotEngine()
            eng.ls_address = "127.0.0.1:9999"
            rpc_calls: list[str] = []

            def _fake_rpc(method: str, payload: Any = None, timeout: float = 4.0, allow_retry: bool = True) -> dict[str, Any]:
                rpc_calls.append(method)
                return {"trajectorySummaries": {"conv-a": {"status": "CASCADE_RUN_STATUS_IDLE", "stepCount": 1}}}

            eng.rpc_call = _fake_rpc  # type: ignore[method-assign]

            # 1) Transient -wal/-shm/.tmp files must not alter _compute_conv_entry_sig
            sig_base = eng._compute_conv_entry_sig(conv_dir_ns=100)
            (conv_dir / "conv-a.db-wal").write_bytes(b"wal-1")
            (conv_dir / "conv-a.db-shm").write_bytes(b"shm-1")
            (conv_dir / "conv-a.tmp").write_bytes(b"tmp-1")
            sig_after_wal = eng._compute_conv_entry_sig(conv_dir_ns=200)
            assert sig_after_wal == sig_base, "Transient WAL/SHM/TMP files must be ignored by conv entry sig"

            # Real conversation file addition must alter _compute_conv_entry_sig
            (conv_dir / "conv-b.pb").write_bytes(b"pb-b")
            sig_after_real = eng._compute_conv_entry_sig(conv_dir_ns=300)
            assert sig_after_real != sig_base, "Real conversation file addition must update conv entry sig"

            # 2) Steady Jetbox online: reason='fs' with no unstreamed active holds at JETBOX_FALLBACK_POLL_SEC (60s)
            t0 = 1796908800.0
            assert eng._sync_trajectories(force=True, reason="poll", now_override=t0) is True
            assert len(rpc_calls) == 1
            eng._on_jetbox_state_change(True)
            eng._apply_jetbox_summaries_frame(
                {"conv-a": {"status": "CASCADE_RUN_STATUS_IDLE", "stepCount": 2}},
                [],
                now_override=t0 + 1.0,
            )
            assert eng._jetbox_connected is True and eng._jetbox_expect_initial is False
            eng._pending_fs_mutation = True
            eng._pending_fs_structural = False
            assert eng._sync_trajectories(force=False, reason="fs", now_override=t0 + 5.0) is False
            assert len(rpc_calls) == 1, "Steady Jetbox must suppress 5s FS full poll"

            # 3) Real structural add with >=3s silent Jetbox triggers one compensating sync
            eng._pending_fs_mutation = True
            eng._pending_fs_structural = True
            eng._pending_fs_structural_at = t0 + 10.0
            assert eng._sync_trajectories(force=False, reason="fs", now_override=t0 + 11.5) is False
            assert len(rpc_calls) == 1, "Must wait 3s Jetbox grace window before compensating sync"
            assert eng._sync_trajectories(force=False, reason="fs", now_override=t0 + 13.5) is True
            assert len(rpc_calls) == 2, "Must run compensating sync after 3s without Jetbox frame"

            # 4) Unstreamed active runtime allows fast FS wake even when Jetbox is online
            rt = eng._get_or_create_runtime("conv-unstreamed-01")
            rt.composite_running = True
            eng._pending_fs_mutation = True
            assert eng._sync_trajectories(force=False, reason="fs", now_override=t0 + 16.0) is True
            assert len(rpc_calls) == 3
            rt.composite_running = False

            # 5) Jetbox disconnect immediately restores fast FS cadence (< 60s)
            eng._on_jetbox_state_change(False)
            eng._pending_fs_mutation = True
            eng._pending_fs_structural = True
            assert eng._effective_fs_min_interval_locked(t0 + 18.0) < TUNABLES.JETBOX_FALLBACK_POLL_SEC
            assert eng._sync_trajectories(force=False, reason="fs", now_override=t0 + 18.0) is True
            assert len(rpc_calls) == 4
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


def test_enums_canary_and_distill_waiting_steps() -> None:
    from backend.reducer import distill_large_update_dict
    from backend.schema_canary import SchemaCanary
    from backend.tunables import ACTIVE_ROOT_STATUSES, ACTIVE_SUBAGENT_STATUSES

    for status in ("CANCELING", "BUSY"):
        assert status in ACTIVE_ROOT_STATUSES
        assert status in ACTIVE_SUBAGENT_STATUSES

    canary = SchemaCanary()
    for run_st in ("CASCADE_RUN_STATUS_CANCELING", "CASCADE_RUN_STATUS_BUSY"):
        canary.observe_trajectory_summary("conv-st-01", {"status": run_st, "stepCount": 3})
        canary.observe_agent_update(
            {
                "conversationId": "conv-st-01",
                "status": run_st,
                "executorLoopStatus": run_st,
                "mainTrajectoryUpdate": {
                    "stepsUpdate": {
                        "steps": [
                            {"status": "CORTEX_STEP_STATUS_INTERRUPTED"},
                            {"status": "CORTEX_STEP_STATUS_INVALID"},
                        ]
                    },
                    "waitingSteps": [{"stepIndex": 4}],
                },
            }
        )
    canary.observe_jetbox_frame({"listingPermissionDenied": True})
    snap = canary.snapshot(jetbox_active=True)
    assert snap["degraded"] is False and snap["warnings"] == [], f"Unexpected canary warnings: {snap}"

    large_frame = {
        "conversationId": "conv-wait-01",
        "status": "CASCADE_RUN_STATUS_RUNNING",
        "mainTrajectoryUpdate": {
            "stepsUpdate": {"totalLength": 1, "indices": [0], "steps": [{"status": "CORTEX_STEP_STATUS_WAITING"}]},
            "waitingSteps": [{"stepIndex": 0, "toolName": "browser_upload"}],
        },
    }
    slim = distill_large_update_dict(large_frame, is_initial_snapshot=False)
    mtu_slim = slim.get("mainTrajectoryUpdate") or {}
    assert mtu_slim.get("waitingSteps") == [{"stepIndex": 0, "toolName": "browser_upload"}], f"waitingSteps dropped: {mtu_slim}"


def test_swarm_roster_model_switch_sync() -> None:
    from backend.views import build_local_tasks_payload, load_swarm_members
    from engine import FlowPilotEngine

    with tempfile.TemporaryDirectory() as td:
        pd_dir = Path(td) / "plugin_data"
        app_dir = Path(td) / "app_data"
        root_cid = "conv-swarm-root-01"
        sub_cid = "conv-swarm-w1"
        swarm_dir = app_dir / "brain" / root_cid / ".system_generated" / "swarm"
        swarm_dir.mkdir(parents=True, exist_ok=True)
        pd_dir.mkdir(parents=True, exist_ok=True)
        members_path = swarm_dir / "members.json"

        def _write_members(applied_model: str, phase: str = "WAITING", tick: int = 1) -> None:
            members_path.write_text(
                json.dumps(
                    {
                        "members": {
                            "auditor": {
                                "conversation_id": sub_cid,
                                "role": "worker",
                                "phase": phase,
                                "wake_mode": "waiting",
                                "desired_model": applied_model,
                                "applied_model": applied_model,
                                "model": applied_model,
                                "killed": False,
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            os.utime(members_path, (1796908800 + tick, 1796908800 + tick))

        old_env = {
            k: os.environ.get(k)
            for k in ("PLUGIN_DATA", "ANTIGRAVITY_APP_DATA_DIR", "ANTIGRAVITY_EXECUTABLE_DATA_DIR", "ANTIGRAVITY_LS_ADDRESS")
        }
        os.environ["PLUGIN_DATA"] = str(pd_dir)
        os.environ["ANTIGRAVITY_APP_DATA_DIR"] = str(app_dir)
        os.environ.pop("ANTIGRAVITY_EXECUTABLE_DATA_DIR", None)
        os.environ.pop("ANTIGRAVITY_LS_ADDRESS", None)
        try:
            _write_members("gemini-4-carbon-high", tick=1)
            eng = FlowPilotEngine()
            eng.ls_address = ""
            eng._sync_trajectories = lambda *a, **k: False  # type: ignore[method-assign]
            eng._model_labels["SYNTH_CARBON_ALIAS"] = "Gemini 4 Carbon (High)"
            eng._ls_start_ts = 1796908800.0
            t_iso = "2026-12-10T13:20:05Z"
            eng._trajectories = {
                root_cid: {
                    "status": "CASCADE_RUN_STATUS_RUNNING",
                    "stepCount": 5,
                    "lastModifiedTime": t_iso,
                    "summary": "Swarm Root",
                    "trajectoryMetadata": {},
                },
                sub_cid: {
                    "status": "CASCADE_RUN_STATUS_IDLE",
                    "stepCount": 2,
                    "lastModifiedTime": t_iso,
                    "summary": "Worker 1",
                    "trajectoryMetadata": {
                        "parentConversationId": root_cid,
                        "rootConversationId": root_cid,
                        "subagentSpec": {"typeName": "worker", "role": "Swarm Worker (auditor)"},
                    },
                },
            }
            eng._raw_parent_map = {sub_cid: (root_cid, 1)}
            eng._raw_all_children_by_root = {root_cid: [(sub_cid, 1)]}
            eng._known_cids = {root_cid, sub_cid}

            # Verify load_swarm_members parses model field
            m_map = load_swarm_members(eng.app_data_dir, root_cid, eng._swarm_members_cache)
            assert m_map[sub_cid]["model"] == "gemini-4-carbon-high"

            # Same logical model under alias ID must NOT trigger spurious reset
            sub_rt = eng._get_or_create_runtime(sub_cid)
            sub_rt.model_id = "SYNTH_CARBON_ALIAS"
            sub_rt.model_label = "Gemini 4 Carbon (High)"
            sub_rt.max_tokens_exact = True
            build_local_tasks_payload(eng, now_override=1796908810.0)
            assert sub_rt.model_id == "SYNTH_CARBON_ALIAS", "Same logical model should not reset runtime model_id"
            assert sub_rt.max_tokens_exact is True

            # Switching waiting worker model in members.json refreshes label immediately
            _write_members("claude-opus-5-5-high", tick=2)
            build_local_tasks_payload(eng, now_override=1796908812.0)
            assert sub_rt.model_id == "claude-opus-5-5-high", f"Expected opus switch, got {sub_rt.model_id}"
            assert "Opus" in sub_rt.model_label and "High" in sub_rt.model_label

            # While actively running, live stream model must NOT be overwritten by members.json
            eng._trajectories[sub_cid]["status"] = "CASCADE_RUN_STATUS_RUNNING"
            sub_rt.composite_running = True
            _write_members("gemini-4-neon-xhigh", phase="WORKING", tick=3)
            build_local_tasks_payload(eng, now_override=1796908815.0)
            assert sub_rt.model_id == "claude-opus-5-5-high", "Running subagent must keep live stream model"
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


def test_install_python_priority_and_sort_order() -> None:
    install_txt = (REPO_ROOT / "install.ps1").read_text(encoding="utf-8")
    skill_txt = (REPO_ROOT / "skills" / "fast-io" / "SKILL.md").read_text(encoding="utf-8")

    for label, txt in (("install.ps1", install_txt), ("SKILL.md", skill_txt)):
        pos_prog = txt.find(r"Programs\Python\Python3*")
        pos_agy = txt.find(r"Antigravity\python\*\python.exe")
        assert pos_prog != -1 and pos_agy != -1, f"Missing Python candidate paths in {label}"
        assert pos_prog < pos_agy, f"Standard installed Python must precede cached fallback in {label}"
        tail = txt[pos_agy : pos_agy + 220]
        assert "LastWriteTime -Descending" in tail, f"Cached Python fallback must sort by LastWriteTime in {label}"


def test_bg_script_30min_continuous_silence_threshold() -> None:
    from backend.reducer import ConversationRuntime, collect_hb_log_checks_locked, compute_heartbeat_locked
    from backend.tunables import TUNABLES

    assert TUNABLES.BG_SCRIPT_STALL_SILENCE_SEC == 1800.0
    t_now = 1797562000.0
    rt = ConversationRuntime("conv-bg-dl-01")
    rt.raw_status = "CASCADE_RUN_STATUS_IDLE"
    rt.raw_executor_loop_status = "CASCADE_RUN_STATUS_IDLE"

    def _run_case(started_ago: float, log_age: float, stall_sec: int = 90) -> dict:
        rt.steps_by_idx = {
            117: {
                "idx": 117,
                "type": "CORTEX_STEP_TYPE_RUN_COMMAND",
                "status": "RUNNING",
                "toolName": "run_command",
                "startedAt": t_now - started_ago,
                "createdAt": t_now - started_ago,
                "logUri": "file:///synthetic/task-117.log",
                "isDaemon": False,
            }
        }
        checks = collect_hb_log_checks_locked(rt, t_now, stall_sec)
        if started_ago >= 1800.0 and stall_sec > 0:
            assert checks and checks[0][2] == 1800.0, f"Expected 1800s log check window, got {checks}"
        else:
            assert checks == [], f"Should not trigger log check before 30m or when disabled: {checks}"

        def _fake_fresh(cid: str, idx: int, uri: str, now_ts: float, fresh_sec: float) -> bool:
            assert fresh_sec == 1800.0, f"Expected 1800.0s silence window, got {fresh_sec}"
            return log_age < fresh_sec

        return compute_heartbeat_locked(rt, t_now, stall_sec, log_fresh_fn=_fake_fresh)

    # 1) 4.5-minute silent download must stay healthy (not stalled)
    hb_dl = _run_case(started_ago=272.0, log_age=262.0, stall_sec=90)
    assert hb_dl["isStalled"] is False
    assert hb_dl["bgScript"]["isStalled"] is False

    # 2) 35-minute script that wrote output 10 minutes ago resets 30-min silence clock -> still healthy
    hb_active_mid = _run_case(started_ago=2100.0, log_age=600.0, stall_sec=90)
    assert hb_active_mid["isStalled"] is False
    assert hb_active_mid["bgScript"]["isStalled"] is False

    # 3) 31-minute script with 31-minute continuous log silence -> stalled alert
    hb_stuck = _run_case(started_ago=1860.0, log_age=1860.0, stall_sec=90)
    assert hb_stuck["isStalled"] is True
    assert hb_stuck["state"] == "stalled"
    assert hb_stuck["bgScript"]["isStalled"] is True

    # 4) Watchdog disabled (stall_sec=0) -> never stalled
    hb_off = _run_case(started_ago=3600.0, log_age=3600.0, stall_sec=0)
    assert hb_off["isStalled"] is False


def test_cli_source_summary_not_purged_without_desktop_db() -> None:
    from engine import FlowPilotEngine

    t_now = 1797600000.0
    old_iso = "2026-12-18T10:00:00Z"  # Well beyond NEW_CONV_DB_GRACE_SEC
    with tempfile.TemporaryDirectory() as td:
        app_root = Path(td) / "antigravity"
        pd_dir = Path(td) / "plugin_data"
        (app_root / "conversations").mkdir(parents=True, exist_ok=True)
        pd_dir.mkdir(parents=True, exist_ok=True)

        old_env = {
            k: os.environ.get(k)
            for k in ("PLUGIN_DATA", "ANTIGRAVITY_APP_DATA_DIR", "ANTIGRAVITY_EXECUTABLE_DATA_DIR", "ANTIGRAVITY_LS_ADDRESS")
        }
        os.environ["PLUGIN_DATA"] = str(pd_dir)
        os.environ["ANTIGRAVITY_APP_DATA_DIR"] = str(app_root)
        os.environ.pop("ANTIGRAVITY_EXECUTABLE_DATA_DIR", None)
        os.environ.pop("ANTIGRAVITY_LS_ADDRESS", None)
        try:
            eng = FlowPilotEngine()
            base_summary = {
                "status": "CASCADE_RUN_STATUS_IDLE",
                "stepCount": 5,
                "createdTime": old_iso,
                "lastModifiedTime": old_iso,
                "summary": "CLI Task",
            }

            # 1) Plain desktop summary with missing .db past grace window -> treated as removed
            assert eng._is_conversation_removed("conv-desktop-gone", dict(base_summary), t_now) is True

            # 1b) Desktop CASCADE_CLIENT contains substring 'CLI' inside 'CLIENT' -> must STILL be removed!
            for desktop_src in ("CORTEX_TRAJECTORY_SOURCE_CASCADE_CLIENT", "CASCADE_CLIENT"):
                desktop_client_sum = {**base_summary, "source": desktop_src}
                assert eng._is_conversation_removed("conv-desktop-client", desktop_client_sum, t_now) is True, (
                    f"Desktop source {desktop_src!r} must not be misclassified as CLI"
                )

            # 2) CLI source summary without desktop .db past grace window -> NOT purged
            cli_sum = {**base_summary, "source": "CORTEX_TRAJECTORY_SOURCE_CLI"}
            assert eng._is_conversation_removed("conv-cli-01", cli_sum, t_now) is False
            assert eng._is_conversation_removed("conv-cli-short", {**base_summary, "source": "CLI"}, t_now) is False

            # 3) External appDataDir / app_data_dir without desktop .db -> NOT purged
            ext_camel = {**base_summary, "appDataDir": "antigravity-cli"}
            ext_snake = {**base_summary, "app_data_dir": "antigravity-cli"}
            assert eng._is_conversation_removed("conv-cli-02", ext_camel, t_now) is False
            assert eng._is_conversation_removed("conv-cli-03", ext_snake, t_now) is False

            # 4) Same desktop appDataDir without .db past grace window -> treated as removed
            same_desktop = {**base_summary, "appDataDir": "antigravity"}
            assert eng._is_conversation_removed("conv-desktop-same-dir", same_desktop, t_now) is True

            # 5) Explicit archived/deleted flags still remove CLI sessions immediately
            for extra in (
                {"archived": True},
                {"deleted": True},
                {"isArchived": True},
                {"isDeleted": True},
                {"annotations": {"archived": True}},
                {"annotations": {"deleted": True}},
            ):
                removed_cli = {**cli_sum, **extra}
                assert eng._is_conversation_removed("conv-cli-explicit", removed_cli, t_now) is True, (
                    f"Explicit flag {extra} must still purge CLI session"
                )

            # 6) Jetbox frame keeps active CLI summary and drops explicitly archived CLI summary
            eng._on_jetbox_state_change(True)
            eng._apply_jetbox_summaries_frame(
                {
                    "conv-cli-live": cli_sum,
                    "conv-cli-dead": {**cli_sum, "archived": True},
                },
                [],
                now_override=t_now,
            )
            assert "conv-cli-live" in eng._trajectories
            assert "conv-cli-dead" not in eng._trajectories
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


def test_helium_and_versionless_gemini_model_labels() -> None:
    from backend.proto_utils import needs_model_label_refresh
    from engine import FlowPilotEngine

    with tempfile.TemporaryDirectory() as td:
        old_pd = os.environ.get("PLUGIN_DATA")
        os.environ["PLUGIN_DATA"] = td
        try:
            eng = FlowPilotEngine()
            cases = [
                ("gemini-helium-high", "", "", "Gemini Helium (High)"),
                ("gemini-helium-low", "", "", "Gemini Helium (Low)"),
                ("gemini-helium", "", "", "Gemini Helium"),
                ("MODEL_GEMINI_HELIUM_HIGH", "", "", "Gemini Helium (High)"),
                ("gemini-carbon-high", "", "", "Gemini Carbon (High)"),
                ("gemini-neon-xhigh", "", "", "Gemini Neon (XHigh)"),
                ("gemini-hydrogen-low", "", "", "Gemini Hydrogen (Low)"),
                ("gemini-flash", "", "", "Gemini Flash"),
                ("gemini-flash-high", "", "", "Gemini Flash (High)"),
                ("SYNTH_HELIUM_ALIAS", "", "Gemini Helium (High)", "Gemini Helium (High)"),
            ]
            for mid, mname, disp, expected in cases:
                got = eng._resolve_model_label(mid, mname, disp)
                assert got == expected, f"_resolve_model_label({mid!r}, {mname!r}, {disp!r}) -> {got!r}, expected {expected!r}"
                assert needs_model_label_refresh(got) is False, f"Resolved label {got!r} should not need refresh"
        finally:
            if old_pd is None:
                os.environ.pop("PLUGIN_DATA", None)
            else:
                os.environ["PLUGIN_DATA"] = old_pd


def test_available_models_tier_tl_serial_and_cal_merge() -> None:
    from backend.proto_utils import needs_model_label_refresh
    from backend.reducer import apply_agent_state_update, normalize_model_cal_key, parse_model_cal_dict
    from backend.views import build_local_tasks_payload
    from engine import FlowPilotEngine

    # 1) Legacy Gemini 4 calibration key normalization & deduplication
    assert normalize_model_cal_key("GEMINI 4 NEON (HIGH)") == "GEMINI NEON (HIGH)"
    assert normalize_model_cal_key("gemini-4-carbon-high") == "GEMINI-CARBON-HIGH"
    assert normalize_model_cal_key("GEMINI 3.8 FLASH") == "GEMINI 3.8 FLASH"
    assert normalize_model_cal_key("CLAUDE OPUS 5.5 (LOW)") == "CLAUDE OPUS 5.5 (LOW)"

    raw_cal = {
        "v": 1,
        "models": {
            "GEMINI 4 NEON (HIGH)": {"think": 4.74, "resp": 1.39, "updatedAt": 100.0},
            "GEMINI NEON (HIGH)": {"think": 5.46, "updatedAt": 200.0},
            "GEMINI 4 CARBON (MEDIUM)": {"think": 3.65, "resp": 1.38, "updatedAt": 150.0},
            "CLAUDE OPUS 5.5 (LOW)": {"resp": 1.87, "updatedAt": 180.0},
        },
    }
    parsed_cal = parse_model_cal_dict(raw_cal)
    assert "GEMINI 4 NEON (HIGH)" not in parsed_cal
    assert "GEMINI 4 CARBON (MEDIUM)" not in parsed_cal
    assert parsed_cal["GEMINI NEON (HIGH)"]["think"] == 5.46
    assert parsed_cal["GEMINI NEON (HIGH)"]["resp"] == 1.39
    assert parsed_cal["GEMINI CARBON (MEDIUM)"]["think"] == 3.65
    assert parsed_cal["CLAUDE OPUS 5.5 (LOW)"]["resp"] == 1.87

    with tempfile.TemporaryDirectory() as td:
        old_pd = os.environ.get("PLUGIN_DATA")
        old_ls = os.environ.get("ANTIGRAVITY_LS_ADDRESS")
        os.environ["PLUGIN_DATA"] = td
        os.environ["ANTIGRAVITY_LS_ADDRESS"] = "127.0.0.1:9"
        try:
            cal_file = Path(td) / "model_calibration.json"
            cal_file.write_text(json.dumps(raw_cal), encoding="utf-8")

            eng = FlowPilotEngine()
            disk_after = json.loads(cal_file.read_text("utf-8"))["models"]
            assert "GEMINI 4 NEON (HIGH)" not in disk_after
            assert "GEMINI NEON (HIGH)" in disk_after
            assert "GEMINI CARBON (MEDIUM)" in disk_after

            # 2) GetAvailableModels syncs tiered placeholders, thinkingLevel, and tierAlias without false UI positives
            def fake_rpc(method: str, body: dict, timeout: float = 2.0, allow_retry: bool = True) -> dict:
                if method == "GetCascadeModelConfigData":
                    return {
                        "defaultOverrideModelConfig": {
                            "modelOrAlias": {"model": "MODEL_PLACEHOLDER_UI_CARBON_H"}
                        },
                        "clientModelConfigs": [
                            {
                                "label": "Gemini Carbon (High)",
                                "modelId": "gemini-4-carbon-high",
                                "modelOrAlias": {"model": "MODEL_PLACEHOLDER_UI_CARBON_H"},
                                "maxTokens": 512000,
                            },
                            {
                                "label": "Gemini Helium (XHigh)",
                                "modelId": "gemini-helium-xhigh",
                                "modelOrAlias": {"model": "MODEL_PLACEHOLDER_UI_HELIUM_XH"},
                                "maxTokens": 512000,
                            },
                            {
                                "label": "Gemini 3.5 Flash Lite",
                                "modelId": "gemini-3.5-flash-lite",
                                "modelOrAlias": {"model": "MODEL_PLACEHOLDER_UI_FLITE"},
                                "maxTokens": 512000,
                            },
                        ],
                    }
                if method == "GetAvailableModels":
                    return {
                        "defaultAgentModelId": "gemini-4-carbon-high",
                        "tieredModelIds": {
                            "flashLite": ["gemini-3.5-flash-lite"],
                            "flash": ["gemini-4-hydrogen-tiered-high", "gemini-3.8-flash-tiered"],
                            "pro": ["gemini-helium-tiered-xhigh", "gemini-4-hydrogen-tiered-xhigh"],
                        },
                        "models": {
                            "gemini-4-carbon-high": {
                                "displayName": "Gemini Carbon (High)",
                                "model": "MODEL_PLACEHOLDER_UI_CARBON_H",
                                "maxTokens": 1048576,
                                "thinkingLevel": 3,
                            },
                            "gemini-helium-xhigh": {
                                "displayName": "Gemini Helium (XHigh)",
                                "model": "MODEL_PLACEHOLDER_UI_HELIUM_XH",
                                "maxTokens": 1048576,
                                "thinkingLevel": 100,
                            },
                            "gemini-helium-tiered-xhigh": {
                                "displayName": "Gemini Helium (XHigh)",
                                "model": "MODEL_PLACEHOLDER_TIERED_PRO",
                                "maxTokens": 1048576,
                                "thinkingLevel": 100,
                            },
                            "gemini-4-hydrogen-tiered-high": {
                                "displayName": "Gemini Hydrogen (High)",
                                "model": "MODEL_PLACEHOLDER_TIERED_FLASH",
                                "maxTokens": 1048576,
                                "thinkingLevel": 3,
                            },
                            "gemini-3.5-flash-lite": {
                                "displayName": "Gemini 3.5 Flash Lite",
                                "model": "MODEL_PLACEHOLDER_UI_FLITE",
                                "maxTokens": 1048576,
                                "thinkingLevel": 1,
                            },
                        },
                    }
                return {}

            eng.rpc_call = fake_rpc  # type: ignore[method-assign]
            eng._sync_models_if_needed(force=True)

            pro_lbl = eng._resolve_model_label("MODEL_PLACEHOLDER_TIERED_PRO", "", "")
            assert pro_lbl == "Gemini Helium (XHigh)", f"Unexpected tiered pro label: {pro_lbl!r}"
            assert needs_model_label_refresh(pro_lbl) is False

            with eng._lock:
                # Tiered pro enum gets tierAlias='pro' and thinkingLevel=100
                assert eng._resolve_model_tier_alias_locked("MODEL_PLACEHOLDER_TIERED_PRO", "") == "pro"
                assert eng._resolve_model_thinking_level_locked("MODEL_PLACEHOLDER_TIERED_PRO", "") == 100
                # Tiered flash enum gets tierAlias='flash' and thinkingLevel=3
                assert eng._resolve_model_tier_alias_locked("MODEL_PLACEHOLDER_TIERED_FLASH", "") == "flash"
                assert eng._resolve_model_thinking_level_locked("MODEL_PLACEHOLDER_TIERED_FLASH", "") == 3
                # UI dropdown Helium XHigh shares displayName, so it must NOT get false tierAlias, but keeps TL=100
                assert eng._resolve_model_tier_alias_locked("MODEL_PLACEHOLDER_UI_HELIUM_XH", "gemini-helium-xhigh") == ""
                assert eng._resolve_model_thinking_level_locked("MODEL_PLACEHOLDER_UI_HELIUM_XH", "") == 100
                # UI dropdown Carbon High and Flash Lite have zero tierAlias and TL < 100
                assert eng._resolve_model_tier_alias_locked("MODEL_PLACEHOLDER_UI_CARBON_H", "") == ""
                assert eng._resolve_model_thinking_level_locked("MODEL_PLACEHOLDER_UI_CARBON_H", "") == 3
                assert eng._resolve_model_tier_alias_locked("MODEL_PLACEHOLDER_UI_FLITE", "") == ""
                # UI maxTokens (512000) is preserved over GetAvailableModels raw 1048576, while tiered gets 1048576
                assert eng._resolve_model_max_tokens_locked("MODEL_PLACEHOLDER_UI_CARBON_H", "", "") == 512000
                assert eng._resolve_model_max_tokens_locked("MODEL_PLACEHOLDER_TIERED_PRO", "", "") == 1048576

            # 3) Multi-tool serial vs parallel batch detection & payload exposure
            cid = "conv-tier-serial"
            now_ts = time.time()
            eng._trajectories[cid] = {
                "summary": "Tier & serial diagnostic test",
                "status": "CASCADE_RUN_STATUS_IDLE",
                "lastModifiedTime": "2027-01-01T04:00:00Z",
            }
            eng._ls_seen_cids[cid] = now_ts
            # Turn 1: two read_file steps with identical createdAt (PENDING) but non-overlapping startedAt -> completedAt
            upd_serial = {
                "status": "CASCADE_RUN_STATUS_IDLE",
                "fullyIdle": True,
                "executorMetadatasUpdate": {
                    "indices": [0],
                    "executorMetadatas": [
                        {"cascadeConfig": {"plannerConfig": {"planModel": "MODEL_PLACEHOLDER_TIERED_PRO"}}}
                    ],
                    "totalLength": 1,
                },
                "mainTrajectoryUpdate": {
                    "stepsUpdate": {
                        "indices": [0, 1, 2, 3],
                        "steps": [
                            {"type": "CORTEX_STEP_TYPE_USER_INPUT", "status": "CORTEX_STEP_STATUS_DONE", "metadata": {}},
                            {
                                "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                                "status": "CORTEX_STEP_STATUS_DONE",
                                "metadata": {"generatorModel": "MODEL_PLACEHOLDER_TIERED_PRO"},
                                "plannerResponse": {"response": "Reading files"},
                            },
                            {
                                "type": "CORTEX_STEP_TYPE_READ_FILE",
                                "status": "CORTEX_STEP_STATUS_DONE",
                                "metadata": {
                                    "toolCall": {"name": "read_file"},
                                    "createdAt": "2027-01-01T04:00:01.000Z",
                                    "startedAt": "2027-01-01T04:00:01.010Z",
                                    "completedAt": "2027-01-01T04:00:01.030Z",
                                },
                            },
                            {
                                "type": "CORTEX_STEP_TYPE_READ_FILE",
                                "status": "CORTEX_STEP_STATUS_DONE",
                                "metadata": {
                                    "toolCall": {"name": "read_file"},
                                    "createdAt": "2027-01-01T04:00:01.001Z",
                                    "startedAt": "2027-01-01T04:00:01.032Z",
                                    "completedAt": "2027-01-01T04:00:01.055Z",
                                },
                            },
                        ],
                        "totalLength": 4,
                    }
                },
            }
            apply_agent_state_update(eng, cid, upd_serial, is_initial_snapshot=True, from_live_stream=True)
            snap1 = build_local_tasks_payload(eng)
            t1 = next(x for x in snap1["tasks"] if x["conversationId"] == cid)
            assert t1["modelLabel"] == "Gemini Helium (XHigh)"
            assert t1["tierAlias"] == "pro"
            assert t1["thinkingLevel"] == 100
            assert t1["serialToolExec"] is True

            # Turn 2: client fixed parallel execution -> overlapping startedAt -> completedAt clears serialToolExec
            upd_parallel = {
                "status": "CASCADE_RUN_STATUS_IDLE",
                "fullyIdle": True,
                "mainTrajectoryUpdate": {
                    "stepsUpdate": {
                        "indices": [4, 5, 6],
                        "steps": [
                            {
                                "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                                "status": "CORTEX_STEP_STATUS_DONE",
                                "metadata": {"generatorModel": "MODEL_PLACEHOLDER_TIERED_PRO"},
                                "plannerResponse": {"response": "Reading files concurrently"},
                            },
                            {
                                "type": "CORTEX_STEP_TYPE_READ_FILE",
                                "status": "CORTEX_STEP_STATUS_DONE",
                                "metadata": {
                                    "toolCall": {"name": "read_file"},
                                    "createdAt": "2027-01-01T04:00:05.000Z",
                                    "startedAt": "2027-01-01T04:00:05.010Z",
                                    "completedAt": "2027-01-01T04:00:05.060Z",
                                },
                            },
                            {
                                "type": "CORTEX_STEP_TYPE_READ_FILE",
                                "status": "CORTEX_STEP_STATUS_DONE",
                                "metadata": {
                                    "toolCall": {"name": "read_file"},
                                    "createdAt": "2027-01-01T04:00:05.001Z",
                                    "startedAt": "2027-01-01T04:00:05.012Z",
                                    "completedAt": "2027-01-01T04:00:05.058Z",
                                },
                            },
                        ],
                        "totalLength": 7,
                    }
                },
            }
            apply_agent_state_update(eng, cid, upd_parallel, is_initial_snapshot=False, from_live_stream=True)
            snap2 = build_local_tasks_payload(eng)
            t2 = next(x for x in snap2["tasks"] if x["conversationId"] == cid)
            assert t2["serialToolExec"] is False, "Overlapping sync tool batch must clear serialToolExec"
        finally:
            if old_pd is None:
                os.environ.pop("PLUGIN_DATA", None)
            else:
                os.environ["PLUGIN_DATA"] = old_pd
            if old_ls is None:
                os.environ.pop("ANTIGRAVITY_LS_ADDRESS", None)
            else:
                os.environ["ANTIGRAVITY_LS_ADDRESS"] = old_ls


def main() -> int:
    cases = _load_fixtures()["cases"]
    tests = [
        ("version_single_source", lambda: test_version_single_source()),
        ("cold_start_backoff", lambda: test_cold_start_backoff(cases)),
        ("cache_exemption_accuracy", lambda: test_cache_exemption_accuracy(cases)),
        ("long_think_and_overthinking", lambda: test_long_think_and_overthinking(cases)),
        ("native_execution_status_and_canary", lambda: test_native_execution_status_and_canary(cases)),
        ("json_patch_roundtrip_and_desync", lambda: test_json_patch_roundtrip_and_desync()),
        ("topology_config_seam", lambda: test_topology_config_seam()),
        ("resolve_app_data_dir", lambda: test_resolve_app_data_dir()),
        ("parallel_and_subagent_waiting_approval", lambda: test_parallel_and_subagent_waiting_approval(cases)),
        ("protocol_alignment_bg_idx_token_type_and_placeholder_guard", lambda: test_protocol_alignment_bg_idx_token_type_and_placeholder_guard(cases)),
        ("fast_io_mcp_uri_and_rg", lambda: test_fast_io_mcp_uri_and_rg()),
        ("jetbox_partial_getall_merge_and_delete", lambda: test_jetbox_partial_getall_merge_and_delete()),
        ("swarm_roster_ls_start_ts_guard", lambda: test_swarm_roster_ls_start_ts_guard()),
        ("stream_executor_metadatas_update_and_canary", lambda: test_stream_executor_metadatas_update_and_canary()),
        ("sse_since_rev_and_hint_cid_isolation", lambda: test_sse_since_rev_and_hint_cid_isolation()),
        ("default_hud_enabled_fresh_install", lambda: test_default_hud_enabled_fresh_install()),
        ("jetbox_fs_convergence_and_ntfs_wal_filter", lambda: test_jetbox_fs_convergence_and_ntfs_wal_filter()),
        ("enums_canary_and_distill_waiting_steps", lambda: test_enums_canary_and_distill_waiting_steps()),
        ("swarm_roster_model_switch_sync", lambda: test_swarm_roster_model_switch_sync()),
        ("install_python_priority_and_sort_order", lambda: test_install_python_priority_and_sort_order()),
        ("bg_script_30min_continuous_silence_threshold", lambda: test_bg_script_30min_continuous_silence_threshold()),
        ("cli_source_summary_not_purged_without_desktop_db", lambda: test_cli_source_summary_not_purged_without_desktop_db()),
        ("helium_and_versionless_gemini_model_labels", lambda: test_helium_and_versionless_gemini_model_labels()),
        ("available_models_tier_tl_serial_and_cal_merge", lambda: test_available_models_tier_tl_serial_and_cal_merge()),
    ]
    passed = 0
    for name, fn in tests:
        fn()
        print(f"[PASS] {name}")
        passed += 1
    print(f"[replay_fixture] ALL {passed}/{len(tests)} PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
