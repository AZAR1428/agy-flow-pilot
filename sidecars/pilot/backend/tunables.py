#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Centralized tunables, defaults, and status constants for Flow Pilot v4.0.0."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Tunables:
    """Single source of truth for telemetry thresholds, polling cadences, and calibration bounds."""

    # Stream pool & tracking limits
    MAX_ACTIVE_STREAMS: int = 24
    MAX_SNAPSHOT_ROOTS: int = 24
    MAX_TRACKED_ROOTS: int = 128
    MAX_BG_SCAN_ROOTS: int = 16
    MAX_SUB_BG_SCAN: int = 12
    MAX_WARM_SUB_STREAMS: int = 4
    WARM_SUB_WINDOW_SEC: float = 300.0

    # Retention & disk state limits
    BG_SCAN_RECENT_WINDOW_SEC: float = 86400.0
    IDLE_RECENT_WINDOW_SEC: float = 86400.0
    RECENT_HOLD_SEC: float = 180.0
    MAX_RECENT_CARDS: int = 2
    DISK_STATE_TTL_SEC: float = 7 * 86400.0
    LS_ABSENT_STATE_TTL_SEC: float = 86400.0
    MAX_DISK_STATE_FILES: int = 64

    # Token estimator calibration bounds
    MAX_MODEL_CALIBRATIONS: int = 32
    MODEL_CAL_PERSIST_INTERVAL_SEC: float = 15.0
    CAL_OVERALL_BOUNDS: tuple[float, float] = (0.55, 3.20)
    CAL_THINK_BOUNDS: tuple[float, float] = (0.70, 10.0)
    CAL_RESP_BOUNDS: tuple[float, float] = (0.55, 3.20)

    # Prompt cache TTL exemption
    IDLE_CACHE_EXEMPT_SEC: float = 300.0
    IDLE_CACHE_EXEMPT_BY_PROVIDER: dict[str, float] = field(
        default_factory=lambda: {
            "claude": 300.0,
            "anthropic": 300.0,
            "sonnet": 300.0,
            "opus": 300.0,
            "haiku": 300.0,
            "gemini": 300.0,
            "google": 300.0,
            "flash": 300.0,
            "openai": 300.0,
            "gpt": 300.0,
            "default": 300.0,
        }
    )

    # Long-think & overthinking detection
    THINK_SILENT_WARN_SEC: float = 15.0
    THINK_SILENCE_ZERO_SEC: float = 90.0
    GEN_SILENCE_ZERO_SEC: float = 12.0
    THINK_DECAY_GRACE_SEC: float = 5.5
    GEN_DECAY_GRACE_SEC: float = 3.5
    OVERTHINK_SHARE_PCT: float = 80.0
    OVERTHINK_MIN_TOKENS: int = 3500

    # Cold-start RPC backoff & Jetbox summary push
    COLD_START_BACKOFF_STEPS: tuple[float, ...] = (0.5, 1.0, 2.0, 5.0)
    JETBOX_FALLBACK_POLL_SEC: float = 60.0
    JETBOX_RECONNECT_STEPS: tuple[float, ...] = (0.5, 1.0, 2.0, 5.0, 10.0)

    # Periodic sync & filesystem watch intervals
    SYNC_ACTIVE_INTERVAL_SEC: float = 8.0
    SYNC_UNSTREAMED_ACTIVE_INTERVAL_SEC: float = 2.0
    SYNC_IDLE_INTERVAL_SEC: float = 15.0
    SYNC_FS_MIN_INTERVAL_SEC: float = 1.5
    SYNC_FS_WAKE_MIN_INTERVAL_SEC: float = 2.0
    NEW_CONV_DB_GRACE_SEC: float = 15.0
    NEW_ZERO_STEP_DB_GRACE_SEC: float = 30.0

    # Stream / SQLite timeouts & framing
    STREAM_READ_TIMEOUT_SEC: float = 660.0
    PLANNER_CREATED_TS_MAX_AGE_SEC: float = 780.0
    SQLITE_READ_TIMEOUT_SEC: float = 0.15
    LARGE_FRAME_BYTES: int = 262_144

    # SSE JSON Patch & Command Bus
    SSE_PATCH_MAX_RATIO: float = 0.65
    SSE_RING_BUFFER_SIZE: int = 16
    SSE_CMD_KEEPALIVE_SEC: float = 25.0

    # HUD topology memory limit
    HUD_POSITIONS_BY_TOPOLOGY_MAX: int = 16

    def idle_cache_exempt_sec_for_model(self, model_str: str = "") -> float:
        low = (model_str or "").strip().lower()
        if low:
            for key, sec in self.IDLE_CACHE_EXEMPT_BY_PROVIDER.items():
                if key != "default" and key in low:
                    return float(sec)
        return float(self.IDLE_CACHE_EXEMPT_SEC)


TUNABLES = Tunables()

DEFAULT_CONTEXT_MAX_TOKENS = 512000

SAFE_CID_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-")

INTENTIONAL_WAIT_TOOLS = frozenset(
    {
        "swarm_wait",
        "ask_question",
        "invoke_subagent",
        "schedule",
        "run_workflow",
        "ask_permission",
        "ask_custom_permission",
        "wait",
        "notify_user",
        "browser_subagent",
        "command_status",
        "call_mcp_tool",
        "search_web",
        "read_url_content",
        "generate_image",
        "subagent",
        "swarm",
        "browser",
    }
)

ACTIVE_ROOT_STATUSES = frozenset({"RUNNING", "WAITING_FOR_USER", "QUEUED"})
ACTIVE_SUBAGENT_STATUSES = frozenset({"RUNNING", "WAITING_FOR_USER", "QUEUED", "CANCELLING"})
ACTIVE_PLANNER_STEP_STATUSES = frozenset(
    {
        "CORTEX_STEP_STATUS_GENERATING",
        "CORTEX_STEP_STATUS_RUNNING",
        "CORTEX_STEP_STATUS_PENDING",
        "GENERATING",
        "RUNNING",
        "PENDING",
    }
)

SPEED_PHASE_LABELS: dict[str, str] = {
    "waiting_ttft": "等待首字",
    "thinking": "思考中",
    "generating": "输出中",
    "tool_calls": "工具调用",
    "idle": "最近一轮",
}

DEFAULT_HUD_CONFIG: dict[str, Any] = {
    "enabled": False,
    "viewMode": "icon",
    "alwaysOnTop": True,
    "idleAutoIcon": True,
    "edgeAutoHide": True,
    "edgeDock": "none",
    "opacity": 0.96,
    "width": 388,
    "customHeight": None,
    "x": None,
    "y": None,
    "physX": None,
    "physY": None,
    "anchorCorner": "top-right",
    "positionsByTopology": {},
    "pinnedIds": [],
    "hiddenIds": [],
    "clearIdleBeforeTs": 0.0,
}

DEFAULT_FAST_IO_CONFIG: dict[str, Any] = {}

DEFAULT_FAST_IO_STATS: dict[str, Any] = {
    "grepCalls": 0,
    "globCalls": 0,
    "outlineCalls": 0,
    "totalCalls": 0,
    "filesScanned": 0,
    "rgCalls": 0,
}

NORMAL_TERM_KEYWORDS: tuple[str, ...] = (
    "TERMINAL_CUSTOM_HOOK",
    "NO_TOOL_CALL",
    "USER_CANCELED",
    "USER_CANCELLED",
    "COMPLETED",
)
ANOMALY_TERM_KEYWORDS: tuple[str, ...] = (
    "ERROR",
    "INTERRUPT",
    "DEADLINE",
    "TIMEOUT",
    "QUOTA",
    "EXCEED",
    "PANIC",
    "ABORT",
    "FAIL",
    "EOF",
)
SERVER_RESTART_EXEMPT_KEYWORDS: tuple[str, ...] = (
    "interrupted due to server shutdown",
    "server shutdown",
    "server restart",
)
GENUINE_STREAM_DROP_KEYWORDS: tuple[str, ...] = (
    "stream was interrupted",
    "unexpected eof",
    "connection reset",
    "wsarecv",
    "broken pipe",
    "stream closed unexpectedly",
)
