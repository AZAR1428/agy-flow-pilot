#!/usr/bin/env python3
"""Deterministic replay & unit verification harness for Flow Pilot v4.0.0.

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
    assert ver_file == "4.0.0", f"Unexpected VERSION: {ver_file!r}"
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

            # Subagent token usage must preserve thinkingTokens!
            sub_u = build_subagent_token_usage({"idx:0": (10000, 8000, 100, 2000, 1500)})
            assert sub_u["thinkingTokens"] == 1500, f"Subagent thinkingTokens dropped: {sub_u}"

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
