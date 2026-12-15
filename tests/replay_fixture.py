#!/usr/bin/env python3
"""Deterministic replay & unit verification harness for Flow Pilot v4.1.0.

Zero third-party dependencies. Run via:
    python -S -B tests/replay_fixture.py
"""

from __future__ import annotations

import copy
import json
import os
import pathlib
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
    assert ver_file == "4.1.0", f"Unexpected VERSION: {ver_file!r}"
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
                            "ghost": {"conversation_id": sub_killed_cid, "roster_name": "ghost", "role": "worker", "phase": "KILLED", "killed": True},
                        },
                    }
                ),
                encoding="utf-8",
            )
            # Create dummy DB files so conversations are not considered removed
            for c in (root_cid, sub_wait_cid, sub_run_cid, sub_idle_roster_cid, sub_killed_cid, sub_quota_cid):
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
            assert subs_by_id[sub_idle_roster_cid]["state"] == "waiting", "Un-killed roster IDLE worker must bypass _ls_start_ts gate"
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
