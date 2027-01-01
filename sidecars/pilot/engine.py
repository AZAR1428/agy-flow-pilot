#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Modular multi-task stream telemetry & anomaly orchestrator for Flow Pilot."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import heapq
import http.client
import json
import math
import os
import struct
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Callable, Optional

from backend.ls_client import JetboxSummaryStream, LSClient, StreamWorkerHandle
from backend.proto_utils import (
    _CLAUDE_VER_RE,
    _GEMINI_FLASH_VER_RE,
    _PAREN_NAME_RE,
    _UUID_LIKE_RE,
    extract_model_max_tokens_from_config,
    extract_workspace_info,
    file_uri_to_local_path,
    finite_float,
    humanize_context_driver,
    infer_model_max_tokens,
    is_intentional_wait_step,
    loads_json_buf,
    needs_model_label_refresh,
    normalize_ls_address,
    normalize_tool_key,
    parse_iso_ts,
    query_parent_ls_start_ts,
    read_exact,
    safe_cid,
    sanitize_hud_config,
    short_run_status,
    stat_mtime_and_size,
    stat_mtime_ns,
    sum_usage_by_gm,
    to_int_safe,
    write_json_atomic,
)
from backend.reducer import (
    ConversationRuntime,
    active_planner_phase_label,
    apply_agent_state_update,
    collect_bg_step_indices_locked,
    compute_heartbeat_locked,
    compute_token_speed_locked,
    current_turn_floor_idx_locked,
    distill_large_update_bytes,
    distill_large_update_dict,
    extract_waiting_step_from_summary,
    finalize_planner_step_locked,
    find_active_bg_script_locked,
    find_foreground_running_step_locked,
    find_waiting_approval_step_locked,
    gm_key_rank,
    is_poisoned_claude_cal,
    normalize_model_cal_key,
    parse_generator_usage_items_with_steps,
    parse_model_cal_dict,
    prettify_model_slug,
    reset_active_token_speed_locked,
)
from backend.schema_canary import SchemaCanary
from backend.sqlite_fallback import diagnose_sqlite_anomaly_db, scan_sqlite_bg_script_db
from backend.tunables import (
    ACTIVE_ROOT_STATUSES,
    ACTIVE_SUBAGENT_STATUSES,
    ANOMALY_TERM_KEYWORDS,
    DEFAULT_FAST_IO_STATS,
    DEFAULT_HUD_CONFIG,
    NORMAL_TERM_KEYWORDS,
    TUNABLES,
)
from backend.views import (
    build_local_tasks_payload,
    build_task_subagents_and_swarm,
    classify_agent_kind,
    extract_title,
    is_offline_remote_cache_summary,
    is_subagent_abnormal,
    is_subagent_summary,
    resolve_root_cid,
    summary_sort_ts,
)


def _resolve_app_data_dir(env: Optional[Mapping[str, str]] = None) -> Path:
    """Resolve real Antigravity app_data_dir (parent of sidecar_data when launched by LS)."""
    src = os.environ if env is None else env
    exec_dir_raw = (src.get("ANTIGRAVITY_EXECUTABLE_DATA_DIR") or "").strip()
    exec_unverified: Optional[Path] = None
    if exec_dir_raw:
        exec_path = Path(exec_dir_raw)
        cur = exec_path
        for _ in range(8):
            if cur.name.lower() == "sidecar_data":
                parent = cur.parent
                if parent != cur:
                    if (parent / "brain").is_dir() or (parent / "conversations").is_dir():
                        return parent
                    exec_unverified = parent
                break
            if cur.parent == cur:
                break
            cur = cur.parent
        if exec_unverified is None and (
            (exec_path / "brain").is_dir() or (exec_path / "conversations").is_dir()
        ):
            return exec_path

    if explicit := (src.get("ANTIGRAVITY_SIDECAR_APP_DATA_DIR") or "").strip():
        return Path(explicit)
    if app_env := (src.get("ANTIGRAVITY_APP_DATA_DIR") or "").strip():
        return Path(app_env)
    if exec_unverified is not None:
        return exec_unverified
    return Path.home() / ".gemini" / "antigravity"


class FlowPilotEngine:
    """Modular Sidecar Telemetry Engine with Jetbox push, cold-start backoff, native retry & schema canary."""

    MAX_ACTIVE_STREAMS = TUNABLES.MAX_ACTIVE_STREAMS
    MAX_SNAPSHOT_ROOTS = TUNABLES.MAX_SNAPSHOT_ROOTS
    MAX_TRACKED_ROOTS = TUNABLES.MAX_TRACKED_ROOTS
    MAX_BG_SCAN_ROOTS = TUNABLES.MAX_BG_SCAN_ROOTS
    MAX_SUB_BG_SCAN = TUNABLES.MAX_SUB_BG_SCAN
    MAX_WARM_SUB_STREAMS = TUNABLES.MAX_WARM_SUB_STREAMS
    WARM_SUB_WINDOW_SEC = TUNABLES.WARM_SUB_WINDOW_SEC
    BG_SCAN_RECENT_WINDOW_SEC = TUNABLES.BG_SCAN_RECENT_WINDOW_SEC
    IDLE_RECENT_WINDOW_SEC = TUNABLES.IDLE_RECENT_WINDOW_SEC
    RECENT_HOLD_SEC = TUNABLES.RECENT_HOLD_SEC
    MAX_RECENT_CARDS = TUNABLES.MAX_RECENT_CARDS
    DISK_STATE_TTL_SEC = TUNABLES.DISK_STATE_TTL_SEC
    LS_ABSENT_STATE_TTL_SEC = TUNABLES.LS_ABSENT_STATE_TTL_SEC
    MAX_DISK_STATE_FILES = TUNABLES.MAX_DISK_STATE_FILES
    MAX_MODEL_CALIBRATIONS = TUNABLES.MAX_MODEL_CALIBRATIONS
    MODEL_CAL_PERSIST_INTERVAL_SEC = TUNABLES.MODEL_CAL_PERSIST_INTERVAL_SEC
    CAL_OVERALL_BOUNDS = TUNABLES.CAL_OVERALL_BOUNDS
    CAL_THINK_BOUNDS = TUNABLES.CAL_THINK_BOUNDS
    CAL_RESP_BOUNDS = TUNABLES.CAL_RESP_BOUNDS
    SYNC_ACTIVE_INTERVAL_SEC = TUNABLES.SYNC_ACTIVE_INTERVAL_SEC
    SYNC_UNSTREAMED_ACTIVE_INTERVAL_SEC = TUNABLES.SYNC_UNSTREAMED_ACTIVE_INTERVAL_SEC
    SYNC_IDLE_INTERVAL_SEC = TUNABLES.SYNC_IDLE_INTERVAL_SEC
    SYNC_FS_MIN_INTERVAL_SEC = TUNABLES.SYNC_FS_MIN_INTERVAL_SEC
    SYNC_FS_WAKE_MIN_INTERVAL_SEC = TUNABLES.SYNC_FS_WAKE_MIN_INTERVAL_SEC
    NEW_CONV_DB_GRACE_SEC = TUNABLES.NEW_CONV_DB_GRACE_SEC
    NEW_ZERO_STEP_DB_GRACE_SEC = TUNABLES.NEW_ZERO_STEP_DB_GRACE_SEC
    STREAM_READ_TIMEOUT_SEC = TUNABLES.STREAM_READ_TIMEOUT_SEC
    SQLITE_READ_TIMEOUT_SEC = TUNABLES.SQLITE_READ_TIMEOUT_SEC

    _resolve_app_data_dir = staticmethod(_resolve_app_data_dir)
    _distill_large_update_dict = staticmethod(distill_large_update_dict)

    def __init__(self, ls_instance_id: str = "") -> None:
        self._lock = threading.RLock()
        self._rev_cond = threading.Condition(self._lock)
        self._stop_event = threading.Event()
        self._sync_wake_event = threading.Event()
        self._poller_started = False
        self._on_config_change: Optional[Callable[[], None]] = None

        self.ls_address = normalize_ls_address(os.environ.get("ANTIGRAVITY_LS_ADDRESS", ""))
        self.csrf_token = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
        self.default_env_cid = os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "").strip()
        self.ls_instance_id = ls_instance_id.strip() or self._derive_ls_instance_id(self.ls_address)
        self._engine_started_at = time.time()
        self._ls_start_ts = self._discover_ls_start_ts()

        self._ls_client = LSClient(self.ls_address, self.csrf_token, self._stop_event)
        self._schema_canary = SchemaCanary()
        self._jetbox_connected = False
        self._jetbox_expect_initial = False
        self._jetbox_disconnected_at = 0.0
        self._jetbox_summaries: dict[str, dict[str, Any]] = {}
        self._jetbox_stream = JetboxSummaryStream(
            ls_client=self._ls_client,
            stop_event=self._stop_event,
            on_frame=self._on_jetbox_frame,
            on_state_change=self._on_jetbox_state_change,
        )

        self.app_data_dir = _resolve_app_data_dir()
        plugin_data_env = os.environ.get("PLUGIN_DATA", "").strip()
        self.plugin_data_dir = (
            Path(plugin_data_env) if plugin_data_env else (self.app_data_dir / "plugin_data" / "agy-flow-pilot")
        )
        self.state_dir = self.plugin_data_dir / "state"
        self.nodes_dir = self.plugin_data_dir / "nodes"
        self.config_path = self.plugin_data_dir / "config.json"
        self.fast_io_stats_path = self.plugin_data_dir / "fast_io_stats.json"
        self.model_cal_path = self.plugin_data_dir / "model_calibration.json"
        self.model_limits_path = self.plugin_data_dir / "model_context_limits.json"

        self._config_mtime_ns = 0
        self._fast_io_stats_sig: tuple[int, int] = (0, -1)
        self._fast_io_stats_cache: dict[str, Any] = dict(DEFAULT_FAST_IO_STATS)
        self.config: dict[str, Any] = {
            "stallThresholdSec": 90,
            "hud": sanitize_hud_config(None, DEFAULT_HUD_CONFIG),
        }

        self._model_labels: dict[str, str] = {}
        self._model_max_tokens: dict[str, int] = {}
        self._model_quotas: dict[str, dict[str, Any]] = {}
        self._model_thinking_levels: dict[str, int] = {}
        self._model_tier_aliases: dict[str, str] = {}
        self._model_limits_dirty = False
        self._model_limits_mtime_ns = 0
        self._last_model_limits_persist_at = 0.0
        self._default_model_id = ""
        self._last_model_sync_at = 0.0
        self._model_sync_in_flight = False

        self._trajectories: dict[str, dict[str, Any]] = {}
        self._all_ls_cids: set[str] = set()
        self._last_trajectories_sync_at = 0.0
        self._last_trajectories_attempt_at = 0.0
        self._traj_fail_streak = 0
        self._traj_sync_in_flight = False
        self._traj_sync_done_event = threading.Event()
        self._traj_sync_done_event.set()
        self._last_traj_fp: Any = None
        self._active_main_cid = ""
        self._cold_boot_hydrated = False
        self._last_gc_at = 0.0
        self._probing_cids: set[str] = set()
        self._probe_worker_busy = False
        self._raw_parent_map: dict[str, tuple[str, int]] = {}
        self._raw_all_children_by_root: dict[str, list[tuple[str, int]]] = {}
        self._probed_historical_subs: set[str] = set()
        self._child_probe_backoff: dict[str, tuple[int, float]] = {}

        self._db_seen_cids: dict[str, float] = {}
        self._ls_seen_cids: dict[str, float] = {}
        self._first_seen_at: dict[str, float] = {}
        self._known_cids: set[str] = set()
        self._checked_hints: set[str] = set()
        self._removed_cids: dict[str, float] = {}
        self._swarm_members_cache: dict[str, tuple[int, int, dict[str, dict[str, Any]]]] = {}
        self._dir_watch_sig: tuple[int, int, int] = (0, 0, 0)
        self._dir_struct_sig: int = 0
        self._dir_conv_entry_sig: Optional[int] = None
        self._dir_sum_sig: int = 0
        self._dir_unstreamed_wal_sig: int = 0
        self._pending_fs_mutation = False
        self._pending_fs_structural = False
        self._pending_fs_structural_at: float = 0.0
        self._last_jetbox_frame_at: float = 0.0

        self._runtimes: dict[str, ConversationRuntime] = {}
        self._streams: dict[str, StreamWorkerHandle] = {}
        self._poller_thread: Optional[threading.Thread] = None
        self._large_frame_lock = threading.Lock()
        self._init_conn_sem = threading.Semaphore(1)

        self._state_rev = 0
        self._last_stream_rev_bump_at = 0.0
        self._last_built_rev = 0
        self._has_built_once = False
        self._last_built_at = 0.0
        self._last_running_count = 0
        self._last_stalled_count = 0
        self._last_total_live_tps = 0.0
        self._next_recent_expiry_at = 0.0
        self._last_calm_fp: Any = None
        self._last_bg_active_tick_fp: Any = None
        self._watched_fs_sig: tuple[int, int, int, int, int] = (0, 0, 0, 0, 0)
        self._watched_conv_entry_sig = 0
        self._conv_dir_ns = -1
        self._conv_entry_sig_cache = 0
        self._log_fresh_cache: dict[tuple[str, int, str, int], tuple[float, float, bool]] = {}
        self._model_calibrations: dict[str, dict[str, float]] = {}
        self._model_cal_dirty = False
        self._model_cal_mtime_ns = 0
        self._last_model_cal_persist_at = 0.0
        self._load_model_calibrations(force=True)
        self._load_model_context_limits(force=True)

    # ------------------------------------------------------------------
    # Lifecycle & Revision Signaling
    # ------------------------------------------------------------------

    def set_config_change_callback(self, cb: Optional[Callable[[], None]]) -> None:
        self._on_config_change = cb

    def _bump_rev_locked(self) -> int:
        self._state_rev += 1
        self._rev_cond.notify_all()
        return self._state_rev

    def bump_rev(self) -> int:
        with self._lock:
            return self._bump_rev_locked()

    def get_rev(self) -> int:
        with self._lock:
            return self._state_rev

    def wake_sse_waiters(self) -> None:
        with self._rev_cond:
            self._rev_cond.notify_all()

    def wait_for_rev_change(
        self,
        last_rev: int,
        timeout: float = 20.0,
        stop_check: Optional[Callable[[], bool]] = None,
    ) -> tuple[int, bool]:
        deadline = time.monotonic() + max(0.05, float(timeout))
        with self._rev_cond:
            while (
                not self._stop_event.is_set()
                and not (stop_check is not None and stop_check())
                and self._state_rev == last_rev
            ):
                rem = deadline - time.monotonic()
                if rem <= 0.0:
                    break
                self._rev_cond.wait(timeout=rem)
            stopped = self._stop_event.is_set() or bool(stop_check is not None and stop_check())
            return self._state_rev, stopped

    @staticmethod
    def _derive_ls_instance_id(ls_addr: str) -> str:
        if ls_addr and ":" in ls_addr and (tail := ls_addr.rsplit(":", 1)[1].strip()).isdigit():
            return f"ls_{tail}"
        return f"ls_{ls_addr}" if (ls_addr and ls_addr.isdigit()) else f"ls_pid_{os.getpid()}"

    def _discover_ls_start_ts(self) -> float:
        if env_ts := finite_float(os.environ.get("ANTIGRAVITY_LS_START_TS")):
            if 1_600_000_000.0 < env_ts <= time.time() + 60.0:
                return float(env_ts)
        if self.ls_address:
            if p_ts := query_parent_ls_start_ts():
                return p_ts
        return self._engine_started_at

    def start(self) -> None:
        self._load_config_safe(force=True)
        with self._lock:
            if self._poller_started:
                return
            self._poller_started = True
            self._engine_started_at = time.time()
            self._ls_start_ts = self._discover_ls_start_ts()
        if self.ls_address:
            self._jetbox_stream.start()
        self._poller_thread = threading.Thread(target=self._background_loop, name="flow-pilot-watchdog", daemon=True)
        self._poller_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._sync_wake_event.set()
        self._jetbox_stream.stop()
        with self._rev_cond:
            self._rev_cond.notify_all()
        with self._lock:
            self._poller_started = False
            handles = list(self._streams.values())
            self._streams.clear()
            dirty_cids = [
                cid
                for cid, rt in self._runtimes.items()
                if rt.dirty_state
                and cid not in self._raw_parent_map
                and not is_subagent_summary(cid, self._trajectories.get(cid) or {})
            ]
        for h in handles:
            h.stop()
        self._ls_client.close_all()
        for cid in dirty_cids:
            try:
                self._persist_runtime_state(cid)
            except Exception:
                pass
        try:
            self._persist_model_calibrations(force=True)
        except Exception:
            pass
        try:
            self._persist_model_context_limits(force=True)
        except Exception:
            pass

    def rpc_call(
        self,
        method: str,
        payload: Optional[dict[str, Any]] = None,
        timeout: float = 4.0,
        allow_retry: bool = True,
    ) -> dict[str, Any]:
        return self._ls_client.rpc_call(method, payload=payload, timeout=timeout, allow_retry=allow_retry)

    # ------------------------------------------------------------------
    # Fast Filesystem Watch & Monotonic Short-Circuit Protocol
    # ------------------------------------------------------------------

    def _compute_fast_fs_sig_ext(self) -> tuple[tuple[int, int, int, int, int], int, bool]:
        conv_dir = self.app_data_dir / "conversations"
        conv_ns = stat_mtime_ns(str(conv_dir))
        sum_db_str = str(self.app_data_dir / "conversation_summaries.db")
        sum_ns = stat_mtime_ns(sum_db_str) ^ (stat_mtime_ns(sum_db_str + "-wal") << 1)
        with self._lock:
            streamed_set = set(self._streams.keys())
            wal_cids: list[str] = []
            seen_w: set[str] = set()
            for scid in streamed_set:
                if scid and scid not in seen_w:
                    seen_w.add(scid)
                    wal_cids.append(scid)
                    if len(wal_cids) >= 16:
                        break
            if len(wal_cids) < 16 and self._active_main_cid and self._active_main_cid not in seen_w:
                seen_w.add(self._active_main_cid)
                wal_cids.append(self._active_main_cid)
            if len(wal_cids) < 16 and self._runtimes:
                ranked_rt = sorted(
                    (
                        (1 if rt.composite_running else 0, rt.sort_ts or rt.last_modified_at, rcid)
                        for rcid, rt in self._runtimes.items()
                        if rcid not in seen_w
                    ),
                    key=lambda x: (x[0], x[1]),
                    reverse=True,
                )
                for _, _, rcid in ranked_rt[: max(0, 16 - len(wal_cids))]:
                    seen_w.add(rcid)
                    wal_cids.append(rcid)
            if len(wal_cids) < 16 and self._trajectories:
                ranked_tr = sorted(
                    (
                        (summary_sort_ts(s), tcid)
                        for tcid, s in self._trajectories.items()
                        if isinstance(s, dict) and tcid not in seen_w
                    ),
                    key=lambda x: x[0],
                    reverse=True,
                )
                for _, tcid in ranked_tr[: max(0, 16 - len(wal_cids))]:
                    seen_w.add(tcid)
                    wal_cids.append(tcid)
        wal_sig = 0
        unstreamed_wal_sig = 0
        for w_cid in wal_cids:
            w_ns, w_sz = stat_mtime_and_size(str(conv_dir / f"{safe_cid(w_cid)}.db-wal"))
            if w_ns > 0 or w_sz > 0:
                h = (hash(w_cid) & 0x7FFFFFFF) ^ w_ns ^ (w_sz << 16)
                wal_sig ^= h
                if w_cid not in streamed_set:
                    unstreamed_wal_sig ^= h
        cfg_ns = stat_mtime_ns(str(self.config_path))
        fio_ns = stat_mtime_ns(str(self.fast_io_stats_path))
        return (conv_ns, sum_ns, cfg_ns, fio_ns, wal_sig), unstreamed_wal_sig, bool(streamed_set)

    def _compute_fast_fs_sig(self) -> tuple[int, int, int, int, int]:
        return self._compute_fast_fs_sig_ext()[0]

    _TRANSIENT_CONV_SUFFIXES = ("-wal", "-shm", "-journal", ".tmp", ".bak", ".lock")

    def _compute_conv_entry_sig(self, conv_dir_ns: Optional[int] = None) -> int:
        conv_dir_str = str(self.app_data_dir / "conversations")
        dir_ns = stat_mtime_ns(conv_dir_str) if conv_dir_ns is None else conv_dir_ns
        with self._lock:
            if dir_ns == self._conv_dir_ns and self._conv_dir_ns >= 0:
                return self._conv_entry_sig_cache
        acc = 0
        try:
            with os.scandir(conv_dir_str) as it:
                for e in it:
                    nm = e.name
                    if nm.startswith(".") or nm.lower().endswith(self._TRANSIENT_CONV_SUFFIXES):
                        continue
                    acc = (acc + 1) ^ (hash(nm) & 0x7FFFFFFF)
        except OSError:
            pass
        with self._lock:
            self._conv_dir_ns = dir_ns
            self._conv_entry_sig_cache = acc
        return acc

    def _effective_fs_min_interval_locked(
        self, now: float, has_unstreamed_active: Optional[bool] = None
    ) -> float:
        jetbox_steady = bool(self._jetbox_connected and not self._jetbox_expect_initial)
        if not jetbox_steady:
            return self.SYNC_FS_MIN_INTERVAL_SEC if self._pending_fs_structural else self.SYNC_FS_WAKE_MIN_INTERVAL_SEC
        if has_unstreamed_active is None:
            has_unstreamed_active = any(
                (rt.composite_running or rt.ts_active_step_idx >= 0) and rcid not in self._streams
                for rcid, rt in self._runtimes.items()
            )
        if has_unstreamed_active:
            return self.SYNC_FS_WAKE_MIN_INTERVAL_SEC
        if (
            self._pending_fs_structural
            and self._pending_fs_structural_at > 0.0
            and self._last_jetbox_frame_at < self._pending_fs_structural_at
        ):
            if (now - self._pending_fs_structural_at) >= 3.0:
                return self.SYNC_FS_MIN_INTERVAL_SEC
            if self._last_trajectories_sync_at > 0.0:
                target_interval = max(
                    self.SYNC_FS_MIN_INTERVAL_SEC,
                    (self._pending_fs_structural_at + 3.0) - self._last_trajectories_sync_at,
                )
                return min(TUNABLES.JETBOX_FALLBACK_POLL_SEC, target_interval)
        return TUNABLES.JETBOX_FALLBACK_POLL_SEC

    def can_short_circuit_tasks(self, since_rev: int, hint_conversation_id: str = "") -> bool:
        if since_rev <= 0:
            return False
        now = time.time()
        with self._lock:
            if not self._has_built_once or since_rev != self._state_rev:
                return False
            hint = (hint_conversation_id or "").strip()
            if hint and hint not in self._known_cids and hint not in self._checked_hints:
                return False
            if self._next_recent_expiry_at > 0.0 and now >= self._next_recent_expiry_at:
                return False
            any_decoding = any(
                rt.ts_active_step_idx >= 0 and rt.ts_phase != "waiting_ttft" for rt in self._runtimes.values()
            )
            any_active = (
                self._last_running_count > 0
                or self._last_total_live_tps > 0.0
                or any_decoding
                or any(
                    rt.composite_running or rt.ts_active_step_idx >= 0 or rt.db_bg_script is not None
                    for rt in self._runtimes.values()
                )
            )
            built_age = now - self._last_built_at
            if any_active:
                max_age = 0.50 if (any_decoding or self._last_total_live_tps > 0.0) else 1.50
                if built_age < 0.0 or built_age >= max_age:
                    return False
            elif self._last_stalled_count > 0:
                if built_age < 0.0 or built_age >= 1.5:
                    return False
            if self._pending_fs_mutation:
                fs_min = self._effective_fs_min_interval_locked(now)
                if (now - self._last_trajectories_sync_at) >= fs_min:
                    self._sync_wake_event.set()
                    return False
            if not self._poller_started and self.ls_address:
                sync_cap = self.SYNC_ACTIVE_INTERVAL_SEC if any_active else self.SYNC_IDLE_INTERVAL_SEC
                if (now - self._last_trajectories_sync_at) > sync_cap:
                    return False
            exp_fs = self._watched_fs_sig
            exp_conv_entries = self._watched_conv_entry_sig

        cur_fs = self._compute_fast_fs_sig()
        if any_active:
            if cur_fs[0] != exp_fs[0] or cur_fs[2:] != exp_fs[2:]:
                return False
        elif cur_fs != exp_fs:
            return False
        if built_age < 0.05 and self._compute_conv_entry_sig(conv_dir_ns=cur_fs[0]) != exp_conv_entries:
            return False
        return True

    def _consume_fs_mutation_signal(self) -> tuple[bool, tuple[int, int, int, int, int]]:
        fs_sig, unstreamed_wal_sig, has_streams = self._compute_fast_fs_sig_ext()
        struct_sig = fs_sig[0]
        sum_sig = fs_sig[1]
        cur_entry_sig: Optional[int] = None
        with self._lock:
            dir_mtime_changed = struct_sig != self._dir_struct_sig
            need_entry_check = dir_mtime_changed or self._dir_conv_entry_sig is None
        if need_entry_check:
            cur_entry_sig = self._compute_conv_entry_sig(conv_dir_ns=struct_sig)
        now = time.time()
        with self._lock:
            self._dir_watch_sig = (fs_sig[0], fs_sig[1], fs_sig[4])
            prev_entry_sig = self._dir_conv_entry_sig
            entry_changed = bool(
                cur_entry_sig is not None and prev_entry_sig is not None and cur_entry_sig != prev_entry_sig
            )
            unstreamed_wal_changed = unstreamed_wal_sig != self._dir_unstreamed_wal_sig
            sum_changed = sum_sig != self._dir_sum_sig
            self._dir_struct_sig = struct_sig
            if cur_entry_sig is not None:
                self._dir_conv_entry_sig = cur_entry_sig
            self._dir_unstreamed_wal_sig = unstreamed_wal_sig
            self._dir_sum_sig = sum_sig
            if entry_changed:
                self._checked_hints.clear()
                self._pending_fs_mutation = True
                self._pending_fs_structural = True
                self._pending_fs_structural_at = now
                return True, fs_sig
            if unstreamed_wal_changed or (not has_streams and sum_changed):
                self._checked_hints.clear()
                self._pending_fs_mutation = True
                return True, fs_sig
            return self._pending_fs_mutation, fs_sig

    # ------------------------------------------------------------------
    # Configuration & Fast I/O Stats
    # ------------------------------------------------------------------

    def get_config_snapshot(self) -> dict[str, Any]:
        self._load_config_safe(force=False)
        with self._lock:
            hud_copy = dict(self.config.get("hud") or DEFAULT_HUD_CONFIG)
            hud_copy["pinnedIds"] = list(hud_copy.get("pinnedIds") or [])
            hud_copy["hiddenIds"] = list(hud_copy.get("hiddenIds") or [])
            hud_copy["positionsByTopology"] = {
                str(k): dict(v)
                for k, v in (hud_copy.get("positionsByTopology") or {}).items()
                if isinstance(v, dict)
            }
            return {
                "stallThresholdSec": int(self.config.get("stallThresholdSec", 90)),
                "hud": hud_copy,
            }

    def get_fast_io_stats(self) -> dict[str, Any]:
        try:
            st = os.stat(str(self.fast_io_stats_path))
            sig = (int(st.st_mtime_ns), int(st.st_size))
        except OSError:
            return dict(DEFAULT_FAST_IO_STATS)
        with self._lock:
            if sig == self._fast_io_stats_sig:
                return dict(self._fast_io_stats_cache)
        try:
            raw = json.loads(self.fast_io_stats_path.read_text(encoding="utf-8"))
        except Exception:
            with self._lock:
                return dict(self._fast_io_stats_cache)
        if not isinstance(raw, dict):
            return dict(DEFAULT_FAST_IO_STATS)
        out = dict(DEFAULT_FAST_IO_STATS)
        for k in ("grepCalls", "globCalls", "outlineCalls", "totalCalls", "filesScanned", "rgCalls"):
            out[k] = max(0, to_int_safe(raw.get(k)))
        sum_calls = out["grepCalls"] + out["globCalls"] + out["outlineCalls"]
        if out["totalCalls"] < sum_calls:
            out["totalCalls"] = sum_calls
        with self._lock:
            changed = out != self._fast_io_stats_cache
            self._fast_io_stats_sig = sig
            self._fast_io_stats_cache = dict(out)
            if changed:
                self._bump_rev_locked()
        return out

    def _load_config_safe(self, force: bool = False) -> None:
        cfg_changed = False
        try:
            st_ns = stat_mtime_ns(str(self.config_path))
            if st_ns <= 0:
                return
            with self._lock:
                if not force and self._config_mtime_ns > 0 and st_ns == self._config_mtime_ns:
                    return
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                with self._lock:
                    prev_cfg = (
                        int(self.config.get("stallThresholdSec", 90)),
                        dict(self.config.get("hud") or {}),
                    )
                    if raw.get("stallThresholdSec") is not None:
                        self.config["stallThresholdSec"] = max(0, min(3600, int(raw["stallThresholdSec"])))
                    raw_hud = raw.get("hud") if isinstance(raw.get("hud"), dict) else {}
                    sanitized_hud = sanitize_hud_config(raw_hud, self.config.get("hud"))
                    self.config["hud"] = sanitized_hud
                    self._config_mtime_ns = st_ns
                    next_cfg = (int(self.config["stallThresholdSec"]), dict(sanitized_hud))
                    if next_cfg != prev_cfg or self._state_rev <= 0:
                        cfg_changed = True
                        self._bump_rev_locked()
        except Exception:
            return
        if cfg_changed and (cb := self._on_config_change) is not None:
            try:
                cb()
            except Exception:
                pass

    def update_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(patch, dict):
            return {"ok": True, "config": self.get_config_snapshot()}
        self._load_config_safe(force=False)
        with self._lock:
            if patch.get("stallThresholdSec") is not None:
                self.config["stallThresholdSec"] = max(0, min(3600, int(patch["stallThresholdSec"])))
            hud_patch: dict[str, Any] = {}
            for src in (patch.get("hud"), patch.get("prefs")):
                if isinstance(src, dict):
                    hud_patch.update(src)
            for hk in DEFAULT_HUD_CONFIG:
                if hk in patch and hk not in hud_patch:
                    hud_patch[hk] = patch[hk]
            cur_hud = sanitize_hud_config(hud_patch, self.config.get("hud"))
            cur_hud["pinnedIds"] = list(cur_hud.get("pinnedIds") or [])[:32]
            cur_hud["hiddenIds"] = list(cur_hud.get("hiddenIds") or [])[:256]
            self.config["hud"] = cur_hud
            self._bump_rev_locked()
            snapshot = {
                "stallThresholdSec": int(self.config["stallThresholdSec"]),
                "hud": {
                    **cur_hud,
                    "pinnedIds": list(cur_hud["pinnedIds"]),
                    "hiddenIds": list(cur_hud["hiddenIds"]),
                    "positionsByTopology": {
                        str(k): dict(v) for k, v in (cur_hud.get("positionsByTopology") or {}).items()
                    },
                },
            }
        write_json_atomic(self.config_path, snapshot)
        with self._lock:
            self._config_mtime_ns = stat_mtime_ns(str(self.config_path))
        return {"ok": True, "config": snapshot}

    # ------------------------------------------------------------------
    # Archive / Deletion Detection & Purge
    # ------------------------------------------------------------------

    def _is_conversation_removed(self, cid: str, summary: Optional[dict[str, Any]], now: float) -> bool:
        if not cid or not isinstance(summary, dict):
            return True
        if any(bool(summary.get(k, False)) for k in ("killed", "deleted", "archived", "isDeleted", "isArchived")):
            return True
        ann = summary.get("annotations")
        if isinstance(ann, dict) and (bool(ann.get("archived", False)) or bool(ann.get("deleted", False))):
            return True

        src_upper = str(summary.get("source") or "").strip().upper()
        sum_app_dir = str(summary.get("appDataDir") or summary.get("app_data_dir") or "").strip()
        is_cli_source = src_upper in ("CLI", "CORTEX_TRAJECTORY_SOURCE_CLI") or src_upper.endswith("_SOURCE_CLI")
        is_external_store = is_cli_source or (
            bool(sum_app_dir)
            and sum_app_dir.rstrip("\\/").lower()
            not in (self.app_data_dir.name.lower(), str(self.app_data_dir).rstrip("\\/").lower())
        )
        if is_external_store:
            return False

        conv_dir = self.app_data_dir / "conversations"
        if not conv_dir.is_dir():
            return False
        if (conv_dir / f"{safe_cid(cid)}.db").is_file():
            with self._lock:
                self._db_seen_cids[cid] = now
                if (rt_ok := self._runtimes.get(cid)) is not None:
                    rt_ok.had_db_on_disk = True
                self._removed_cids.pop(cid, None)
            return False

        with self._lock:
            rt = self._runtimes.get(cid)
            previously_had_db = (cid in self._db_seen_cids) or bool(rt and rt.had_db_on_disk)
        if previously_had_db:
            return True

        s_stat = short_run_status(str(summary.get("status") or "IDLE"))
        if s_stat == "RUNNING" or s_stat in ACTIVE_SUBAGENT_STATUSES or bool(
            rt and (rt.composite_running or (rt.last_stream_frame_at > 0.0 and (now - rt.last_stream_frame_at) < 20.0))
        ):
            return False

        created_ts = parse_iso_ts(str(summary.get("createdTime") or ""))
        mod_ts = summary_sort_ts(summary)
        with self._lock:
            if len(self._first_seen_at) > 1024:
                self._first_seen_at.clear()
            first_seen = self._first_seen_at.setdefault(cid, now)
        ref_ts = max(created_ts, mod_ts) or first_seen
        grace_sec = (
            self.NEW_ZERO_STEP_DB_GRACE_SEC if int(summary.get("stepCount") or 0) == 0 else self.NEW_CONV_DB_GRACE_SEC
        )
        return (now - ref_ts) > grace_sec

    def is_cid_known_removed(self, cid: str) -> bool:
        if not (c := (cid or "").strip()):
            return False
        with self._lock:
            if c in self._removed_cids:
                return True
            had_db = c in self._db_seen_cids
        if had_db:
            conv_dir = self.app_data_dir / "conversations"
            if conv_dir.is_dir() and not (conv_dir / f"{safe_cid(c)}.db").is_file():
                return True
        return False

    def _resolve_child_root_locked(self, cid: str) -> str:
        if (parent_info := self._raw_parent_map.get(cid)) is not None and parent_info[0]:
            return parent_info[0]
        if isinstance(s := self._trajectories.get(cid), dict) and is_subagent_summary(cid, s):
            return resolve_root_cid(cid, self._trajectories)
        return ""

    def _purge_removed_cids_locked(
        self,
        cids_to_purge: set[str],
        explicitly_removed: set[str],
        now: float,
        still_in_ls: Optional[set[str]] = None,
    ) -> tuple[list[StreamWorkerHandle], list[Path], bool]:
        stopped_handles: list[StreamWorkerHandle] = []
        unlink_paths: list[Path] = []
        pinned_changed = False
        cur_hud = self.config.get("hud")
        cur_pinned = list((cur_hud or {}).get("pinnedIds") or [])
        cur_hidden = list((cur_hud or {}).get("hiddenIds") or [])

        for pcid in cids_to_purge:
            if not pcid:
                continue
            aged_out_only = bool(still_in_ls and pcid in still_in_ls and pcid not in explicitly_removed)
            if (handle := self._streams.pop(pcid, None)) is not None:
                handle.stop_event.set()
                stopped_handles.append(handle)
            if (dead_rt := self._runtimes.get(pcid)) is not None and dead_rt.usage_by_gm:
                p_root_cid = self._resolve_child_root_locked(pcid)
                if p_root_cid and p_root_cid not in cids_to_purge and (root_rt := self._runtimes.get(p_root_cid)) is not None:
                    summary_6 = sum_usage_by_gm(dead_rt.usage_by_gm)
                    if root_rt.archived_children_usage.get(pcid) != summary_6:
                        root_rt.archived_children_usage[pcid] = summary_6
                        root_rt.dirty_state = True
                        self._bump_rev_locked()
            self._runtimes.pop(pcid, None)
            self._known_cids.discard(pcid)
            self._first_seen_at.pop(pcid, None)
            if not aged_out_only:
                self._removed_cids[pcid] = now
            if self._active_main_cid == pcid:
                self._active_main_cid = ""
            if not aged_out_only and pcid in cur_pinned:
                cur_pinned = [x for x in cur_pinned if x != pcid]
                pinned_changed = True
            if not aged_out_only and pcid in cur_hidden:
                cur_hidden = [x for x in cur_hidden if x != pcid]
                pinned_changed = True
            if not aged_out_only:
                unlink_paths.append(self.state_dir / f"{safe_cid(pcid)}.json")

        if len(self._db_seen_cids) > 2048:
            for old_k, _ in sorted(self._db_seen_cids.items(), key=lambda kv: kv[1])[: len(self._db_seen_cids) - 1536]:
                self._db_seen_cids.pop(old_k, None)
        if len(self._removed_cids) > 256:
            for old_k, _ in sorted(self._removed_cids.items(), key=lambda kv: kv[1])[: len(self._removed_cids) - 192]:
                self._removed_cids.pop(old_k, None)
        if pinned_changed and isinstance(cur_hud, dict):
            cur_hud["pinnedIds"] = cur_pinned
            cur_hud["hiddenIds"] = cur_hidden
        return stopped_handles, unlink_paths, pinned_changed

    # ------------------------------------------------------------------
    # Model Metadata & Context Window Resolution
    # ------------------------------------------------------------------

    def _record_model_max_tokens_locked(self, max_tokens: int, *keys: str) -> None:
        iv = int(max_tokens) if max_tokens else 0
        if iv < 1024:
            return
        if len(self._model_max_tokens) > 512:
            self._model_max_tokens.clear()
        changed_persistable = False
        for raw in keys:
            s = (raw or "").strip()
            if not s or s.lower() == "auto":
                continue
            su = s.upper()
            prev = self._model_max_tokens.get(su)
            self._model_max_tokens[s] = iv
            self._model_max_tokens[su] = iv
            if prev != iv and not needs_model_label_refresh(su):
                changed_persistable = True
        if changed_persistable:
            self._model_limits_dirty = True

    def _load_model_context_limits(self, force: bool = False) -> None:
        st_ns = stat_mtime_ns(str(self.model_limits_path))
        if st_ns <= 0:
            return
        with self._lock:
            if not force and self._model_limits_mtime_ns > 0 and st_ns == self._model_limits_mtime_ns:
                return
        try:
            raw = json.loads(self.model_limits_path.read_text(encoding="utf-8"))
        except Exception:
            return
        raw_limits = raw.get("limits") if isinstance(raw, dict) and isinstance(raw.get("limits"), dict) else {}
        parsed: dict[str, int] = {}
        for k, v in raw_limits.items():
            if not isinstance(k, str):
                continue
            ks = k.strip()
            if not ks or ks.lower() == "auto" or needs_model_label_refresh(ks):
                continue
            iv = to_int_safe(v)
            if 4096 <= iv <= 10_000_000:
                parsed[ks] = iv
                parsed[ks.upper()] = iv
        with self._lock:
            self._model_limits_mtime_ns = st_ns
            for k, iv in parsed.items():
                self._model_max_tokens.setdefault(k, iv)

    def _persist_model_context_limits(self, force: bool = False) -> None:
        now = time.time()
        with self._lock:
            if not self._model_limits_dirty:
                return
            if not force and (now - self._last_model_limits_persist_at) < self.MODEL_CAL_PERSIST_INTERVAL_SEC:
                return
            clean_limits: dict[str, int] = {}
            for k, iv in self._model_max_tokens.items():
                ks = (k or "").strip().upper()
                if not ks or ks == "AUTO" or needs_model_label_refresh(ks):
                    continue
                if 4096 <= int(iv) <= 10_000_000:
                    clean_limits[ks] = int(iv)
            self._model_limits_dirty = False
            self._last_model_limits_persist_at = now
        if not clean_limits:
            return
        if len(clean_limits) > 128:
            clean_limits = dict(list(clean_limits.items())[-128:])
        write_json_atomic(self.model_limits_path, {"v": 1, "limits": clean_limits})
        new_ns = stat_mtime_ns(str(self.model_limits_path))
        with self._lock:
            self._model_limits_mtime_ns = new_ns

    def _resolve_model_max_tokens_locked(self, *candidates: str) -> int:
        expanded: list[str] = []
        seen: set[str] = set()
        for raw in candidates:
            s = (raw or "").strip()
            if not s:
                continue
            for cand in (s, s.upper()):
                if (live_val := self._model_max_tokens.get(cand)) and live_val > 0:
                    return int(live_val)
            lbl = self._model_labels.get(s) or self._model_labels.get(s.upper()) or ""
            if lbl:
                for cand in (lbl, lbl.upper()):
                    if (live_val := self._model_max_tokens.get(cand)) and live_val > 0:
                        return int(live_val)
            probe = f"{s} {lbl}" if (lbl and lbl != s) else s
            if probe not in seen:
                seen.add(probe)
                expanded.append(probe)
            if lbl and lbl not in seen:
                seen.add(lbl)
                expanded.append(lbl)
        for cand in expanded:
            inferred = infer_model_max_tokens(cand, self._model_max_tokens)
            if inferred > 0:
                return inferred
        return 0

    def _resolve_model_quota_locked(self, *candidates: str) -> Optional[dict[str, Any]]:
        for raw in candidates:
            s = (raw or "").strip()
            if not s or s.lower() == "auto":
                continue
            for cand in (s, s.upper()):
                if (q := self._model_quotas.get(cand)) is not None:
                    return dict(q)
            lbl = self._model_labels.get(s) or self._model_labels.get(s.upper()) or ""
            if lbl:
                for cand in (lbl, lbl.upper()):
                    if (q := self._model_quotas.get(cand)) is not None:
                        return dict(q)
        return None

    def _resolve_model_thinking_level_locked(self, *candidates: str) -> int:
        for raw in candidates:
            s = (raw or "").strip()
            if not s or s.lower() == "auto":
                continue
            for cand in (s, s.upper()):
                if (tl := self._model_thinking_levels.get(cand)) and tl > 0:
                    return int(tl)
        return 0

    def _resolve_model_tier_alias_locked(self, *candidates: str) -> str:
        for raw in candidates:
            s = (raw or "").strip()
            if not s or s.lower() == "auto":
                continue
            for cand in (s, s.upper()):
                if (tier := self._model_tier_aliases.get(cand)):
                    return tier
            low = s.lower()
            if "-tiered" in low or "_tiered" in low:
                return "pro" if "xhigh" in low else "flash"
        return ""

    def _sync_models_if_needed(self, force: bool = False) -> None:
        if not self.ls_address:
            return
        now = time.time()
        with self._lock:
            if self._model_sync_in_flight:
                return
            if not force and (now - self._last_model_sync_at) < 60.0:
                return
            self._model_sync_in_flight = True
        try:
            data = self.rpc_call("GetCascadeModelConfigData", {}, timeout=3.0)
            mapping: dict[str, str] = {}
            max_tokens_map: dict[str, int] = {}
            quotas_map: dict[str, dict[str, Any]] = {}
            thinking_levels_map: dict[str, int] = {}
            tier_aliases_map: dict[str, str] = {}
            ui_selectable_ids: set[str] = set()
            ui_cfg_items: list[Any] = list(data.get("clientModelConfigs") or [])
            for ui_item in ui_cfg_items:
                if not isinstance(ui_item, dict):
                    continue
                ui_moa = ui_item.get("modelOrAlias") if isinstance(ui_item.get("modelOrAlias"), dict) else {}
                ui_mid = str(ui_moa.get("model") or ui_moa.get("alias") or "").strip()
                ui_cid = str(ui_item.get("modelId") or "").strip()
                if ui_mid:
                    ui_selectable_ids.add(ui_mid.upper())
                if ui_cid:
                    ui_selectable_ids.add(ui_cid.upper())
            all_cfg_items: list[Any] = list(ui_cfg_items)
            if isinstance(bm_cfgs := data.get("battleModeModelConfigs"), list):
                all_cfg_items.extend(bm_cfgs)
            for item in all_cfg_items:
                if not isinstance(item, dict):
                    continue
                label = str(item.get("label") or "").strip()
                moa = item.get("modelOrAlias") if isinstance(item.get("modelOrAlias"), dict) else {}
                mid = str(moa.get("model") or moa.get("alias") or "").strip()
                canon_id = str(item.get("modelId") or "").strip()
                if label:
                    if mid:
                        mapping[mid] = label
                        mapping[mid.upper()] = label
                    if canon_id:
                        mapping[canon_id] = label
                        mapping[canon_id.upper()] = label
                if (item_max_tok := extract_model_max_tokens_from_config(item)) > 0:
                    for key in (mid, canon_id, label):
                        if key and key.lower() != "auto":
                            max_tokens_map[key] = item_max_tok
                            max_tokens_map[key.upper()] = item_max_tok
                q_info = item.get("quotaInfo")
                if isinstance(q_info, dict):
                    reset_time = str(q_info.get("resetTime") or "").strip()
                    rem_f = finite_float(q_info.get("remainingFraction"))
                    if rem_f is None and reset_time:
                        rem_f = 0.0
                    if rem_f is not None:
                        clamped_f = max(0.0, min(1.0, float(rem_f)))
                        q_entry = {
                            "remainingFraction": round(clamped_f, 4),
                            "remainingPct": int(round(clamped_f * 100.0)),
                            "resetTime": reset_time,
                            "isLow": bool(clamped_f <= 0.2),
                        }
                        for key in (mid, canon_id, label):
                            if key and key.lower() != "auto":
                                quotas_map[key] = q_entry
                                quotas_map[key.upper()] = q_entry

            if isinstance(grouped := data.get("groupedModels"), dict):
                for group_id, g_info in grouped.items():
                    if not isinstance(group_id, str) or not isinstance(g_info, dict):
                        continue
                    g_disp = str(g_info.get("displayName") or "").strip()
                    g_max = extract_model_max_tokens_from_config(g_info)
                    if g_disp:
                        mapping.setdefault(group_id, g_disp)
                        mapping.setdefault(group_id.upper(), g_disp)
                    if g_max > 0:
                        for k in (group_id, g_disp):
                            if k and k.lower() != "auto":
                                max_tokens_map.setdefault(k, g_max)
                                max_tokens_map.setdefault(k.upper(), g_max)
                    for lvl in g_info.get("supportedThinkingLevels") or []:
                        if not isinstance(lvl, dict):
                            continue
                        sfx = str(lvl.get("thinkingSuffix") or "").strip()
                        t_disp = str(lvl.get("thinkingDisplayName") or "").strip()
                        if sfx and g_disp:
                            var_id = f"{group_id}-{sfx}"
                            var_lbl = f"{g_disp} ({t_disp})" if t_disp else g_disp
                            mapping.setdefault(var_id, var_lbl)
                            mapping.setdefault(var_id.upper(), var_lbl)
                            l_max = extract_model_max_tokens_from_config(lvl) or g_max
                            if l_max > 0:
                                for k in (var_id, var_lbl):
                                    max_tokens_map.setdefault(k, l_max)
                                    max_tokens_map.setdefault(k.upper(), l_max)

            default_cfg = (
                data.get("defaultOverrideModelConfig")
                if isinstance(data.get("defaultOverrideModelConfig"), dict)
                else {}
            )
            default_moa = (
                default_cfg.get("modelOrAlias") if isinstance(default_cfg.get("modelOrAlias"), dict) else {}
            )
            default_id = str(default_moa.get("model") or default_moa.get("alias") or "").strip()

            avail_data: dict[str, Any] = {}
            try:
                raw_avail = self.rpc_call("GetAvailableModels", {}, timeout=3.0)
                if isinstance(raw_avail, dict):
                    avail_data = (
                        raw_avail.get("response")
                        if isinstance(raw_avail.get("response"), dict)
                        else raw_avail
                    )
            except Exception:
                avail_data = {}

            slug_to_enum: dict[str, str] = {}
            if isinstance(avail_models := avail_data.get("models"), dict):
                for raw_slug, m_info in avail_models.items():
                    if not isinstance(raw_slug, str) or not isinstance(m_info, dict):
                        continue
                    slug = raw_slug.strip()
                    if not slug:
                        continue
                    a_disp = str(m_info.get("displayName") or m_info.get("label") or "").strip()
                    a_enum = str(m_info.get("model") or "").strip()
                    if a_enum:
                        slug_to_enum[slug] = a_enum
                    if a_disp:
                        mapping.setdefault(slug, a_disp)
                        mapping.setdefault(slug.upper(), a_disp)
                        if a_enum:
                            mapping.setdefault(a_enum, a_disp)
                            mapping.setdefault(a_enum.upper(), a_disp)
                    if (a_max := extract_model_max_tokens_from_config(m_info)) > 0:
                        for ak in (slug, a_enum, a_disp):
                            if ak and ak.lower() != "auto":
                                max_tokens_map.setdefault(ak, a_max)
                                max_tokens_map.setdefault(ak.upper(), a_max)
                    tl_raw = m_info.get("thinkingLevel")
                    if tl_raw is not None and not isinstance(tl_raw, bool):
                        tl_val = to_int_safe(tl_raw)
                        if tl_val > 0:
                            for tk in (slug, a_enum):
                                if tk and tk.lower() != "auto":
                                    thinking_levels_map[tk] = tl_val
                                    thinking_levels_map[tk.upper()] = tl_val

            if isinstance(tiered_cfg := avail_data.get("tieredModelIds"), dict):
                tier_specs = (
                    ("pro", tiered_cfg.get("pro")),
                    ("flash", tiered_cfg.get("flash")),
                    ("flash_lite", tiered_cfg.get("flashLite") or tiered_cfg.get("flash_lite")),
                )
                for pass_idx in (0, 1):
                    for tier_name, raw_list in tier_specs:
                        if not isinstance(raw_list, list):
                            continue
                        candidates = raw_list[:1] if pass_idx == 0 else raw_list[1:]
                        for item_slug in candidates:
                            if not isinstance(item_slug, str) or not (tslug := item_slug.strip()):
                                continue
                            tenum = slug_to_enum.get(tslug, "")
                            is_dedicated_tier_model = (
                                "-tiered" in tslug.lower()
                                or "_tiered" in tslug.lower()
                                or (
                                    tslug.upper() not in ui_selectable_ids
                                    and (not tenum or tenum.upper() not in ui_selectable_ids)
                                )
                            )
                            if not is_dedicated_tier_model:
                                continue
                            tier_aliases_map.setdefault(tslug, tier_name)
                            tier_aliases_map.setdefault(tslug.upper(), tier_name)
                            if tenum:
                                tier_aliases_map.setdefault(tenum, tier_name)
                                tier_aliases_map.setdefault(tenum.upper(), tier_name)

            if not default_id and isinstance(avail_def := avail_data.get("defaultAgentModelId"), str):
                default_id = avail_def.strip()

            with self._lock:
                prev_label_cnt = len(self._model_labels)
                prev_tl = dict(self._model_thinking_levels)
                prev_tiers = dict(self._model_tier_aliases)
                self._model_labels.update(mapping)
                if thinking_levels_map:
                    self._model_thinking_levels.update(thinking_levels_map)
                if tier_aliases_map:
                    self._model_tier_aliases.update(tier_aliases_map)
                if max_tokens_map:
                    for mk, mv in max_tokens_map.items():
                        self._record_model_max_tokens_locked(mv, mk)
                meta_changed = (
                    len(self._model_labels) != prev_label_cnt
                    or self._model_thinking_levels != prev_tl
                    or self._model_tier_aliases != prev_tiers
                )
                if quotas_map != self._model_quotas:
                    old_lows = {k: v.get("remainingPct") for k, v in self._model_quotas.items() if v.get("isLow")}
                    new_lows = {k: v.get("remainingPct") for k, v in quotas_map.items() if v.get("isLow")}
                    self._model_quotas = quotas_map
                    if old_lows != new_lows:
                        meta_changed = True
                if meta_changed:
                    self._bump_rev_locked()
                if default_id:
                    self._default_model_id = default_id
                self._last_model_sync_at = now
        except Exception:
            with self._lock:
                self._last_model_sync_at = now - 50.0
        finally:
            with self._lock:
                self._model_sync_in_flight = False

    def _resolve_model_label(self, model_id: str, model_name: str, display_name: str = "") -> str:
        mid, mname = (model_id or "").strip(), (model_name or "").strip()
        disp = (display_name or "").strip()
        with self._lock:
            for cand in (mid, mid.upper()):
                if cand and cand in self._model_labels:
                    return self._model_labels[cand]
            default_label = self._model_labels.get(self._default_model_id) or "Auto"
        if disp and not disp.upper().startswith("MODEL_PLACEHOLDER_"):
            return disp
        with self._lock:
            for cand in (mname, mname.upper()):
                if cand and cand in self._model_labels:
                    return self._model_labels[cand]
        raw = mname if (mname and not mname.upper().startswith("MODEL_PLACEHOLDER_")) else (mid or mname)
        if not raw:
            return default_label
        if raw.upper().startswith("MODEL_PLACEHOLDER_"):
            suffix = raw.upper().replace("MODEL_PLACEHOLDER_", "").strip()
            return f"Model ({suffix})" if suffix else default_label
        if " " in raw:
            return raw.strip() or default_label
        low = raw.lower()
        explicit_tier = (
            "XHigh"
            if "xhigh" in low
            else (
                "High"
                if "high" in low
                else ("Low" if "low" in low else ("Medium" if "medium" in low else ("Tiered" if "tiered" in low else "")))
            )
        )
        if "sonnet" in low or "opus" in low:
            kind = "Sonnet" if "sonnet" in low else "Opus"
            vm = _CLAUDE_VER_RE.search(low)
            ver = vm.group(1).replace("-", ".") if vm else ""
            base = f"Claude {kind} {ver}" if ver else f"Claude {kind}"
            return f"{base} ({explicit_tier})" if explicit_tier else base
        if "flash" in low:
            fm = _GEMINI_FLASH_VER_RE.search(low)
            fver = fm.group(1).replace("-", ".") if fm else ""
            base = f"Gemini {fver} Flash" if fver else "Gemini Flash"
            return f"{base} ({explicit_tier})" if explicit_tier else base
        if "-" in raw or "_" in raw:
            return prettify_model_slug(raw, explicit_tier) or default_label
        return raw.strip() or default_label

    def _resolve_routed_model_label_locked(self, resp_model: str, req_label: str, resp_display_name: str = "") -> str:
        rm = (resp_model or "").strip()
        rdisp = (resp_display_name or "").strip()
        req = (req_label or "").strip()
        if (not rm and not rdisp) or not req or req.lower() == "auto":
            return ""
        routed = ""
        used_rdisp = False
        if rm:
            routed = self._model_labels.get(rm) or self._model_labels.get(rm.upper()) or ""
        if not routed and rdisp and not rdisp.upper().startswith("MODEL_PLACEHOLDER_"):
            routed = rdisp
            used_rdisp = True
        if not routed and rm:
            routed = self._resolve_model_label(rm, rm, "").strip()
        if not routed or routed.lower() == "auto" or routed.lower() == req.lower():
            return ""
        tiers = ("xhigh", "high", "low", "medium", "tiered")
        routed_low = routed.lower()
        rm_low = rm.lower()
        routed_has_tier = any(t in routed_low for t in tiers)
        source_has_tier = (
            any(t in rm_low for t in tiers)
            or (rm.upper().startswith("MODEL_PLACEHOLDER_") and routed_has_tier)
            or (used_rdisp and routed_has_tier)
        )
        if not (routed_has_tier and source_has_tier):
            req_base = _PAREN_NAME_RE.sub("", req).strip().lower()
            routed_base = _PAREN_NAME_RE.sub("", routed).strip().lower()
            if req_base and req_base == routed_base:
                return ""
        return routed

    # ------------------------------------------------------------------
    # Jetbox Push Integration & Cold-Start Backoff Trajectory Sync
    # ------------------------------------------------------------------

    def _on_jetbox_state_change(self, connected: bool) -> None:
        with self._lock:
            changed = self._jetbox_connected != connected
            self._jetbox_connected = connected
            if connected:
                self._jetbox_expect_initial = True
                self._jetbox_disconnected_at = 0.0
            elif changed:
                self._jetbox_disconnected_at = time.time()
            if changed:
                self._bump_rev_locked()
        if not connected:
            self._sync_wake_event.set()

    def _on_jetbox_frame(self, updates: dict[str, Any], deletes: list[str], raw_msg: dict[str, Any]) -> None:
        self._schema_canary.observe_jetbox_frame(raw_msg)
        if not updates and not deletes:
            return
        self._apply_jetbox_summaries_frame(updates, deletes)

    def _apply_jetbox_summaries_frame(
        self,
        updates: dict[str, Any],
        deletes: list[str],
        now_override: Optional[float] = None,
    ) -> None:
        now = float(now_override) if now_override is not None else time.time()
        explicitly_removed: set[str] = set()
        clean_updates: dict[str, dict[str, Any]] = {}
        for u_cid, u_sum in updates.items():
            if not isinstance(u_cid, str) or not u_cid.strip():
                continue
            self._schema_canary.observe_trajectory_summary(u_cid, u_sum)
            if isinstance(u_sum, dict):
                clean_updates[u_cid] = dict(u_sum)
        clean_deletes: list[str] = []
        for d_cid in deletes:
            dc = (d_cid or "").strip()
            if dc:
                clean_deletes.append(dc)
                explicitly_removed.add(dc)

        with self._lock:
            if clean_updates or clean_deletes:
                self._last_jetbox_frame_at = max(self._last_jetbox_frame_at, now)
            is_initial_snapshot = bool(self._jetbox_expect_initial and clean_updates and not clean_deletes)
            if self._jetbox_expect_initial and (clean_updates or clean_deletes):
                self._jetbox_expect_initial = False
            if is_initial_snapshot:
                prev_jb_cids = set(self._jetbox_summaries.keys())
                if prev_jb_cids:
                    explicitly_removed.update(prev_jb_cids - set(clean_updates.keys()))
                self._jetbox_summaries = {k: dict(v) for k, v in clean_updates.items()}
            else:
                for dc in clean_deletes:
                    self._jetbox_summaries.pop(dc, None)
                for u_cid, u_sum in clean_updates.items():
                    self._jetbox_summaries[u_cid] = dict(u_sum)
            merged: dict[str, Any] = {k: dict(v) for k, v in self._trajectories.items() if isinstance(v, dict)}
            for k, v in self._jetbox_summaries.items():
                merged[k] = dict(v)
            for dc in explicitly_removed:
                merged.pop(dc, None)

        self._reconcile_summaries_snapshot(
            merged,
            now=now,
            extra_explicit_removed=explicitly_removed,
            from_full_poll=False,
        )

    def _sync_trajectories(
        self, force: bool = False, reason: str = "poll", now_override: Optional[float] = None
    ) -> bool:
        now_req = float(now_override) if now_override is not None else time.time()
        wait_event: Optional[threading.Event] = None
        with self._lock:
            # Cold-start failure backoff is enforced INDEPENDENT of min_interval so
            # _last_trajectories_sync_at <= 0.0 can NEVER bypass attempt throttling!
            if not force and self._traj_fail_streak > 0 and self._last_trajectories_attempt_at > 0.0:
                steps = TUNABLES.COLD_START_BACKOFF_STEPS
                backoff_sec = steps[min(self._traj_fail_streak - 1, len(steps) - 1)]
                if (now_req - self._last_trajectories_attempt_at) < (backoff_sec - 1e-6):
                    return False

            has_active = (
                any(rt.composite_running or rt.ts_active_step_idx >= 0 for rt in self._runtimes.values())
                or self._last_running_count > 0
            )
            has_unstreamed_active = any(
                (rt.composite_running or rt.ts_active_step_idx >= 0) and rcid not in self._streams
                for rcid, rt in self._runtimes.items()
            )
            if self._last_trajectories_sync_at <= 0.0 or force:
                min_interval = 0.0
            elif reason == "hint":
                min_interval = self.SYNC_FS_MIN_INTERVAL_SEC
            elif reason == "fs":
                min_interval = self._effective_fs_min_interval_locked(now_req, has_unstreamed_active=has_unstreamed_active)
            elif self._jetbox_connected and reason == "poll":
                min_interval = TUNABLES.JETBOX_FALLBACK_POLL_SEC
            elif has_unstreamed_active:
                min_interval = self.SYNC_UNSTREAMED_ACTIVE_INTERVAL_SEC
            else:
                min_interval = self.SYNC_ACTIVE_INTERVAL_SEC if has_active else self.SYNC_IDLE_INTERVAL_SEC

            if self._traj_sync_in_flight:
                if not force and self._last_trajectories_sync_at > 0.0:
                    return False
                wait_event = self._traj_sync_done_event
            elif min_interval > 0.0:
                if (now_req - self._last_trajectories_sync_at) < min_interval:
                    return False
                if self._last_trajectories_attempt_at > 0.0 and (now_req - self._last_trajectories_attempt_at) < min(
                    min_interval, 1.0
                ):
                    return False

            if wait_event is None:
                self._traj_sync_in_flight = True
                self._traj_sync_done_event.clear()
                self._last_trajectories_attempt_at = now_req

        if wait_event is not None:
            wait_event.wait(timeout=2.5)
            if not force:
                return False
            with self._lock:
                if self._traj_sync_in_flight:
                    return False
                self._traj_sync_in_flight = True
                self._traj_sync_done_event.clear()
                self._last_trajectories_attempt_at = float(now_override) if now_override is not None else time.time()

        try:
            return self._sync_trajectories_inner(now_override=now_override)
        finally:
            with self._lock:
                self._traj_sync_in_flight = False
                self._traj_sync_done_event.set()

    def _sync_trajectories_inner(self, now_override: Optional[float] = None) -> bool:
        raw_summaries: dict[str, Any] = {}
        if self.ls_address:
            try:
                data = self.rpc_call("GetAllCascadeTrajectories", {}, timeout=2.2)
            except Exception:
                with self._lock:
                    self._traj_fail_streak += 1
                return False
            fetched = data.get("trajectorySummaries")
            if not isinstance(fetched, dict):
                with self._lock:
                    self._traj_fail_streak += 1
                return False
            raw_summaries = fetched

        now = float(now_override) if now_override is not None else time.time()
        with self._lock:
            self._traj_fail_streak = 0
            jb_use_mirror = bool(
                self._jetbox_summaries
                and (
                    self._jetbox_connected
                    or (self._jetbox_disconnected_at > 0.0 and (now - self._jetbox_disconnected_at) < 30.0)
                )
            )
            jb_base = {k: dict(v) for k, v in self._jetbox_summaries.items()} if jb_use_mirror else {}
        if jb_use_mirror:
            merged: dict[str, Any] = jb_base
            for cid, s in raw_summaries.items():
                if not isinstance(s, dict):
                    continue
                prev = merged.get(cid)
                if isinstance(prev, dict):
                    comb = dict(prev)
                    comb.update(s)
                    if not comb.get("summary") and prev.get("summary"):
                        comb["summary"] = prev["summary"]
                    merged[cid] = comb
                else:
                    merged[cid] = dict(s)
            raw_summaries = merged
        return self._reconcile_summaries_snapshot(raw_summaries, now=now, from_full_poll=True)

    def _reconcile_summaries_snapshot(
        self,
        raw_summaries: dict[str, Any],
        now: float,
        extra_explicit_removed: Optional[set[str]] = None,
        from_full_poll: bool = True,
    ) -> bool:
        fs_sig, unstreamed_wal_sig, _ = self._compute_fast_fs_sig_ext()
        cur_entry_sig = self._compute_conv_entry_sig(conv_dir_ns=fs_sig[0])
        with self._lock:
            self._dir_watch_sig = (fs_sig[0], fs_sig[1], fs_sig[4])
            self._dir_struct_sig = fs_sig[0]
            self._dir_conv_entry_sig = cur_entry_sig
            self._dir_sum_sig = fs_sig[1]
            self._dir_unstreamed_wal_sig = unstreamed_wal_sig
            self._pending_fs_mutation = False
            self._pending_fs_structural = False
            self._pending_fs_structural_at = 0.0
            if from_full_poll and raw_summaries:
                self._all_ls_cids = set(raw_summaries.keys())
            elif raw_summaries:
                self._all_ls_cids.update(raw_summaries.keys())
                if extra_explicit_removed:
                    self._all_ls_cids.difference_update(extra_explicit_removed)
            pinned_set = set((self.config.get("hud") or {}).get("pinnedIds") or [])
            active_mem_cids = {
                cid
                for cid, rt in self._runtimes.items()
                if rt.composite_running or rt.just_finished_at > 0.0 or cid in self._streams
            }
            known_or_mem = self._known_cids | set(self._runtimes.keys()) | set(self._streams.keys())

        subagent_cids: set[str] = set()
        selected_roots: set[str] = set()
        ranked_roots: list[tuple[float, str]] = []
        explicitly_removed: set[str] = set(extra_explicit_removed or set())

        canary_checked = 0
        for cid, s in raw_summaries.items():
            if not isinstance(s, dict):
                continue
            if canary_checked < 24:
                self._schema_canary.observe_trajectory_summary(cid, s)
                canary_checked += 1
            if is_offline_remote_cache_summary(s):
                continue
            if is_subagent_summary(cid, s):
                subagent_cids.add(cid)
                continue
            ann = s.get("annotations")
            in_mem_removed = any(bool(s.get(k, False)) for k in ("killed", "deleted", "archived", "isDeleted", "isArchived")) or (
                isinstance(ann, dict) and (bool(ann.get("archived", False)) or bool(ann.get("deleted", False)))
            )
            if in_mem_removed:
                if cid in known_or_mem:
                    explicitly_removed.add(cid)
                continue
            if (
                short_run_status(str(s.get("status") or "IDLE")) in ACTIVE_ROOT_STATUSES
                or cid in pinned_set
                or cid == self.default_env_cid
                or cid in active_mem_cids
            ):
                selected_roots.add(cid)
            else:
                ranked_roots.append((summary_sort_ts(s), cid))

        if len(ranked_roots) > self.MAX_TRACKED_ROOTS:
            top_ranked = heapq.nlargest(self.MAX_TRACKED_ROOTS, ranked_roots, key=lambda x: x[0])
        else:
            top_ranked = ranked_roots
        selected_roots.update(cid for _, cid in top_ranked)

        raw_parent_map: dict[str, tuple[str, int]] = {}
        raw_all_children_by_root: dict[str, list[tuple[str, int]]] = {}
        selected_subs: set[str] = set()
        for r_cid_item in subagent_cids:
            r_sum = raw_summaries[r_cid_item]
            resolved_root = resolve_root_cid(r_cid_item, raw_summaries)
            s_active = (not bool(r_sum.get("killed", False))) and (
                short_run_status(str(r_sum.get("status") or "IDLE")) in ACTIVE_SUBAGENT_STATUSES
                or bool(r_sum.get("waitingSteps"))
            )
            if resolved_root and resolved_root != r_cid_item and (resolved_root in selected_roots or s_active):
                if s_active and resolved_root in raw_summaries and resolved_root not in subagent_cids:
                    selected_roots.add(resolved_root)
                s_cnt = max(0, to_int_safe(r_sum.get("stepCount")))
                raw_parent_map[r_cid_item] = (resolved_root, s_cnt)
                raw_all_children_by_root.setdefault(resolved_root, []).append((r_cid_item, s_cnt))
                selected_subs.add(r_cid_item)

        selected_cids = selected_roots | selected_subs
        if selected_cids:
            with self._lock:
                for r_cid in selected_cids:
                    self._ls_seen_cids[r_cid] = now
                if len(self._ls_seen_cids) > 2048:
                    for old_k, _ in sorted(self._ls_seen_cids.items(), key=lambda kv: kv[1])[
                        : len(self._ls_seen_cids) - 1536
                    ]:
                        self._ls_seen_cids.pop(old_k, None)

        clean_summaries: dict[str, dict[str, Any]] = {}
        for cid in selected_cids:
            summary = raw_summaries[cid]
            if self._is_conversation_removed(cid, summary, now):
                explicitly_removed.add(cid)
                continue
            clean_summaries[cid] = dict(summary)

        traj_fp = tuple(
            sorted(
                (
                    cid,
                    str(s.get("status") or ""),
                    int(s.get("stepCount") or 0),
                    str(s.get("lastModifiedTime") or ""),
                    extract_title(cid, s),
                    str(s.get("latestExecutorTerminationReason") or ""),
                    len(s.get("waitingSteps") or []) if isinstance(s.get("waitingSteps"), list) else 0,
                )
                for cid, s in clean_summaries.items()
            )
        )

        to_persist_idle: list[str] = []
        desired_streams: list[str] = []
        stopped_handles: list[StreamWorkerHandle] = []
        unlink_paths: list[Path] = []
        pinned_changed_snap: Optional[dict[str, Any]] = None
        still_in_ls = set(raw_summaries.keys()) - explicitly_removed

        with self._lock:
            if raw_summaries or self.ls_address:
                self._raw_parent_map = raw_parent_map
                self._raw_all_children_by_root = raw_all_children_by_root
            was_cold_boot = not self._cold_boot_hydrated
            disappeared = (self._known_cids - set(clean_summaries.keys())) | explicitly_removed
            stale_mem = {
                k for k in (set(self._runtimes.keys()) | set(self._streams.keys())) if k not in clean_summaries
            }
            all_to_purge = disappeared | stale_mem
            if all_to_purge:
                stopped_handles, unlink_paths, pinned_changed = self._purge_removed_cids_locked(
                    all_to_purge, explicitly_removed, now, still_in_ls=still_in_ls
                )
                if pinned_changed:
                    cur_hud = dict(self.config.get("hud") or DEFAULT_HUD_CONFIG)
                    pinned_changed_snap = {
                        "stallThresholdSec": int(self.config.get("stallThresholdSec", 90)),
                        "hud": {
                            **cur_hud,
                            "pinnedIds": list(cur_hud.get("pinnedIds") or []),
                            "hiddenIds": list(cur_hud.get("hiddenIds") or []),
                            "positionsByTopology": {
                                str(k): dict(v)
                                for k, v in (cur_hud.get("positionsByTopology") or {}).items()
                                if isinstance(v, dict)
                            },
                        },
                    }

            if traj_fp != self._last_traj_fp or all_to_purge:
                self._last_traj_fp = traj_fp
                self._checked_hints.clear()
                self._bump_rev_locked()

            for alive_cid in clean_summaries:
                self._removed_cids.pop(alive_cid, None)
            if explicitly_removed:
                for ec in explicitly_removed:
                    self._jetbox_summaries.pop(ec, None)
            self._known_cids = set(clean_summaries.keys())
            self._trajectories = clean_summaries
            if from_full_poll or self._last_trajectories_sync_at <= 0.0:
                self._last_trajectories_sync_at = now
            pinned_set = set((self.config.get("hud") or {}).get("pinnedIds") or [])

            children_by_root: dict[str, list[tuple[str, dict[str, Any]]]] = {}
            root_items: list[tuple[float, str, dict[str, Any]]] = []
            for cid, summary in clean_summaries.items():
                if not isinstance(summary, dict):
                    continue
                if is_subagent_summary(cid, summary):
                    if (r_cid := resolve_root_cid(cid, clean_summaries)) and r_cid in clean_summaries:
                        children_by_root.setdefault(r_cid, []).append((cid, summary))
                else:
                    root_items.append((summary_sort_ts(summary), cid, summary))

            root_items.sort(key=lambda x: x[0], reverse=True)
            main_candidates: list[tuple[int, float, str]] = []
            pri0_roots: list[tuple[float, str]] = []
            pri1_roots: list[tuple[float, str]] = []
            pri2_subs: list[tuple[float, str]] = []
            pri3_roots: list[tuple[float, str]] = []
            pri4_warm_subs: list[tuple[float, str]] = []

            for idx_pos, (sort_ts, cid, summary) in enumerate(root_items):
                raw_status = str(summary.get("status") or "CASCADE_RUN_STATUS_IDLE")
                root_short_stat = short_run_status(raw_status)
                root_mod_ts = parse_iso_ts(str(summary.get("lastModifiedTime") or ""))
                root_user_ts = parse_iso_ts(str(summary.get("lastUserInputTime") or ""))
                rt_existing = self._runtimes.get(cid)
                root_running = self._is_root_live_active_locked(rt_existing, summary, root_short_stat)
                running_sub_cids: list[tuple[float, str]] = []
                warm_sub_cids: list[tuple[float, str]] = []
                has_sub_error = False
                for scid, s_sum in children_by_root.get(cid, []):
                    if bool(s_sum.get("killed", False)):
                        continue
                    kind = classify_agent_kind(scid, s_sum)
                    s_stat = short_run_status(str(s_sum.get("status") or "CASCADE_RUN_STATUS_IDLE"))
                    term = str(s_sum.get("latestExecutorTerminationReason") or "").upper()
                    s_mod = parse_iso_ts(str(s_sum.get("lastModifiedTime") or s_sum.get("createdTime") or ""))
                    sub_rt_ex = self._runtimes.get(scid)
                    sub_live_run = self._is_subagent_live_running_locked(sub_rt_ex, s_sum, s_stat)
                    sub_bg_ex = (
                        find_active_bg_script_locked(sub_rt_ex, include_schedule=(kind != "swarm_monitor"))
                        if sub_rt_ex is not None
                        else None
                    )
                    if sub_live_run or sub_bg_ex is not None:
                        running_sub_cids.append((s_mod, scid))
                    elif is_subagent_abnormal(
                        s_sum,
                        s_stat,
                        term,
                        now,
                        root_is_running=root_running,
                        root_status=root_short_stat,
                        root_last_mod=root_mod_ts,
                        root_last_user_input=root_user_ts,
                    ):
                        has_sub_error = True
                    elif kind != "swarm_monitor" and s_mod > 0.0 and (now - s_mod) <= self.WARM_SUB_WINDOW_SEC:
                        sub_meta = s_sum.get("trajectoryMetadata") if isinstance(s_sum.get("trajectoryMetadata"), dict) else {}
                        depth = int(sub_meta.get("nestingDepth") or 1)
                        if kind == "swarm_worker" or scid in self._streams or depth <= 1:
                            warm_sub_cids.append((s_mod, scid))

                active_bg = find_active_bg_script_locked(rt_existing) if rt_existing is not None else None
                has_bg_script = active_bg is not None
                composite_running = root_running or bool(running_sub_cids) or has_bg_script
                main_candidates.append((1 if composite_running else 0, sort_ts, cid))
                if not (
                    idx_pos < 28
                    or composite_running
                    or has_sub_error
                    or cid in pinned_set
                    or cid == self.default_env_cid
                    or cid in self._runtimes
                ):
                    continue

                rt = self._get_or_create_runtime(cid)
                rt.title = extract_title(cid, summary)
                ws_name, ws_path, br_name = extract_workspace_info(summary)
                if ws_name:
                    rt.workspace_name, rt.workspace_path = ws_name, ws_path
                if br_name:
                    rt.branch_name = br_name
                rt.last_modified_at = parse_iso_ts(str(summary.get("lastModifiedTime") or ""))
                rt.sort_ts = sort_ts
                rt.latest_termination_reason = str(summary.get("latestExecutorTerminationReason") or "")
                fork_parent = str(
                    summary.get("forkParentConversationId") or summary.get("fork_parent_conversation_id") or ""
                ).strip()
                if fork_parent and not rt.fork_parent_cid:
                    rt.fork_parent_cid = fork_parent
                if rt.last_turn_at <= 0.0 and rt.last_modified_at > 0.0 and rt.usage_by_gm:
                    rt.last_turn_at = rt.last_modified_at

                if not rt.stream_connected:
                    rt.raw_status = raw_status
                    if root_short_stat not in ACTIVE_ROOT_STATUSES:
                        rt.raw_executor_loop_status = ""
                    rt.total_steps = max(rt.total_steps, int(summary.get("stepCount") or 0))
                else:
                    rt.total_steps = max(rt.total_steps, int(summary.get("stepCount") or 0))

                bg_started_ts = (
                    float(active_bg["startedAt"])
                    if (
                        not root_running
                        and not running_sub_cids
                        and active_bg
                        and float(active_bg.get("startedAt") or 0.0) > 0.0
                    )
                    else 0.0
                )
                if was_cold_boot:
                    rt.composite_running = composite_running
                    if composite_running and rt.run_batch_started_at <= 0.0:
                        rt.run_batch_started_at = bg_started_ts or rt.last_modified_at or now
                        rt.dirty_state = True
                elif composite_running and not rt.composite_running:
                    rt.composite_running = True
                    rt.run_batch_started_at, rt.just_finished_at = bg_started_ts or now, 0.0
                    rt.dirty_state = True
                    self._bump_rev_locked()
                elif not composite_running and rt.composite_running:
                    rt.composite_running = False
                    rt.just_finished_at, rt.run_batch_started_at = now, 0.0
                    rt.dirty_state = True
                    to_persist_idle.append(cid)
                    self._bump_rev_locked()
                elif composite_running and rt.run_batch_started_at <= 0.0:
                    rt.run_batch_started_at = bg_started_ts or rt.last_modified_at or now

                rt_err = rt.db_latest_error
                rt_term_up = (rt.latest_termination_reason or "").upper()
                has_rt_alert = has_sub_error or bool(
                    isinstance(rt_err, dict)
                    and not bool(rt_err.get("isServerRestart"))
                    and int(rt_err.get("stepIndex", -1)) > rt.last_user_input_idx
                    and not any(ok_kw in rt_term_up for ok_kw in NORMAL_TERM_KEYWORDS)
                    and (now - float(rt_err.get("timestamp") or 0.0)) <= 3600.0
                )
                is_recent = (
                    not composite_running
                    and rt.just_finished_at > 0.0
                    and rt.just_finished_at > rt.dismissed_recent_at
                    and (now - rt.just_finished_at) <= self.RECENT_HOLD_SEC
                )
                if composite_running:
                    pri0_roots.append((sort_ts, cid))
                    pri2_subs.extend(running_sub_cids)
                    pri4_warm_subs.extend(warm_sub_cids)
                elif cid in pinned_set or has_rt_alert:
                    pri1_roots.append((sort_ts, cid))
                    pri4_warm_subs.extend((m_ts, sc) for m_ts, sc in warm_sub_cids if sc in self._streams)
                elif is_recent:
                    pri3_roots.append((rt.just_finished_at, cid))
                    pri4_warm_subs.extend(warm_sub_cids)
                elif idx_pos < 4:
                    pri4_warm_subs.extend((m_ts, sc) for m_ts, sc in warm_sub_cids if sc in self._streams)

            self._cold_boot_hydrated = True
            if main_candidates:
                main_candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
                self._active_main_cid = main_candidates[0][2]
            elif self.default_env_cid and self.default_env_cid in clean_summaries:
                self._active_main_cid = self.default_env_cid
            else:
                self._active_main_cid = ""

            for grp in (pri0_roots, pri1_roots, pri2_subs, pri3_roots, pri4_warm_subs):
                grp.sort(key=lambda x: x[0], reverse=True)
            seen_s: set[str] = set()
            for _, sc in pri0_roots + pri1_roots + pri2_subs + pri3_roots + pri4_warm_subs[: self.MAX_WARM_SUB_STREAMS]:
                if sc and sc not in seen_s:
                    seen_s.add(sc)
                    desired_streams.append(sc)
                if len(desired_streams) >= self.MAX_ACTIVE_STREAMS:
                    break
            if not desired_streams and self._active_main_cid:
                desired_streams.append(self._active_main_cid)

        for sh in stopped_handles:
            sh.stop()
        for up in unlink_paths:
            try:
                up.unlink(missing_ok=True)
            except OSError:
                pass
        if pinned_changed_snap is not None:
            write_json_atomic(self.config_path, pinned_changed_snap)
            with self._lock:
                self._config_mtime_ns = stat_mtime_ns(str(self.config_path))
        for pcid in to_persist_idle:
            self._persist_runtime_state(pcid)
        self._reconcile_stream_pool(desired_streams)
        return True

    # ------------------------------------------------------------------
    # Stream Pool & Connect Streaming (StreamAgentStateUpdates)
    # ------------------------------------------------------------------

    def _reconcile_stream_pool(self, desired_cids: list[str]) -> None:
        keep_set = set(desired_cids[: self.MAX_ACTIVE_STREAMS])
        now = time.time()
        reaped_handles: list[StreamWorkerHandle] = []
        with self._lock:
            for scid, handle in list(self._streams.items()):
                if scid in keep_set:
                    continue
                summary = self._trajectories.get(scid)
                is_sub = is_subagent_summary(scid, summary) if isinstance(summary, dict) else True
                s_stat = short_run_status(str(summary.get("status") or "IDLE")) if isinstance(summary, dict) else "IDLE"
                killed = bool(summary.get("killed", False)) if isinstance(summary, dict) else True
                rt_chk = self._runtimes.get(scid)
                sub_live_active = (
                    is_sub and isinstance(summary, dict) and self._is_subagent_live_running_locked(rt_chk, summary, s_stat)
                )
                if (
                    killed
                    or (is_sub and not sub_live_active)
                    or len(self._streams) > self.MAX_ACTIVE_STREAMS
                    or (not is_sub and s_stat not in ACTIVE_ROOT_STATUSES and scid not in keep_set)
                ):
                    self._streams.pop(scid, None)
                    reaped_handles.append(handle)
                    if (rt := self._runtimes.get(scid)) is not None:
                        rt.stream_connected = rt.stream_initial_seen = False
                        rt.raw_executor_loop_status = ""
                        rt.ts_waiting_turn_since = 0.0
                        if rt.ts_active_step_idx >= 0:
                            if rt.ts_est_output_tokens > 0:
                                self._finalize_planner_step_locked(
                                    rt, idx=rt.ts_active_step_idx, st=None, gm_info=None, now=now, is_initial=False
                                )
                            else:
                                reset_active_token_speed_locked(rt)

            if len(self._runtimes) > 96:
                pinned_set = set((self.config.get("hud") or {}).get("pinnedIds") or [])
                inactive_cids = sorted(
                    (rt.last_requested_at or rt.sort_ts, k)
                    for k, rt in self._runtimes.items()
                    if k not in self._streams
                    and k not in keep_set
                    and k not in pinned_set
                    and k != self._active_main_cid
                )
                for _, old_cid in inactive_cids[: max(0, len(self._runtimes) - 72)]:
                    self._runtimes.pop(old_cid, None)

        for rh in reaped_handles:
            rh.stop()
        for d_cid in desired_cids[: self.MAX_ACTIVE_STREAMS]:
            self._ensure_stream(d_cid, wait_sec=0.0)

    def _get_or_create_runtime(self, cid: str) -> ConversationRuntime:
        with self._lock:
            if (rt := self._runtimes.get(cid)) is not None:
                return rt
            rt = ConversationRuntime(cid)
            summary = self._trajectories.get(cid)
            is_sub = False
            if isinstance(summary, dict):
                is_sub = is_subagent_summary(cid, summary)
                rt.title = extract_title(cid, summary)
                rt.raw_status = str(summary.get("status") or "CASCADE_RUN_STATUS_IDLE")
                rt.total_steps = int(summary.get("stepCount") or 0)
                rt.workspace_name, rt.workspace_path, rt.branch_name = extract_workspace_info(summary)
                rt.last_modified_at = parse_iso_ts(str(summary.get("lastModifiedTime") or ""))
                rt.sort_ts = summary_sort_ts(summary)
                meta_init = summary.get("trajectoryMetadata") if isinstance(summary.get("trajectoryMetadata"), dict) else {}
                spec_init = meta_init.get("subagentSpec") if isinstance(meta_init.get("subagentSpec"), dict) else {}
                if (init_model := str(spec_init.get("model") or meta_init.get("model") or "").strip()) and not rt.model_id:
                    self._set_runtime_model_id_locked(rt, init_model)
                    rt.max_tokens = self._resolve_model_max_tokens_locked(init_model)
            self._runtimes[cid] = rt

        if not is_sub:
            self._hydrate_runtime_from_disk_state(rt)
            with self._lock:
                self._seed_runtime_cal_from_model_locked(rt)
        return rt

    def _ensure_stream(self, cid: str, wait_sec: float = 0.0) -> Optional[StreamWorkerHandle]:
        if not cid:
            return None
        newly_started = False
        evicted: list[StreamWorkerHandle] = []
        with self._lock:
            rt = self._get_or_create_runtime(cid)
            rt.last_requested_at = time.time()
            handle = self._streams.get(cid)
            if handle is not None and handle.thread is not None and handle.thread.is_alive() and not handle.stop_event.is_set():
                ev = handle.first_frame_event
            else:
                evicted = self._prune_excess_streams_locked(exclude_cid=cid)
                handle = StreamWorkerHandle(cid)
                t = threading.Thread(
                    target=self._stream_worker, args=(cid, handle), name=f"pilot-stream-{cid[:8]}", daemon=True
                )
                handle.thread = t
                self._streams[cid] = handle
                ev = handle.first_frame_event
                newly_started = True
                t.start()
        for eh in evicted:
            eh.stop()
        if newly_started and wait_sec > 0.0 and not ev.is_set():
            ev.wait(timeout=wait_sec)
        return handle

    def _prune_excess_streams_locked(self, exclude_cid: str = "") -> list[StreamWorkerHandle]:
        alive = {
            k: h
            for k, h in self._streams.items()
            if h.thread is not None and h.thread.is_alive() and not h.stop_event.is_set()
        }
        self._streams = alive
        evicted: list[StreamWorkerHandle] = []
        if len(alive) < self.MAX_ACTIVE_STREAMS:
            return evicted
        candidates: list[tuple[int, int, float, str]] = []
        pinned_set = set((self.config.get("hud") or {}).get("pinnedIds") or [])
        for k in alive:
            if k in (exclude_cid, self._active_main_cid):
                continue
            rt, s = self._runtimes.get(k), self._trajectories.get(k)
            is_sub = 1 if (isinstance(s, dict) and is_subagent_summary(k, s)) else 0
            if is_sub and isinstance(s, dict):
                s_st = short_run_status(str(s.get("status") or ""))
                is_running_now = self._is_subagent_live_running_locked(rt, s, s_st)
                tier = 2 if is_running_now else 0
            else:
                s_stat = short_run_status(str(s.get("status") or "")) if isinstance(s, dict) else ""
                is_running_now = bool((rt and rt.composite_running) or s_stat in ACTIVE_ROOT_STATUSES)
                tier = 4 if is_running_now else (3 if k in pinned_set else 1)
            candidates.append((tier, -is_sub, rt.last_requested_at if rt else 0.0, k))
        candidates.sort(key=lambda x: (x[0], x[1], x[2]))
        while len(self._streams) >= self.MAX_ACTIVE_STREAMS and candidates:
            _, _, _, victim = candidates.pop(0)
            if (vh := self._streams.pop(victim, None)) is not None:
                vh.stop_event.set()
                evicted.append(vh)
        return evicted

    def _decode_stream_frame_update(
        self, resp: Any, hdr: bytes | bytearray, is_initial_snapshot: bool
    ) -> tuple[bool, Optional[dict[str, Any]]]:
        flags, frame_len = hdr[0], struct.unpack(">I", hdr[1:5])[0]
        if flags & 0x02:
            if 0 < frame_len <= 65536:
                _ = read_exact(resp, frame_len)
            return False, None

        if frame_len > TUNABLES.LARGE_FRAME_BYTES:
            needs_serialized_distill = is_initial_snapshot or frame_len >= (4 * 1024 * 1024)
            payload_buf = read_exact(resp, frame_len)
            if payload_buf is None:
                return False, None
            if not needs_serialized_distill:
                msg: Any = loads_json_buf(payload_buf)
                payload_buf = None
                if not isinstance(msg, dict):
                    return True, None
                if "error" in msg and "update" not in msg:
                    return False, None
                upd = msg.get("update")
                slim_upd = distill_large_update_dict(upd, is_initial_snapshot=False) if isinstance(upd, dict) else None
                upd = msg = None
                return True, slim_upd

            slim_bytes: Optional[bytes] = None
            with self._large_frame_lock:
                msg = loads_json_buf(payload_buf)
                payload_buf = None
                if not isinstance(msg, dict):
                    return True, None
                if "error" in msg and "update" not in msg:
                    return False, None
                upd = msg.get("update")
                if isinstance(upd, dict):
                    slim_bytes = distill_large_update_bytes(upd, is_initial_snapshot=is_initial_snapshot)
                upd = msg = None
            if slim_bytes is not None:
                slim_upd = loads_json_buf(slim_bytes)
                slim_bytes = None
                if isinstance(slim_upd, dict):
                    return True, slim_upd
            return True, None

        payload_buf = read_exact(resp, frame_len) if frame_len > 0 else bytearray(b"{}")
        if payload_buf is None:
            return False, None
        msg = loads_json_buf(payload_buf)
        payload_buf = None
        if not isinstance(msg, dict):
            return True, None
        if "error" in msg and "update" not in msg:
            return False, None
        upd = msg.get("update")
        return True, upd if isinstance(upd, dict) else None

    def _read_and_apply_stream_frame(
        self, cid: str, resp: Any, hdr: bytes | bytearray, is_initial_snapshot: bool, from_live_stream: bool
    ) -> tuple[bool, bool]:
        ok_conn, upd = self._decode_stream_frame_update(resp, hdr, is_initial_snapshot=is_initial_snapshot)
        if not ok_conn:
            return False, False
        if isinstance(upd, dict):
            self._apply_agent_state_update(
                cid, upd, is_initial_snapshot=is_initial_snapshot, from_live_stream=from_live_stream
            )
            return True, True
        return True, False

    def _probe_snapshot_once(self, cid: str, timeout: float = 8.0) -> bool:
        if not cid or not self.ls_address:
            return False
        now = time.time()
        with self._lock:
            if cid in self._streams or cid in self._probing_cids:
                return False
            rt_pre = self._runtimes.get(cid)
            if rt_pre is not None and rt_pre.probe_retry_after > now:
                return False
            self._probing_cids.add(cid)

        conn: Optional[http.client.HTTPConnection] = None
        got_frame = False
        sem_held = self._init_conn_sem.acquire(timeout=2.5)
        if not sem_held:
            with self._lock:
                self._probing_cids.discard(cid)
                if (rt := self._runtimes.get(cid)) is not None:
                    rt.probe_retry_after = time.time() + 15.0
            return False
        try:
            conn, resp, hdr = self._ls_client.open_agent_stream_frame0(cid, timeout)
            if hdr is not None:
                _, got_frame = self._read_and_apply_stream_frame(
                    cid, resp, hdr, is_initial_snapshot=True, from_live_stream=False
                )
        except Exception:
            pass
        finally:
            if sem_held:
                self._init_conn_sem.release()
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
            with self._lock:
                self._probing_cids.discard(cid)
                if (rt := self._runtimes.get(cid)) is not None:
                    if got_frame:
                        s = self._trajectories.get(cid)
                        step_cnt = int(s.get("stepCount") or 0) if isinstance(s, dict) else rt.total_steps
                        rt.snapshot_probed_steps = max(rt.snapshot_probed_steps, step_cnt, rt.total_steps)
                        rt.probe_fail_count = 0
                        rt.probe_retry_after = 0.0
                    else:
                        rt.probe_fail_count += 1
                        delay = min(300.0, 15.0 * (2 ** min(4, rt.probe_fail_count - 1)))
                        rt.probe_retry_after = time.time() + delay
        if got_frame and not self._is_subagent_cid(cid):
            self._persist_runtime_state(cid)
        return got_frame

    def _probe_child_usage_once(self, r_cid: str, sub_cid: str, timeout: float = 6.0) -> bool:
        if not r_cid or not sub_cid or not self.ls_address:
            return False
        now = time.time()
        with self._lock:
            if sub_cid in self._streams or sub_cid in self._probing_cids or sub_cid in self._probed_historical_subs:
                return False
            b_entry = self._child_probe_backoff.get(sub_cid)
            if b_entry is not None and b_entry[1] > now:
                return False
            self._probing_cids.add(sub_cid)

        got_frame = False
        sub_usage_by_gm: dict[str, tuple[int, int, int, int, int]] = {}
        conn: Optional[http.client.HTTPConnection] = None
        sem_held = self._init_conn_sem.acquire(timeout=2.5)
        if not sem_held:
            with self._lock:
                self._probing_cids.discard(sub_cid)
                prev_f = self._child_probe_backoff.get(sub_cid, (0, 0.0))[0]
                self._child_probe_backoff[sub_cid] = (prev_f, time.time() + 15.0)
            return False
        try:
            conn, resp, hdr = self._ls_client.open_agent_stream_frame0(sub_cid, timeout)
            if hdr is not None:
                ok_conn, upd = self._decode_stream_frame_update(resp, hdr, is_initial_snapshot=True)
                if ok_conn and isinstance(upd, dict):
                    got_frame = True
                    if isinstance(main_upd := upd.get("mainTrajectoryUpdate"), dict):
                        items, _, _, _, _ = parse_generator_usage_items_with_steps(main_upd, is_initial=True)
                        for gm_key, full_u in items:
                            sub_usage_by_gm[gm_key] = full_u
        except Exception:
            pass
        finally:
            if sem_held:
                self._init_conn_sem.release()
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
            with self._lock:
                self._probing_cids.discard(sub_cid)
                if got_frame:
                    self._probed_historical_subs.add(sub_cid)
                    self._child_probe_backoff.pop(sub_cid, None)
                else:
                    fails = self._child_probe_backoff.get(sub_cid, (0, 0.0))[0] + 1
                    delay = min(300.0, 15.0 * (2 ** min(4, fails - 1)))
                    self._child_probe_backoff[sub_cid] = (fails, time.time() + delay)
                    if len(self._child_probe_backoff) > 256:
                        oldest = sorted(self._child_probe_backoff.items(), key=lambda kv: kv[1][1])[:64]
                        for ok_k, _ in oldest:
                            self._child_probe_backoff.pop(ok_k, None)

        if got_frame and sub_usage_by_gm:
            root_rt = self._get_or_create_runtime(r_cid)
            summary_6 = sum_usage_by_gm(sub_usage_by_gm)
            changed = False
            with self._lock:
                if root_rt.archived_children_usage.get(sub_cid) != summary_6:
                    root_rt.archived_children_usage[sub_cid] = summary_6
                    root_rt.dirty_state = True
                    self._bump_rev_locked()
                    changed = True
            if changed:
                self._persist_runtime_state(r_cid)
        return got_frame

    def _stream_worker(self, cid: str, handle: StreamWorkerHandle) -> None:
        if not self.ls_address:
            handle.first_frame_event.set()
            while not self._stop_event.is_set() and not handle.stop_event.is_set():
                handle.stop_event.wait(timeout=0.5)
            return

        backoff = 0.4
        while not self._stop_event.is_set() and not handle.stop_event.is_set():
            conn: Optional[http.client.HTTPConnection] = None
            init_sem_held = self._init_conn_sem.acquire(timeout=3.0)
            if not init_sem_held:
                if self._stop_event.is_set() or handle.stop_event.is_set():
                    break
                handle.stop_event.wait(timeout=min(2.0, backoff))
                backoff = min(4.0, backoff * 1.5)
                continue
            try:
                if self._stop_event.is_set() or handle.stop_event.is_set():
                    break
                conn, resp = self._ls_client.open_connect_stream(
                    "StreamAgentStateUpdates", {"conversationId": cid}, timeout=self.STREAM_READ_TIMEOUT_SEC
                )
                handle.bind_conn(conn)
                if resp.status != 200:
                    _ = resp.read()
                    raise RuntimeError(f"Stream HTTP {resp.status}")

                with self._lock:
                    self._get_or_create_runtime(cid).stream_connected = True
                is_first_conn_frame = True

                while not self._stop_event.is_set() and not handle.stop_event.is_set():
                    hdr = read_exact(resp, 5)
                    if not hdr:
                        break
                    ok_conn, applied = self._read_and_apply_stream_frame(
                        cid, resp, hdr, is_initial_snapshot=is_first_conn_frame, from_live_stream=True
                    )
                    hdr = None
                    if init_sem_held:
                        init_sem_held = False
                        self._init_conn_sem.release()
                    if not ok_conn:
                        break
                    if applied:
                        backoff = 0.4
                        is_first_conn_frame = False
                        handle.first_frame_event.set()
            except Exception:
                pass
            finally:
                if init_sem_held:
                    init_sem_held = False
                    self._init_conn_sem.release()
                handle.bind_conn(None)
                with self._lock:
                    if (rt := self._runtimes.get(cid)) is not None:
                        rt.stream_connected = rt.stream_initial_seen = False
                        rt.raw_executor_loop_status = ""
                        rt.ts_waiting_turn_since = 0.0
                        if rt.ts_active_step_idx >= 0:
                            if rt.ts_est_output_tokens > 0:
                                self._finalize_planner_step_locked(
                                    rt, idx=rt.ts_active_step_idx, st=None, gm_info=None, now=time.time(), is_initial=False
                                )
                            else:
                                reset_active_token_speed_locked(rt)
                handle.first_frame_event.set()
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass

            if self._stop_event.is_set() or handle.stop_event.is_set():
                break
            handle.stop_event.wait(timeout=backoff)
            backoff = min(4.0, backoff * 1.8)

    # ------------------------------------------------------------------
    # State Reduction: _apply_agent_state_update
    # ------------------------------------------------------------------

    def _apply_agent_state_update(
        self,
        cid: str,
        upd: dict[str, Any],
        is_initial_snapshot: Optional[bool] = None,
        now_override: Optional[float] = None,
        from_live_stream: bool = True,
    ) -> None:
        apply_agent_state_update(
            self,
            cid,
            upd,
            is_initial_snapshot=is_initial_snapshot,
            now_override=now_override,
            from_live_stream=from_live_stream,
        )

    # ------------------------------------------------------------------
    # Token Estimator Calibration Persistence
    # ------------------------------------------------------------------

    def _model_cal_keys_locked(
        self, model_id: str = "", model_name: str = "", display_name: str = ""
    ) -> tuple[str, list[str]]:
        mid = (model_id or "").strip()
        mname = (model_name or "").strip()
        disp = (display_name or "").strip()
        if mid.lower() == "auto":
            mid = ""
        if mname.lower() == "auto":
            mname = ""
        if disp.lower() == "auto":
            disp = ""
        if not (mid or mname or disp):
            return "", []
        lbl = self._resolve_model_label(mid, mname, disp).strip()
        primary = ""
        if lbl and lbl.lower() != "auto" and not needs_model_label_refresh(lbl):
            primary = normalize_model_cal_key(lbl)
        else:
            for cand in (mid, mname, disp):
                if cand and not needs_model_label_refresh(cand):
                    primary = normalize_model_cal_key(cand)
                    break
        if not primary or needs_model_label_refresh(primary):
            return "", []
        keys: list[str] = [primary]
        for cand in (lbl, mid, mname, disp):
            for cu in (normalize_model_cal_key(cand), cand.strip().upper()):
                if cu and cu not in keys and not needs_model_label_refresh(cu):
                    keys.append(cu)
        return primary, keys

    def _get_model_cal_locked(self, rt: ConversationRuntime) -> Optional[dict[str, float]]:
        _, keys = self._model_cal_keys_locked(rt.model_id, rt.model_name, rt.model_display_name)
        for k in keys:
            if (entry := self._model_calibrations.get(k)) is not None:
                return entry
        return None

    def _seed_runtime_cal_from_model_locked(self, rt: ConversationRuntime) -> Optional[dict[str, float]]:
        mc = self._get_model_cal_locked(rt)
        if mc is None:
            return None
        if not rt.ts_cal_think_once and "think" in mc:
            rt.tok_cal_think = float(mc["think"])
        if not rt.ts_cal_resp_once and "resp" in mc:
            rt.tok_cal_resp = float(mc["resp"])
        if not rt.ts_calibrated_once and "overall" in mc and "think" not in mc and "resp" not in mc:
            rt.tok_calibration = float(mc["overall"])
        return mc

    def _effective_tok_calibration_locked(self, rt: ConversationRuntime) -> tuple[float, float]:
        mc = self._seed_runtime_cal_from_model_locked(rt)
        if rt.ts_cal_think_once:
            eff_think = rt.tok_cal_think
        elif mc is not None and "think" in mc:
            eff_think = float(mc["think"])
        elif rt.ts_calibrated_once and not rt.ts_cal_resp_once:
            eff_think = rt.tok_calibration
        elif mc is not None and "overall" in mc and "resp" not in mc:
            eff_think = float(mc["overall"])
        else:
            eff_think = 1.0

        if rt.ts_cal_resp_once:
            eff_resp = rt.tok_cal_resp
        elif mc is not None and "resp" in mc:
            eff_resp = float(mc["resp"])
        elif rt.ts_calibrated_once and not rt.ts_cal_think_once:
            eff_resp = rt.tok_calibration
        elif mc is not None and "overall" in mc and "think" not in mc:
            eff_resp = float(mc["overall"])
        else:
            eff_resp = 1.0
        return eff_think, eff_resp

    def _set_runtime_model_id_locked(self, rt: ConversationRuntime, new_model_id: str) -> None:
        new_mid = (new_model_id or "").strip()
        if not new_mid:
            return
        old_mid = rt.model_id
        if old_mid and old_mid != new_mid:
            old_key = self._model_cal_keys_locked(old_mid, rt.model_name, rt.model_display_name)[0]
            new_key = self._model_cal_keys_locked(new_mid, "", "")[0]
            rt.model_display_name = ""
            rt.routed_model_label = ""
            rt.max_tokens_exact = False
            if old_key and new_key and old_key != new_key:
                rt.model_name = ""
                rt.ts_calibrated_once = rt.ts_cal_think_once = rt.ts_cal_resp_once = False
                rt.tok_calibration = rt.tok_cal_think = rt.tok_cal_resp = 1.0
                rt.cache_exempt_next_turn = True
            rt.max_tokens = self._resolve_model_max_tokens_locked(new_mid, rt.model_name, "")
        rt.model_id = new_mid
        self._seed_runtime_cal_from_model_locked(rt)

    def _update_shared_model_cal_locked(
        self,
        rt: ConversationRuntime,
        overall: Optional[float],
        think: Optional[float],
        resp: Optional[float],
        gm_info: Optional[dict[str, Any]] = None,
        step_model: str = "",
        is_initial: bool = False,
    ) -> None:
        gm_mid = str(gm_info.get("model") or "").strip() if isinstance(gm_info, dict) else ""
        gm_resp = str(gm_info.get("responseModel") or "").strip() if isinstance(gm_info, dict) else ""
        gm_disp = str(gm_info.get("modelDisplayName") or "").strip() if isinstance(gm_info, dict) else ""
        explicit_mid = gm_mid or (step_model or "").strip()
        if explicit_mid and rt.model_id and explicit_mid != rt.model_id:
            m_id, m_name, m_disp = explicit_mid, gm_resp, gm_disp
        else:
            m_id = explicit_mid or rt.model_id
            m_name = gm_resp or rt.model_name
            m_disp = gm_disp or rt.model_display_name
        primary, keys = self._model_cal_keys_locked(m_id, m_name, m_disp)
        if not primary:
            return
        entry: Optional[dict[str, float]] = self._model_calibrations.get(primary)
        if entry is None:
            for k in keys[1:]:
                if (migrated := self._model_calibrations.pop(k, None)) is not None:
                    entry = dict(migrated)
                    break
        if entry is None:
            entry = {}
        changed = False
        for dim, val, (lo, hi) in (
            ("overall", overall, self.CAL_OVERALL_BOUNDS),
            ("think", think, self.CAL_THINK_BOUNDS),
            ("resp", resp, self.CAL_RESP_BOUNDS),
        ):
            if val is None or not math.isfinite(val):
                continue
            if is_initial and dim in entry:
                continue
            clamped = max(lo, min(hi, float(val)))
            if dim not in entry:
                entry[dim] = round(clamped, 4)
            else:
                entry[dim] = round(max(lo, min(hi, (0.35 * clamped) + (0.65 * float(entry[dim])))), 4)
            changed = True
        if ("think" in entry or "resp" in entry) and "overall" in entry:
            entry.pop("overall", None)
            changed = True
        if not changed:
            return
        entry["updatedAt"] = round(time.time(), 1)
        self._model_calibrations[primary] = entry
        if len(self._model_calibrations) > self.MAX_MODEL_CALIBRATIONS:
            oldest = sorted(
                self._model_calibrations.items(),
                key=lambda kv: float(kv[1].get("updatedAt") or 0.0),
            )[: len(self._model_calibrations) - self.MAX_MODEL_CALIBRATIONS]
            for old_k, _ in oldest:
                self._model_calibrations.pop(old_k, None)
        self._model_cal_dirty = True

    def _load_model_calibrations(self, force: bool = False) -> None:
        st_ns = stat_mtime_ns(str(self.model_cal_path))
        if st_ns <= 0:
            return
        with self._lock:
            if not force and self._model_cal_mtime_ns > 0 and st_ns == self._model_cal_mtime_ns:
                return
        try:
            raw = json.loads(self.model_cal_path.read_text(encoding="utf-8"))
        except Exception:
            return
        raw_models = raw.get("models") if isinstance(raw, dict) and isinstance(raw.get("models"), dict) else {}
        had_poisoned = any(
            isinstance(k, str) and isinstance(v, dict) and is_poisoned_claude_cal(k.strip().upper(), v)
            for k, v in raw_models.items()
        )
        had_placeholder = any(isinstance(k, str) and needs_model_label_refresh(k) for k in raw_models.keys())
        had_legacy_alias = any(
            isinstance(k, str)
            and (nk := normalize_model_cal_key(k))
            and nk != " ".join(k.strip().upper().split())
            for k in raw_models.keys()
        )
        loaded = parse_model_cal_dict(raw)
        with self._lock:
            self._model_cal_mtime_ns = st_ns
            if had_poisoned or had_placeholder or had_legacy_alias:
                for k in list(self._model_calibrations.keys()):
                    if needs_model_label_refresh(k):
                        self._model_calibrations.pop(k, None)
                    elif is_poisoned_claude_cal(k, self._model_calibrations[k]):
                        self._model_calibrations[k].pop("resp", None)
                        if not any(d in self._model_calibrations[k] for d in ("overall", "think", "resp")):
                            self._model_calibrations.pop(k, None)
                    else:
                        nk = normalize_model_cal_key(k)
                        if nk and nk != k:
                            old_entry = self._model_calibrations.pop(k)
                            cur_nk = self._model_calibrations.get(nk)
                            if cur_nk is None or float(old_entry.get("updatedAt") or 0.0) > float(cur_nk.get("updatedAt") or 0.0):
                                combined = dict(cur_nk or {})
                                combined.update(old_entry)
                            else:
                                combined = dict(old_entry)
                                combined.update(cur_nk)
                            if "think" in combined or "resp" in combined:
                                combined.pop("overall", None)
                            self._model_calibrations[nk] = combined
                self._model_cal_dirty = True
            for k, disk_item in loaded.items():
                cur = self._model_calibrations.get(k)
                if cur is None or float(disk_item.get("updatedAt") or 0.0) > float(cur.get("updatedAt") or 0.0):
                    self._model_calibrations[k] = dict(disk_item)
                else:
                    for dim in ("think", "resp", "overall"):
                        if dim not in cur and dim in disk_item and not (dim == "overall" and ("think" in cur or "resp" in cur)):
                            cur[dim] = disk_item[dim]
            if len(self._model_calibrations) > self.MAX_MODEL_CALIBRATIONS:
                oldest = sorted(
                    self._model_calibrations.items(),
                    key=lambda kv: float(kv[1].get("updatedAt") or 0.0),
                )[: len(self._model_calibrations) - self.MAX_MODEL_CALIBRATIONS]
                for old_k, _ in oldest:
                    self._model_calibrations.pop(old_k, None)
        if had_poisoned or had_placeholder or had_legacy_alias:
            self._persist_model_calibrations(force=True)

    def _persist_model_calibrations(self, force: bool = False) -> None:
        now = time.time()
        with self._lock:
            if not self._model_cal_dirty:
                return
            if not force and (now - self._last_model_cal_persist_at) < self.MODEL_CAL_PERSIST_INTERVAL_SEC:
                return
            known_mtime = self._model_cal_mtime_ns
            mem_models = {k: dict(v) for k, v in self._model_calibrations.items()}
            self._model_cal_dirty = False
            self._last_model_cal_persist_at = now

        disk_models: dict[str, dict[str, float]] = {}
        disk_ns = stat_mtime_ns(str(self.model_cal_path))
        if disk_ns > 0 and disk_ns != known_mtime:
            try:
                disk_models = parse_model_cal_dict(json.loads(self.model_cal_path.read_text(encoding="utf-8")))
            except Exception:
                disk_models = {}

        merged: dict[str, dict[str, float]] = {}
        for raw_k, v in disk_models.items():
            nk = normalize_model_cal_key(raw_k)
            if not nk or needs_model_label_refresh(nk):
                continue
            merged[nk] = dict(v)
        for raw_k, mem_item in mem_models.items():
            k = normalize_model_cal_key(raw_k)
            if not k or needs_model_label_refresh(k):
                continue
            d_item = merged.get(k)
            if d_item is None or float(mem_item.get("updatedAt") or 0.0) >= float(d_item.get("updatedAt") or 0.0):
                combined = dict(d_item or {})
                combined.update(mem_item)
                if "think" in combined or "resp" in combined:
                    combined.pop("overall", None)
                merged[k] = combined
            else:
                combined = dict(mem_item)
                combined.update(d_item)
                if "think" in combined or "resp" in combined:
                    combined.pop("overall", None)
                merged[k] = combined

        if len(merged) > self.MAX_MODEL_CALIBRATIONS:
            oldest = sorted(merged.items(), key=lambda kv: float(kv[1].get("updatedAt") or 0.0))[
                : len(merged) - self.MAX_MODEL_CALIBRATIONS
            ]
            for old_k, _ in oldest:
                merged.pop(old_k, None)

        write_json_atomic(self.model_cal_path, {"v": 1, "models": merged})
        new_ns = stat_mtime_ns(str(self.model_cal_path))
        with self._lock:
            self._model_cal_mtime_ns = new_ns
            for k, m_item in merged.items():
                cur = self._model_calibrations.get(k)
                if cur is None or float(m_item.get("updatedAt") or 0.0) > float(cur.get("updatedAt") or 0.0):
                    self._model_calibrations[k] = dict(m_item)

    def _calibrate_token_estimator_locked(
        self,
        rt: ConversationRuntime,
        step_idx: int,
        exact_output_tokens: int,
        exact_think_tokens: int = 0,
        exact_resp_tokens: int = 0,
        gm_info: Optional[dict[str, Any]] = None,
        step_model: str = "",
        is_initial: bool = False,
    ) -> None:
        raw_pair = rt.ts_step_raw_chars_by_idx.get(step_idx)
        if raw_pair is None or exact_output_tokens <= 0 or step_idx in rt.ts_calibrated_step_indices:
            return
        rt.ts_calibrated_step_indices.add(step_idx)
        raw_think, raw_resp = float(raw_pair[0]), float(raw_pair[1])
        is_invisible_think = raw_think <= 0.0 and exact_think_tokens > 0

        gm_mid = str(gm_info.get("model") or "").strip() if isinstance(gm_info, dict) else ""
        gm_resp = str(gm_info.get("responseModel") or "").strip() if isinstance(gm_info, dict) else ""
        gm_disp = str(gm_info.get("modelDisplayName") or "").strip() if isinstance(gm_info, dict) else ""
        explicit_mid = gm_mid or (step_model or "").strip()
        step_key = self._model_cal_keys_locked(explicit_mid, gm_resp, gm_disp)[0] if (explicit_mid or gm_resp or gm_disp) else ""
        rt_key = self._model_cal_keys_locked(rt.model_id, rt.model_name, rt.model_display_name)[0]
        apply_to_rt = not (step_key and rt_key and step_key != rt_key)

        obs_overall: Optional[float] = None
        obs_think: Optional[float] = None
        obs_resp: Optional[float] = None
        think_bundled_in_resp = bool(
            raw_think >= 10.0
            and exact_think_tokens == 0
            and exact_resp_tokens > 0
            and exact_resp_tokens >= int(exact_output_tokens * 0.95)
        )
        ov_lo, ov_hi = self.CAL_OVERALL_BOUNDS
        th_lo, th_hi = self.CAL_THINK_BOUNDS
        rs_lo, rs_hi = self.CAL_RESP_BOUNDS
        if (raw_sum := raw_think + raw_resp) >= 10.0 and not is_invisible_think:
            target = max(ov_lo, min(ov_hi, float(exact_output_tokens) / raw_sum))
            if exact_think_tokens == 0:
                obs_overall = target
            if apply_to_rt:
                if not rt.ts_calibrated_once:
                    rt.tok_calibration, rt.ts_calibrated_once = round(target, 4), True
                else:
                    rt.tok_calibration = round(max(ov_lo, min(ov_hi, (0.6 * target) + (0.4 * rt.tok_calibration))), 4)
        if raw_think >= 10.0 and exact_think_tokens > 0:
            t_thk = max(th_lo, min(th_hi, float(exact_think_tokens) / raw_think))
            obs_think = t_thk
            if apply_to_rt:
                if not rt.ts_cal_think_once:
                    rt.tok_cal_think, rt.ts_cal_think_once = round(t_thk, 4), True
                else:
                    rt.tok_cal_think = round(max(th_lo, min(th_hi, (0.6 * t_thk) + (0.4 * rt.tok_cal_think))), 4)
        if raw_resp >= 10.0 and exact_resp_tokens > 0 and not think_bundled_in_resp:
            t_rsp = max(rs_lo, min(rs_hi, float(exact_resp_tokens) / raw_resp))
            obs_resp = t_rsp
            if apply_to_rt:
                if not rt.ts_cal_resp_once:
                    rt.tok_cal_resp, rt.ts_cal_resp_once = round(t_rsp, 4), True
                else:
                    rt.tok_cal_resp = round(max(rs_lo, min(rs_hi, (0.6 * t_rsp) + (0.4 * rt.tok_cal_resp))), 4)
        if obs_overall is not None or obs_think is not None or obs_resp is not None:
            self._update_shared_model_cal_locked(
                rt, obs_overall, obs_think, obs_resp, gm_info=gm_info, step_model=step_model, is_initial=is_initial
            )

    def _finalize_planner_step_locked(
        self,
        rt: ConversationRuntime,
        idx: int,
        st: Optional[dict[str, Any]],
        gm_info: Optional[dict[str, Any]],
        now: float,
        is_initial: bool,
    ) -> None:
        finalize_planner_step_locked(
            rt=rt,
            idx=idx,
            st=st,
            gm_info=gm_info,
            now=now,
            is_initial=is_initial,
            eff_cal_fn=self._effective_tok_calibration_locked,
            calibrate_fn=self._calibrate_token_estimator_locked,
        )

    def _compute_token_speed_locked(self, rt: ConversationRuntime, now: float) -> dict[str, Any]:
        return compute_token_speed_locked(rt, now)

    def _compute_heartbeat_locked(
        self,
        rt: ConversationRuntime,
        now: float,
        stall_sec: int,
        log_fresh_map: Optional[dict[tuple[str, int], bool]] = None,
    ) -> dict[str, Any]:
        return compute_heartbeat_locked(
            rt,
            now,
            stall_sec,
            log_fresh_fn=self._is_step_log_recently_modified_cached,
            log_fresh_map=log_fresh_map,
        )

    # ------------------------------------------------------------------
    # Narrow On-Demand Read-Only SQLite Fallback Diagnosis
    # ------------------------------------------------------------------

    def _needs_sqlite_diagnosis_locked(
        self, rt: ConversationRuntime, summary: Optional[dict[str, Any]], now: float, stall_sec: int
    ) -> bool:
        """Skip online SQLite retry lookup when nativeRetry is active; diagnose disconnected errors or tool stalls."""
        if rt.native_retry is not None:
            return False
        if rt.has_error_step_hint or rt.db_latest_error is not None:
            return True
        for raw_st in (rt.raw_status, rt.raw_executor_loop_status, summary.get("status") if isinstance(summary, dict) else ""):
            if short_run_status(str(raw_st or "")) in ("ERROR", "FAILED", "ABORTED"):
                return True
        term = (
            rt.latest_termination_reason
            or (str(summary.get("latestExecutorTerminationReason") or "") if isinstance(summary, dict) else "")
        ).upper()
        if term and not any(ok in term for ok in NORMAL_TERM_KEYWORDS) and any(bad in term for bad in ANOMALY_TERM_KEYWORDS):
            return True

        if not (
            rt.composite_running
            or short_run_status(rt.raw_status) == "RUNNING"
            or short_run_status(rt.raw_executor_loop_status) == "RUNNING"
        ):
            return False

        fg_tool = find_foreground_running_step_locked(rt, include_planner=False)
        if isinstance(fg_tool, dict):
            if is_intentional_wait_step(str(fg_tool.get("toolName") or ""), str(fg_tool.get("type") or "")):
                return False
            eff_started = float(fg_tool.get("startedAt") or fg_tool.get("createdAt") or 0.0)
            running_since = float(fg_tool.get("runningSince") or 0.0)
            started = max(eff_started, running_since) if running_since > 0 else eff_started
            if stall_sec > 0 and started > 0 and (now - started) >= stall_sec:
                return True
        return bool(not rt.stream_connected and rt.last_stream_frame_at > 0 and (now - rt.last_stream_frame_at) >= 15.0)

    def _diagnose_sqlite_if_needed(self, cid: str, now: float, stall_sec: int) -> None:
        if not cid:
            return
        with self._lock:
            rt = self._runtimes.get(cid)
            if rt is None or not self._needs_sqlite_diagnosis_locked(rt, self._trajectories.get(cid), now, stall_sec):
                return
        self._diagnose_sqlite_anomaly(cid, force=False, include_recent_steps=False)

    def _diagnose_sqlite_anomaly(self, cid: str, force: bool = False, include_recent_steps: bool = False) -> None:
        if not cid:
            return
        db_file = self.app_data_dir / "conversations" / f"{safe_cid(cid)}.db"
        if (db_ns := stat_mtime_ns(str(db_file))) <= 0:
            return
        wal_ns, wal_sz = stat_mtime_and_size(str(db_file) + "-wal")
        sig = (db_ns, wal_ns, wal_sz)
        now = time.time()

        with self._lock:
            self._db_seen_cids[cid] = now
            rt = self._get_or_create_runtime(cid)
            rt.had_db_on_disk = True
            if not force and rt.db_sig == sig and (not include_recent_steps or rt.db_recent_steps):
                return

        res = diagnose_sqlite_anomaly_db(
            db_file, now=now, timeout=self.SQLITE_READ_TIMEOUT_SEC, include_recent_steps=include_recent_steps
        )
        if res is None:
            return

        with self._lock:
            rt = self._get_or_create_runtime(cid)
            prev_err = rt.db_latest_error
            rt.db_sig = sig
            origin_user_idx = int(res["originUserIdx"])
            if origin_user_idx >= 0:
                rt.last_user_input_idx = max(rt.last_user_input_idx, origin_user_idx)
            rt.db_latest_error = res["latestError"]
            db_steps = res["recentSteps"]
            if db_steps:
                rt.db_recent_steps = db_steps
                if (max_db_idx := max(int(d["idx"]) for d in db_steps)) + 1 > rt.total_steps:
                    rt.total_steps = max_db_idx + 1
                    rt.last_step_index = max(rt.last_step_index, max_db_idx)
            if rt.db_latest_error != prev_err:
                self._bump_rev_locked()

    def _scan_sqlite_bg_script(self, cid: str) -> None:
        if not cid:
            return
        db_file = self.app_data_dir / "conversations" / f"{safe_cid(cid)}.db"
        db_ns = stat_mtime_ns(str(db_file))
        if db_ns <= 0:
            with self._lock:
                if (rt := self._runtimes.get(cid)) is not None:
                    rt.db_bg_sig = (0, 0, 0)
                    if rt.db_bg_script is not None:
                        rt.db_bg_script = None
                        self._bump_rev_locked()
            return
        wal_ns, wal_sz = stat_mtime_and_size(str(db_file) + "-wal")
        sig = (db_ns, wal_ns, wal_sz)
        now = time.time()
        with self._lock:
            rt = self._get_or_create_runtime(cid)
            if rt.db_bg_sig == sig:
                return
            steps_snap = dict(rt.steps_by_idx)
            bg_indices_snap = collect_bg_step_indices_locked(rt)
            stream_live = bool(rt.stream_connected and rt.stream_initial_seen)
            traj_s = self._trajectories.get(cid)
            traj_short = short_run_status(str(traj_s.get("status") or "IDLE")) if isinstance(traj_s, dict) else "IDLE"
            is_sub = isinstance(traj_s, dict) and is_subagent_summary(cid, traj_s)
            is_conv_live_active = (
                self._is_subagent_live_running_locked(rt, traj_s or {}, traj_short)
                if is_sub
                else self._is_root_live_active_locked(rt, traj_s or {}, traj_short)
            )
            ls_start_ts = self._ls_start_ts

        ok, found = scan_sqlite_bg_script_db(
            db_file=db_file,
            cid=cid,
            steps_snap=steps_snap,
            bg_indices_snap=bg_indices_snap,
            stream_live=stream_live,
            is_conv_live_active=is_conv_live_active,
            ls_start_ts=ls_start_ts,
            now=now,
            log_fresh_fn=self._is_step_log_recently_modified_cached,
            timeout=self.SQLITE_READ_TIMEOUT_SEC,
        )
        if not ok:
            return
        with self._lock:
            rt = self._get_or_create_runtime(cid)
            rt.db_bg_sig = sig
            if rt.db_bg_script != found:
                rt.db_bg_script = found
                if found is None and not rt.stream_connected:
                    for st in rt.steps_by_idx.values():
                        if st.get("status") == "RUNNING" and st.get("toolName") in ("run_workflow", "run_command", "schedule"):
                            st["status"] = "DONE"
                self._bump_rev_locked()

    # ------------------------------------------------------------------
    # Disk Snapshot Persistence & GC
    # ------------------------------------------------------------------

    def _state_file_path(self, cid: str) -> Path:
        return self.state_dir / f"{safe_cid(cid)}.json"

    def _hydrate_runtime_from_disk_state(self, rt: ConversationRuntime) -> None:
        p = self._state_file_path(rt.cid)
        try:
            if not p.is_file() or not isinstance(disk := json.loads(p.read_text(encoding="utf-8")), dict):
                return
        except Exception:
            return

        with self._lock:
            rt.disk_hydrated = True
            for dk, attr in (
                ("modelId", "model_id"),
                ("modelName", "model_name"),
                ("modelDisplayName", "model_display_name"),
                ("workspaceName", "workspace_name"),
                ("workspacePath", "workspace_path"),
                ("branchName", "branch_name"),
            ):
                if isinstance(disk.get(dk), str) and disk[dk].strip() and not getattr(rt, attr):
                    setattr(rt, attr, disk[dk].strip())
            if rt.model_id or rt.model_name or rt.model_display_name:
                rt.model_label = self._resolve_model_label(rt.model_id, rt.model_name, rt.model_display_name)
            elif isinstance(disk.get("modelLabel"), str) and (lbl := disk["modelLabel"].strip()) and not needs_model_label_refresh(lbl):
                rt.model_label = lbl
            if not rt.routed_model_label and isinstance(disk.get("routedModelLabel"), str) and (rlbl := disk["routedModelLabel"].strip()):
                if rlbl != rt.model_label:
                    rt.routed_model_label = rlbl
            if bool(disk.get("hadDbOnDisk", False)):
                rt.had_db_on_disk = True
                self._db_seen_cids[rt.cid] = time.time()
            if isinstance(disk.get("numTotalSteps"), int) and disk["numTotalSteps"] > rt.total_steps:
                rt.total_steps = disk["numTotalSteps"]
            if isinstance(disk.get("lastStepIndex"), int) and disk["lastStepIndex"] > rt.last_step_index:
                rt.last_step_index = disk["lastStepIndex"]

            if isinstance(tu_state := disk.get("tokenUsageState"), dict) and tu_state.get("v") == 1:
                if isinstance(self_gm := tu_state.get("selfByGm"), dict) and not rt.usage_by_gm:
                    for gk, gvals in self_gm.items():
                        if isinstance(gvals, (list, tuple)) and len(gvals) >= 5:
                            rt.usage_by_gm[str(gk)] = (
                                max(0, to_int_safe(gvals[0])),
                                max(0, to_int_safe(gvals[1])),
                                max(0, to_int_safe(gvals[2])),
                                max(0, to_int_safe(gvals[3])),
                                max(0, to_int_safe(gvals[4])),
                            )
                if rt.last_turn_usage is None and isinstance(last_t := tu_state.get("lastTurn"), (list, tuple)) and len(last_t) >= 5:
                    rt.last_turn_usage = (
                        max(0, to_int_safe(last_t[0])),
                        max(0, to_int_safe(last_t[1])),
                        max(0, to_int_safe(last_t[2])),
                        max(0, to_int_safe(last_t[3])),
                        max(0, to_int_safe(last_t[4])),
                    )
                if isinstance(ch_map := tu_state.get("children"), dict):
                    for scid, cvals in ch_map.items():
                        if str(scid) not in rt.archived_children_usage and isinstance(cvals, (list, tuple)) and len(cvals) >= 6:
                            rt.archived_children_usage[str(scid)] = (
                                max(0, to_int_safe(cvals[0])),
                                max(0, to_int_safe(cvals[1])),
                                max(0, to_int_safe(cvals[2])),
                                max(0, to_int_safe(cvals[3])),
                                max(0, to_int_safe(cvals[4])),
                                max(0, to_int_safe(cvals[5])),
                            )
                if rt.cache_miss_streak == 0 and isinstance(tu_state.get("cacheMissStreak"), int) and not isinstance(tu_state.get("cacheMissStreak"), bool):
                    rt.cache_miss_streak = max(0, int(tu_state["cacheMissStreak"]))
                if not rt.last_cache_gm_key and isinstance(tu_state.get("lastCacheGmKey"), str):
                    rt.last_cache_gm_key = tu_state["lastCacheGmKey"].strip()
                if rt.folded_turn_count == 0 and isinstance(tu_state.get("foldedTurnCount"), int) and not isinstance(tu_state.get("foldedTurnCount"), bool):
                    rt.folded_turn_count = max(0, int(tu_state["foldedTurnCount"]))
                if rt.last_turn_at <= 0.0:
                    lt_ts = finite_float(tu_state.get("lastTurnAt"))
                    if lt_ts is not None and lt_ts > 0.0:
                        rt.last_turn_at = float(lt_ts)
                    elif rt.usage_by_gm:
                        upd_ts = finite_float(disk.get("updatedAt"))
                        if upd_ts is not None and upd_ts > 0.0:
                            rt.last_turn_at = float(upd_ts)
                if isinstance(ex_keys := tu_state.get("exemptKeys"), list):
                    for ek in ex_keys[:32]:
                        if isinstance(ek, str) and ek.strip():
                            rt.gm_exempt_cache_keys.add(ek.strip())
                if bool(tu_state.get("forkExemptApplied", False)):
                    rt.fork_exempt_applied = True
                if rt.last_cache_gm_key and rt.last_cache_gm_key in rt.gm_exempt_cache_keys:
                    rt.last_turn_cache_exempt = True
                rt.usage_hydrated = True

            if isinstance(cwu := disk.get("contextWindowUsage"), dict):
                was_unprobed = rt.tokens_used == 0
                if (d_used := int(cwu.get("used") or 0)) > 0 and was_unprobed:
                    rt.tokens_used = d_used
                    if rt.usage_hydrated:
                        rt.snapshot_probed_steps = max(rt.snapshot_probed_steps, rt.total_steps)
                if (d_max := int(cwu.get("max") or 0)) > 0 and cwu.get("maxExact") is True and (
                    was_unprobed or not rt.max_tokens_exact or rt.max_tokens <= 0
                ):
                    rt.max_tokens = d_max
                    rt.max_tokens_exact = True
                    self._record_model_max_tokens_locked(d_max, rt.model_id, rt.model_name, rt.model_label)
                if isinstance(grp := cwu.get("groups"), dict) and sum(rt.groups.values()) == 0:
                    rt.groups = {
                        "systemPrompt": max(0, int(grp.get("systemPrompt") or 0)),
                        "extensions": max(0, int(grp.get("extensions") or 0)),
                        "tools": max(0, int(grp.get("tools") or 0)),
                        "chatMessages": max(0, int(grp.get("chatMessages") or 0)),
                    }
                if not rt.raw_groups and isinstance(d_rg := cwu.get("rawGroups"), list):
                    rt.raw_groups = [
                        {
                            "name": str(g.get("name") or "")[:32],
                            "cat": str(g.get("cat") or "ext")[:8],
                            "tokens": max(0, to_int_safe(g.get("tokens"))),
                        }
                        for g in d_rg[:16]
                        if isinstance(g, dict) and str(g.get("name") or "").strip() and to_int_safe(g.get("tokens")) > 0
                    ]
                if (d_comp := max(0, to_int_safe(cwu.get("compactionCount")))) > rt.compaction_count:
                    rt.compaction_count = d_comp
                if was_unprobed and bool(cwu.get("estimatedAfterCompaction", False)):
                    rt.estimated_after_compaction = True
                if not rt.context_top_children and isinstance(d_tc := cwu.get("topChildren"), list):
                    rt.context_top_children = [
                        {
                            "group": (g_s := str(c.get("group") or "")[:32]),
                            "name": (n_s := str(c.get("name") or "")[:64]),
                            "displayName": humanize_context_driver(g_s, n_s),
                            "tokens": max(0, to_int_safe(c.get("tokens"))),
                        }
                        for c in d_tc[:6]
                        if isinstance(c, dict) and str(c.get("name") or "").strip() and to_int_safe(c.get("tokens")) > 0
                    ]
                    if rt.context_top_children:
                        rt.context_top_children_from_breakdown = True

            for fk, attr in (
                ("runBatchStartedAt", "run_batch_started_at"),
                ("justFinishedAt", "just_finished_at"),
                ("dismissedRecentAt", "dismissed_recent_at"),
            ):
                if isinstance(disk.get(fk), (int, float)) and float(disk[fk]) > 0:
                    setattr(rt, attr, float(disk[fk]))
            if isinstance(last_ts := disk.get("lastTokenSpeed"), dict) and rt.ts_last_completed is None and int(last_ts.get("outputTokens") or 0) > 0:
                rt.ts_last_completed = dict(last_ts)
            if rt.last_tool_batch_serial is None and isinstance(disk.get("lastToolBatchSerial"), bool):
                rt.last_tool_batch_serial = bool(disk["lastToolBatchSerial"])

    def _persist_runtime_state(self, cid: str) -> None:
        if self._is_subagent_cid(cid):
            return
        now = time.time()
        with self._lock:
            if (rt := self._runtimes.get(cid)) is None:
                return
            if len(rt.usage_by_gm) > 512:
                folded = list(rt.usage_by_gm.get("_folded") or (0, 0, 0, 0, 0))
                others = sorted(
                    ((k, v) for k, v in rt.usage_by_gm.items() if k != "_folded"),
                    key=lambda kv: (gm_key_rank(kv[0]), kv[0]),
                )
                cutoff = max(0, len(others) - 511)
                for _, fv in others[:cutoff]:
                    for i in range(5):
                        folded[i] += int(fv[i])
                if cutoff > 0:
                    base_folded_turns = (
                        rt.folded_turn_count if rt.folded_turn_count > 0 else (1 if "_folded" in rt.usage_by_gm else 0)
                    )
                    rt.folded_turn_count = base_folded_turns + cutoff
                    folded_tup = (int(folded[0]), int(folded[1]), int(folded[2]), int(folded[3]), int(folded[4]))
                    new_mem_map: dict[str, tuple[int, int, int, int, int]] = {"_folded": folded_tup}
                    for k, v in others[cutoff:]:
                        new_mem_map[k] = v
                    rt.usage_by_gm = new_mem_map
            self_by_gm_out: dict[str, list[int]] = {str(k): [int(x) for x in v[:5]] for k, v in rt.usage_by_gm.items()}
            exempt_sorted = sorted(
                (k for k in rt.gm_exempt_cache_keys if k in rt.usage_by_gm),
                key=lambda k: (gm_key_rank(k), k),
            )[-32:]
            token_usage_state = {
                "v": 1,
                "selfByGm": self_by_gm_out,
                "foldedTurnCount": max(0, int(rt.folded_turn_count)),
                "lastTurn": [int(x) for x in rt.last_turn_usage[:5]] if rt.last_turn_usage is not None else None,
                "children": {str(scid): [int(x) for x in tup[:6]] for scid, tup in rt.archived_children_usage.items()},
                "cacheMissStreak": max(0, int(rt.cache_miss_streak)),
                "lastCacheGmKey": str(rt.last_cache_gm_key),
                "lastTurnAt": round(float(rt.last_turn_at), 3) if rt.last_turn_at > 0.0 else 0.0,
                "exemptKeys": exempt_sorted,
                "forkExemptApplied": bool(rt.fork_exempt_applied),
            }
            payload: dict[str, Any] = {
                "conversationId": cid,
                "updatedAt": round(now, 3),
                "hadDbOnDisk": bool(rt.had_db_on_disk or cid in self._db_seen_cids),
                "modelId": rt.model_id,
                "modelName": rt.model_name or rt.model_id,
                "modelDisplayName": rt.model_display_name,
                "modelLabel": rt.model_label,
                "routedModelLabel": rt.routed_model_label,
                "workspaceName": rt.workspace_name,
                "workspacePath": rt.workspace_path,
                "branchName": rt.branch_name,
                "numTotalSteps": rt.total_steps,
                "lastStepIndex": rt.last_step_index,
                "runBatchStartedAt": rt.run_batch_started_at,
                "justFinishedAt": rt.just_finished_at,
                "dismissedRecentAt": rt.dismissed_recent_at,
                "contextWindowUsage": {
                    "used": rt.tokens_used,
                    "max": rt.max_tokens,
                    "maxExact": bool(rt.max_tokens_exact),
                    "groups": {
                        "systemPrompt": max(0, int(rt.groups.get("systemPrompt") or 0)),
                        "extensions": max(0, int(rt.groups.get("extensions") or 0)),
                        "tools": max(0, int(rt.groups.get("tools") or 0)),
                        "chatMessages": max(0, int(rt.groups.get("chatMessages") or 0)),
                    },
                    "rawGroups": [dict(g) for g in rt.raw_groups[:16]],
                    "compactionCount": max(0, int(rt.compaction_count)),
                    "estimatedAfterCompaction": bool(rt.estimated_after_compaction),
                    "topChildren": list(rt.context_top_children[:6]),
                },
                "lastTokenSpeed": dict(rt.ts_last_completed) if isinstance(rt.ts_last_completed, dict) else None,
                "lastToolBatchSerial": rt.last_tool_batch_serial,
                "tokenUsageState": token_usage_state,
            }
            rt.last_state_persist_at = now
            rt.dirty_state = False
            rt.disk_hydrated = True
        write_json_atomic(self._state_file_path(cid), payload)

    def _gc_disk_state_files(self) -> None:
        now = time.time()
        with self._lock:
            if (now - self._last_gc_at) < 600.0:
                return
            self._last_gc_at = now
            summaries = dict(self._trajectories)
            all_ls_safe = {safe_cid(k) for k in self._all_ls_cids} if self._all_ls_cids else set()
            if summaries:
                all_ls_safe.update(safe_cid(k) for k in summaries.keys())
            removed_safe = {safe_cid(k) for k in self._removed_cids.keys()}

        sub_safe_cids: set[str] = {
            safe_cid(k) for k, s in summaries.items() if isinstance(s, dict) and is_subagent_summary(k, s)
        }

        for folder in (self.plugin_data_dir, self.state_dir, self.nodes_dir):
            try:
                if folder.is_dir():
                    for tmp_f in folder.glob(".*.tmp"):
                        try:
                            if (now - float(tmp_f.stat().st_mtime)) > 60.0:
                                tmp_f.unlink(missing_ok=True)
                        except OSError:
                            pass
            except OSError:
                pass

        try:
            if self.state_dir.is_dir():
                kept: list[tuple[float, Path]] = []
                for f in self.state_dir.glob("*.json"):
                    try:
                        st_m = float(f.stat().st_mtime)
                        age = max(0.0, now - st_m)
                        drop_sub = f.stem in sub_safe_cids
                        drop_ls_absent = False
                        if all_ls_safe and f.stem not in all_ls_safe:
                            if f.stem in removed_safe or age > self.LS_ABSENT_STATE_TTL_SEC:
                                drop_ls_absent = True
                            elif not _UUID_LIKE_RE.fullmatch(f.stem) and age > 300.0:
                                drop_ls_absent = True
                        if drop_sub or drop_ls_absent or age > self.DISK_STATE_TTL_SEC:
                            f.unlink(missing_ok=True)
                        else:
                            kept.append((st_m, f))
                    except OSError:
                        pass
                if len(kept) > self.MAX_DISK_STATE_FILES:
                    kept.sort(key=lambda x: x[0], reverse=True)
                    for _, old_f in kept[self.MAX_DISK_STATE_FILES :]:
                        try:
                            old_f.unlink(missing_ok=True)
                        except OSError:
                            pass
        except OSError:
            pass

    # ------------------------------------------------------------------
    # Subagent / Swarm View Assembly & Live Activity Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _is_root_live_active_locked(
        rt: Optional[ConversationRuntime], summary: dict[str, Any], root_short_stat: str
    ) -> bool:
        if rt is not None and rt.stream_connected and rt.stream_initial_seen:
            live_act = (
                short_run_status(rt.raw_status) in ACTIVE_ROOT_STATUSES
                or short_run_status(rt.raw_executor_loop_status) in ACTIVE_ROOT_STATUSES
                or rt.ts_active_step_idx >= 0
            )
            if live_act:
                return True
            if root_short_stat in ACTIVE_ROOT_STATUSES:
                sum_mod = parse_iso_ts(str(summary.get("lastModifiedTime") or ""))
                if sum_mod > (rt.last_stream_frame_at + 0.5):
                    return True
            return False
        return root_short_stat in ACTIVE_ROOT_STATUSES

    @staticmethod
    def _is_subagent_live_running_locked(
        sub_rt: Optional[ConversationRuntime], summary: dict[str, Any], s_status: str
    ) -> bool:
        if bool(summary.get("killed", False)):
            return False
        has_sum_waiting = extract_waiting_step_from_summary(summary) is not None
        if sub_rt is not None and sub_rt.stream_connected and sub_rt.stream_initial_seen:
            live_run = (
                short_run_status(sub_rt.raw_status) in ACTIVE_SUBAGENT_STATUSES
                or short_run_status(sub_rt.raw_executor_loop_status) in ACTIVE_SUBAGENT_STATUSES
                or sub_rt.ts_active_step_idx >= 0
                or find_waiting_approval_step_locked(sub_rt) is not None
            )
            if live_run:
                return True
            if s_status in ACTIVE_SUBAGENT_STATUSES or has_sum_waiting:
                sum_mod = parse_iso_ts(str(summary.get("lastModifiedTime") or ""))
                if sum_mod > (sub_rt.last_stream_frame_at + 0.5):
                    return True
            return False
        return s_status in ACTIVE_SUBAGENT_STATUSES or has_sum_waiting

    @staticmethod
    def _has_active_schedule_timer_locked(sub_rt: Optional[ConversationRuntime]) -> bool:
        if sub_rt is None:
            return False
        bg_indices = collect_bg_step_indices_locked(sub_rt)
        for bg_idx in bg_indices:
            st = sub_rt.steps_by_idx.get(bg_idx)
            if isinstance(st, dict):
                if normalize_tool_key(str(st.get("toolName") or "")) == "schedule" and st.get("status") not in (
                    "CANCELED",
                    "CANCELLED",
                    "ERROR",
                    "FAILED",
                ):
                    return True
        for st in sub_rt.steps_by_idx.values():
            if not isinstance(st, dict):
                continue
            if normalize_tool_key(str(st.get("toolName") or "")) == "schedule" and st.get("status") == "RUNNING":
                return True
        return False

    def _is_waiting_swarm_worker_locked(
        self,
        sub_rt: Optional[ConversationRuntime],
        summary: dict[str, Any],
        term_reason: str,
        in_roster: bool = False,
    ) -> bool:
        sub_mod = parse_iso_ts(str(summary.get("lastModifiedTime") or summary.get("createdTime") or ""))
        if sub_mod <= 0.0 or sub_mod < (self._ls_start_ts - 2.0):
            return False
        if in_roster:
            return True
        parked_on_swarm_wait = "TERMINAL_CUSTOM_HOOK" in (term_reason or "").upper()
        if not parked_on_swarm_wait and sub_rt is not None and sub_rt.steps_by_idx:
            last_idx = max(sub_rt.steps_by_idx.keys())
            last_st = sub_rt.steps_by_idx.get(last_idx) or {}
            if normalize_tool_key(str(last_st.get("toolName") or "")) == "swarm_wait":
                parked_on_swarm_wait = True
        return parked_on_swarm_wait

    @staticmethod
    def _extract_subagent_activity_locked(
        sub_rt: ConversationRuntime, sub_bg: Optional[dict[str, Any]] = None, loop_running: bool = True
    ) -> tuple[str, float]:
        if loop_running:
            fg_step = find_foreground_running_step_locked(sub_rt, include_planner=True)
            if isinstance(fg_step, dict):
                stype = str(fg_step.get("type") or "")
                t_name = str(fg_step.get("toolName") or "").strip()
                eff_started = float(fg_step.get("startedAt") or fg_step.get("createdAt") or 0.0)
                run_since = float(fg_step.get("runningSince") or 0.0)
                started = max(eff_started, run_since) if run_since > 0.0 else eff_started
                if stype == "CORTEX_STEP_TYPE_PLANNER_RESPONSE":
                    return active_planner_phase_label(sub_rt), float(started or sub_rt.ts_step_created_at or 0.0)
                if t_name:
                    return t_name, started
            if sub_rt.ts_active_step_idx >= 0:
                return active_planner_phase_label(sub_rt), float(sub_rt.ts_step_created_at or 0.0)
        if isinstance(sub_bg, dict):
            bg_lbl = "后台工作流" if sub_bg.get("kind") == "workflow" else f"{sub_bg.get('toolName') or 'run_command'} (后台)"
            return bg_lbl, float(sub_bg.get("startedAt") or 0.0)
        return "执行中", 0.0

    def _build_task_subagents_and_swarm(
        self,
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
        return build_task_subagents_and_swarm(
            self,
            root_cid=root_cid,
            child_entries=child_entries,
            root_is_running=root_is_running,
            root_last_mod=root_last_mod,
            now_eval=now_eval,
            ensure_streams=ensure_streams,
            stall_sec=stall_sec,
            root_status=root_status,
            root_last_user_input=root_last_user_input,
        )

    # ------------------------------------------------------------------
    # Background Loop, Snapshot Probes & Log Freshness
    # ------------------------------------------------------------------

    def _spawn_snapshot_probes_async(
        self, probe_targets: list[str], child_probe_targets: Optional[list[tuple[str, str]]] = None
    ) -> None:
        c_targets = list(child_probe_targets or [])
        if not probe_targets and not c_targets:
            return
        with self._lock:
            if self._probe_worker_busy:
                return
            self._probe_worker_busy = True

        def _worker(targets: list[str], child_targets: list[tuple[str, str]]) -> None:
            try:
                for p_cid in targets:
                    if self._stop_event.is_set():
                        break
                    self._probe_snapshot_once(p_cid, timeout=8.0)
                for r_cid, sub_cid in child_targets:
                    if self._stop_event.is_set():
                        break
                    self._probe_child_usage_once(r_cid, sub_cid, timeout=6.0)
            finally:
                with self._lock:
                    self._probe_worker_busy = False

        threading.Thread(target=_worker, args=(list(probe_targets), c_targets), name="flow-pilot-snap-probe", daemon=True).start()

    def _background_loop(self) -> None:
        while not self._stop_event.is_set():
            self._sync_wake_event.clear()
            now = time.time()
            has_active = False
            try:
                self._load_config_safe(force=False)
                self._load_model_calibrations(force=False)
                self._persist_model_context_limits(force=False)
                self._sync_models_if_needed()
                fs_mut, _ = self._consume_fs_mutation_signal()
                if self._sync_trajectories(force=False, reason="fs" if fs_mut else "poll"):
                    self._gc_disk_state_files()

                probe_targets: list[str] = []
                child_probe_targets: list[tuple[str, str]] = []
                with self._lock:
                    cfg = dict(self.config)
                    stall_sec = int(cfg.get("stallThresholdSec") or 90)
                    monitored_roots = [cid for cid in self._streams.keys() if not self._is_subagent_cid(cid)]
                    if self._active_main_cid and self._active_main_cid not in monitored_roots:
                        monitored_roots.insert(0, self._active_main_cid)

                    if self._next_recent_expiry_at > 0.0 and now >= self._next_recent_expiry_at:
                        self._next_recent_expiry_at = 0.0
                        self._bump_rev_locked()

                    bg_scan_cids: list[str] = []
                    bg_seen: set[str] = set()
                    hot_root_ids: set[str] = set((cfg.get("hud") or {}).get("pinnedIds") or [])
                    if self._active_main_cid:
                        hot_root_ids.add(self._active_main_cid)

                    active_tick_fp: list[tuple[Any, ...]] = []
                    for r_cid, r_rt in self._runtimes.items():
                        is_rt_active = bool(r_rt.composite_running or r_rt.ts_active_step_idx >= 0)
                        if is_rt_active:
                            has_active = True
                            ts_snap = compute_token_speed_locked(r_rt, now)
                            hb_stalled = False
                            if stall_sec > 0 and r_rt.native_retry is None:
                                fg = find_foreground_running_step_locked(r_rt, include_planner=False)
                                if isinstance(fg, dict):
                                    fg_tool = str(fg.get("toolName") or "").strip()
                                    fg_type = str(fg.get("type") or "")
                                    if fg_tool and not fg.get("isDaemon") and not is_intentional_wait_step(fg_tool, fg_type):
                                        eff_s = float(fg.get("startedAt") or fg.get("createdAt") or 0.0)
                                        run_s = float(fg.get("runningSince") or 0.0)
                                        st_ts = max(eff_s, run_s) if run_s > 0.0 else eff_s
                                        if st_ts > 0.0 and (now - st_ts) >= stall_sec:
                                            hb_stalled = True
                            active_tick_fp.append(
                                (
                                    r_cid,
                                    bool(ts_snap.get("active")),
                                    str(ts_snap.get("phase") or ""),
                                    bool(ts_snap.get("isSilentThinking")),
                                    int(round(float(ts_snap.get("displayTokensPerSec") or 0.0))),
                                    hb_stalled,
                                )
                            )
                        if (r_rt.composite_running or r_rt.db_bg_script is not None) and not self._is_subagent_cid(r_cid):
                            bg_scan_cids.append(r_cid)
                            bg_seen.add(r_cid)
                        if r_rt.composite_running or (
                            r_rt.just_finished_at > 0 and (now - r_rt.just_finished_at) <= self.RECENT_HOLD_SEC
                        ):
                            hot_root_ids.add(r_cid)

                    if has_active:
                        tick_fp_t = tuple(sorted(active_tick_fp))
                        if (
                            self._last_bg_active_tick_fp is not None
                            and tick_fp_t != self._last_bg_active_tick_fp
                            and self._state_rev == self._last_built_rev
                        ):
                            self._bump_rev_locked()
                        self._last_bg_active_tick_fp = tick_fp_t
                    else:
                        self._last_bg_active_tick_fp = None

                    idle_roots: list[tuple[float, str, int]] = []
                    sub_entries: list[tuple[str, dict[str, Any], int]] = []
                    for k, s in self._trajectories.items():
                        if not isinstance(s, dict) or bool(s.get("killed", False)):
                            continue
                        s_cnt = int(s.get("stepCount") or 0)
                        if is_subagent_summary(k, s):
                            if s_cnt > 0:
                                sub_entries.append((k, s, s_cnt))
                        else:
                            idle_roots.append((summary_sort_ts(s), k, s_cnt))
                    idle_roots.sort(key=lambda x: x[0], reverse=True)

                    for sort_ts, r_cid, s_cnt in idle_roots[: self.MAX_BG_SCAN_ROOTS]:
                        if r_cid in bg_seen or s_cnt <= 0:
                            continue
                        if sort_ts > 0.0 and (now - sort_ts) > self.BG_SCAN_RECENT_WINDOW_SEC:
                            break
                        bg_scan_cids.append(r_cid)
                        bg_seen.add(r_cid)
                        if len(bg_scan_cids) >= self.MAX_BG_SCAN_ROOTS:
                            break
                    for sort_ts, r_cid, s_cnt in idle_roots[: self.MAX_SNAPSHOT_ROOTS]:
                        if r_cid in self._streams or r_cid in self._probing_cids or s_cnt <= 0:
                            continue
                        is_recent_or_hot = (r_cid in hot_root_ids) or (sort_ts > 0.0 and (now - sort_ts) <= 3600.0)
                        if not is_recent_or_hot:
                            continue
                        rt = self._get_or_create_runtime(r_cid)
                        if rt.probe_retry_after > now:
                            continue
                        if rt.snapshot_probed_steps < s_cnt:
                            probe_targets.append(r_cid)
                            if len(probe_targets) >= 2:
                                break

                    hot_root_ids.update(r_cid for _, r_cid, _ in idle_roots[:4])

                    sub_bg_candidates: list[tuple[float, str]] = []
                    waiting_sub_candidates: list[tuple[float, str]] = []
                    for k, s, s_cnt in sub_entries:
                        kind = classify_agent_kind(k, s)
                        if kind == "swarm_monitor":
                            continue
                        if resolve_root_cid(k, self._trajectories) not in hot_root_ids:
                            continue
                        sub_mod = parse_iso_ts(str(s.get("lastModifiedTime") or s.get("createdTime") or ""))
                        if k not in bg_seen and not (sub_mod > 0.0 and (now - sub_mod) > self.BG_SCAN_RECENT_WINDOW_SEC):
                            sub_bg_candidates.append((sub_mod, k))
                        if (
                            kind == "swarm_worker"
                            and k not in self._streams
                            and k not in self._probing_cids
                            and short_run_status(str(s.get("status") or "")) not in ACTIVE_SUBAGENT_STATUSES
                            and "TERMINAL_CUSTOM_HOOK" in str(s.get("latestExecutorTerminationReason") or "").upper()
                        ):
                            sub_rt = self._get_or_create_runtime(k)
                            if (
                                sub_rt.probe_retry_after <= now
                                and sub_rt.snapshot_probed_steps < s_cnt
                                and (sub_rt.tokens_used == 0 or sub_rt.ts_last_completed is None)
                            ):
                                waiting_sub_candidates.append((sub_mod, k))

                    sub_bg_candidates.sort(key=lambda x: x[0], reverse=True)
                    for _, sub_bg_cid in sub_bg_candidates[: self.MAX_SUB_BG_SCAN]:
                        bg_scan_cids.append(sub_bg_cid)
                        bg_seen.add(sub_bg_cid)
                    waiting_sub_candidates.sort(key=lambda x: x[0], reverse=True)
                    probe_targets.extend(w_cid for _, w_cid in waiting_sub_candidates[:2])
                    probe_targets_set = set(probe_targets)

                    child_check_roots: list[str] = []
                    seen_cr: set[str] = set()
                    for cand_r in ([self._active_main_cid] if self._active_main_cid else []) + [
                        r_cid for r_cid in hot_root_ids
                    ]:
                        if cand_r and cand_r not in seen_cr:
                            seen_cr.add(cand_r)
                            child_check_roots.append(cand_r)
                    for r_cid in child_check_roots:
                        r_rt = self._get_or_create_runtime(r_cid)
                        for sub_cid, sub_steps in self._raw_all_children_by_root.get(r_cid, []):
                            b_ent = self._child_probe_backoff.get(sub_cid)
                            if b_ent is not None and b_ent[1] > now:
                                continue
                            if (
                                sub_steps > 0
                                and sub_cid not in r_rt.archived_children_usage
                                and sub_cid not in self._streams
                                and sub_cid not in self._probed_historical_subs
                                and sub_cid not in self._probing_cids
                                and sub_cid not in probe_targets_set
                            ):
                                child_probe_targets.append((r_cid, sub_cid))
                                if len(child_probe_targets) >= 3:
                                    break
                        if len(child_probe_targets) >= 3:
                            break

                for sc_cid in bg_scan_cids:
                    self._scan_sqlite_bg_script(sc_cid)
                for cid in monitored_roots[: self.MAX_ACTIVE_STREAMS]:
                    self._diagnose_sqlite_if_needed(cid, now, stall_sec)
                if (probe_targets or child_probe_targets) and not self._stop_event.is_set():
                    self._spawn_snapshot_probes_async(probe_targets, child_probe_targets)
            except Exception:
                pass
            wait_sec = 0.50 if has_active else 2.5
            with self._lock:
                if self._pending_fs_mutation:
                    loop_now = time.time()
                    fs_min = self._effective_fs_min_interval_locked(loop_now)
                    rem_fs = fs_min - (loop_now - self._last_trajectories_sync_at) + 0.02
                    wait_sec = min(wait_sec, max(0.05, rem_fs))
            self._sync_wake_event.wait(timeout=wait_sec)

    def _is_subagent_cid(self, cid: str) -> bool:
        with self._lock:
            if cid in self._raw_parent_map:
                return True
            s = self._trajectories.get(cid)
        return is_subagent_summary(cid, s) if isinstance(s, dict) else False

    def _is_step_log_recently_modified(
        self, cid: str, step_idx: int, step_log_uri: str, now: float, fresh_sec: float = 30.0
    ) -> bool:
        candidates: list[Path] = []
        if step_log_uri and (lp := file_uri_to_local_path(step_log_uri)) is not None:
            candidates.append(lp)
        fallback = self.app_data_dir / "brain" / safe_cid(cid) / ".system_generated" / "tasks" / f"task-{step_idx}.log"
        if fallback not in candidates:
            candidates.append(fallback)
        for cand in candidates:
            try:
                st = os.stat(str(cand))
                if max(0.0, now - float(st.st_mtime)) < fresh_sec:
                    return True
            except OSError:
                continue
        return False

    def _is_step_log_recently_modified_cached(
        self, cid: str, step_idx: int, step_log_uri: str, now: float, fresh_sec: float = 30.0
    ) -> bool:
        key = (cid, int(step_idx), step_log_uri or "", int(round(fresh_sec)))
        now_m = time.monotonic()
        with self._lock:
            cached = self._log_fresh_cache.get(key)
            if cached is not None and (now_m - cached[0]) < 2.0 and abs(now - cached[1]) < 2.0:
                return cached[2]
        res = self._is_step_log_recently_modified(cid, step_idx, step_log_uri, now, fresh_sec=fresh_sec)
        with self._lock:
            if len(self._log_fresh_cache) > 128:
                self._log_fresh_cache.clear()
            self._log_fresh_cache[key] = (now_m, now, res)
        return res

    def _resolve_hb_log_fresh_map(
        self, cid: str, checks: list[tuple[int, str, float]], now: float
    ) -> dict[tuple[str, int], bool]:
        out: dict[tuple[str, int], bool] = {}
        for s_idx, s_uri, fresh_w in checks:
            if s_idx >= 0:
                out[(cid, s_idx)] = self._is_step_log_recently_modified_cached(cid, s_idx, s_uri, now, fresh_sec=fresh_w)
        return out

    # ------------------------------------------------------------------
    # Public HTTP API Operations
    # ------------------------------------------------------------------

    def owns_conversation(self, conversation_id: str) -> bool:
        if not (cid := (conversation_id or "").strip()):
            return True
        with self._lock:
            if cid in self._trajectories:
                return True
        fs_mut, _ = self._consume_fs_mutation_signal()
        if self._sync_trajectories(force=False, reason="fs" if fs_mut else "hint"):
            with self._lock:
                if cid in self._trajectories:
                    return True
        return False

    def get_local_tasks_payload(self, hint_conversation_id: str = "", now_override: Optional[float] = None) -> dict[str, Any]:
        return build_local_tasks_payload(
            self,
            hint_conversation_id=hint_conversation_id,
            now_override=now_override,
        )

    def dismiss_recent(self, conversation_id: str) -> dict[str, Any]:
        if not (cid := (conversation_id or "").strip()):
            return {"ok": True, "conversationId": ""}
        now = time.time()
        with self._lock:
            rt = self._get_or_create_runtime(cid)
            rt.dismissed_recent_at = max(now, rt.just_finished_at + 0.001)
            self._bump_rev_locked()
        self._persist_runtime_state(cid)
        return {"ok": True, "conversationId": cid}

    # ------------------------------------------------------------------
    # Manual Healing Controls (wake / cancel_step / cancel_invocation / force_stop_tree)
    # ------------------------------------------------------------------

    def resolve_target_cid(self, requested_cid: str = "", hint_cid: str = "", force_sync: bool = False) -> tuple[str, bool]:
        req = (requested_cid or "").strip()
        if req and req.lower() not in ("auto", "active", "__auto__", "null", "undefined"):
            return req, False
        fs_mut, _ = self._consume_fs_mutation_signal()
        self._sync_trajectories(force=force_sync, reason="force" if force_sync else ("fs" if fs_mut else "poll"))
        hint = (hint_cid or "").strip()
        with self._lock:
            if hint and hint.lower() not in ("auto", "active", "__auto__", "null", "undefined"):
                if isinstance(s_hint := self._trajectories.get(hint), dict):
                    meta = s_hint.get("trajectoryMetadata") if isinstance(s_hint.get("trajectoryMetadata"), dict) else {}
                    hint_root = str(meta.get("rootConversationId") or meta.get("parentConversationId") or hint).strip()
                    active_rt = self._runtimes.get(self._active_main_cid)
                    active_s = self._trajectories.get(self._active_main_cid, {})
                    active_running = bool(
                        (active_rt and active_rt.composite_running)
                        or short_run_status(str(active_s.get("status") or "")) in ACTIVE_ROOT_STATUSES
                    )
                    if not active_running and hint_root in self._trajectories:
                        return hint_root, True
            cid = (
                self._active_main_cid
                or (hint if hint in self._trajectories else "")
                or (self.default_env_cid if self.default_env_cid in self._trajectories else "")
            )
        return cid, True

    def _build_send_user_payload(self, cid: str, items: list[dict[str, Any]]) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "cascadeId": cid,
            "items": items,
            "deliveryStrategy": "MESSAGE_DELIVERY_STRATEGY_NEXT_INVOCATION",
        }
        with self._lock:
            rt, s = self._runtimes.get(cid), self._trajectories.get(cid)
            total_steps = max(rt.total_steps if rt else 0, int(s.get("stepCount") or 0) if isinstance(s, dict) else 0)
            model_id = (rt.model_id if rt and rt.model_id else "") or self._default_model_id
        if total_steps == 0 and items:
            planner_cfg: dict[str, Any] = {
                "conversational": {"plannerMode": "CONVERSATIONAL_PLANNER_MODE_DEFAULT", "agenticMode": True},
            }
            if model_id:
                planner_cfg["requestedModel"] = {"model": model_id}
            payload["cascadeConfig"] = {"plannerConfig": planner_cfg}
        return payload

    def _resolve_running_step_indices(self, cid: str, explicit_step_index: Optional[int]) -> list[int]:
        if isinstance(explicit_step_index, int) and explicit_step_index >= 0:
            return [explicit_step_index]
        with self._lock:
            if (rt := self._runtimes.get(cid)) is not None:
                fg_step = find_foreground_running_step_locked(rt, include_planner=False)
                if isinstance(fg_step, dict):
                    return [int(fg_step["idx"])]

        self._diagnose_sqlite_anomaly(cid, force=True, include_recent_steps=True)
        with self._lock:
            if (rt := self._runtimes.get(cid)) is None:
                return []
            s = self._trajectories.get(cid)
            traj_running = isinstance(s, dict) and short_run_status(str(s.get("status") or "")) == "RUNNING"
            if short_run_status(rt.raw_executor_loop_status) != "RUNNING" and short_run_status(rt.raw_status) != "RUNNING" and not traj_running:
                return []
            bg_indices = collect_bg_step_indices_locked(rt)
            floor_idx = current_turn_floor_idx_locked(rt)
            for dbs in rt.db_recent_steps:
                d_idx = int(dbs["idx"])
                known_st = rt.steps_by_idx.get(d_idx)
                if isinstance(known_st, dict) and (known_st.get("status") != "RUNNING" or bool(known_st.get("isDaemon"))):
                    continue
                if bool(dbs.get("isDaemon")):
                    continue
                if dbs.get("statusInt") == 2 and d_idx not in bg_indices and d_idx >= floor_idx:
                    return [d_idx]
        return []

    @staticmethod
    def _clear_cancelled_bg_steps_locked(
        rt: ConversationRuntime, indices: list[int], clear_all_bg: bool = False
    ) -> None:
        idx_set = set(indices)
        if isinstance(rt.db_bg_script, dict):
            if clear_all_bg or int(rt.db_bg_script.get("stepIndex", -1)) in idx_set:
                rt.db_bg_script = None
        for idx in idx_set:
            if isinstance(st := rt.steps_by_idx.get(idx), dict) and st.get("status") == "RUNNING":
                st["status"] = "CANCELED"
        if clear_all_bg:
            bg_indices = collect_bg_step_indices_locked(rt)
            for idx, st in rt.steps_by_idx.items():
                if not isinstance(st, dict) or st.get("status") != "RUNNING" or st.get("isDaemon"):
                    continue
                t_key = normalize_tool_key(str(st.get("toolName") or ""))
                s_key = normalize_tool_key(str(st.get("type") or ""))
                if idx in bg_indices or t_key in ("run_command", "run_workflow", "schedule") or s_key == "run_command":
                    st["status"] = "CANCELED"
            rt.bg_tasks_by_idx.clear()
        elif idx_set:
            for bg_k in [k for k, tup in rt.bg_tasks_by_idx.items() if tup and set(tup).issubset(idx_set)]:
                rt.bg_tasks_by_idx.pop(bg_k, None)

    def _clear_force_stopped_tree_local(self, cid: str, resp: Any) -> list[str]:
        stopped: list[str] = [cid]
        seen: set[str] = {cid}
        if isinstance(resp, dict):
            for rk in ("stoppedConversationIds", "conversationIds", "stoppedIds"):
                if isinstance(vals := resp.get(rk), list):
                    for v in vals:
                        if isinstance(v, str) and (vs := v.strip()) and vs not in seen:
                            seen.add(vs)
                            stopped.append(vs)
        with self._lock:
            for sub_cid, _ in self._raw_all_children_by_root.get(cid, []):
                if sub_cid and sub_cid not in seen:
                    seen.add(sub_cid)
                    stopped.append(sub_cid)
            for k, s in self._trajectories.items():
                if k not in seen and isinstance(s, dict) and is_subagent_summary(k, s):
                    if resolve_root_cid(k, self._trajectories) == cid:
                        seen.add(k)
                        stopped.append(k)
            for tcid in stopped:
                if (rt := self._runtimes.get(tcid)) is not None:
                    rt.composite_running = False
                    rt.raw_status = "CASCADE_RUN_STATUS_CANCELED"
                    rt.raw_executor_loop_status = ""
                    rt.native_retry = None
                    rt.ts_waiting_turn_since = 0.0
                    reset_active_token_speed_locked(rt)
                    self._clear_cancelled_bg_steps_locked(rt, list(rt.steps_by_idx.keys()), clear_all_bg=True)
                    rt.dirty_state = True
        return stopped

    def heal(
        self,
        conversation_id: str,
        mode: str,
        step_index: Optional[int] = None,
        text: str = "",
        kill_background_tasks: bool = False,
    ) -> dict[str, Any]:
        cid, _ = self.resolve_target_cid(conversation_id, force_sync=True)
        if not cid:
            raise ValueError("conversationId is required")
        m = (mode or "wake").strip().lower()

        if m == "wake":
            is_sub = self._is_subagent_cid(cid)
            if not is_sub:
                self._diagnose_sqlite_anomaly(cid, force=False)
            with self._lock:
                rt = self._runtimes.get(cid)
                s = self._trajectories.get(cid)
                traj_stat = short_run_status(str(s.get("status") or "IDLE")) if isinstance(s, dict) else "IDLE"
                if is_sub:
                    is_actively_running = self._is_subagent_live_running_locked(rt, s or {}, traj_stat)
                else:
                    is_actively_running = self._is_root_live_active_locked(rt, s or {}, traj_stat)
                    if not is_actively_running and rt is not None:
                        is_actively_running = bool(
                            short_run_status(rt.raw_status) in ACTIVE_ROOT_STATUSES
                            or short_run_status(rt.raw_executor_loop_status) in ACTIVE_ROOT_STATUSES
                            or rt.ts_active_step_idx >= 0
                        )
            if is_actively_running:
                return {
                    "ok": False,
                    "error": "already_running",
                    "conversationId": cid,
                    "mode": "wake",
                    "message": "任务仍在活跃运行或重试中，请先点击中断步骤后再唤醒",
                }
            if is_sub:
                msg_text = text.strip() or "[Flow Pilot] 用户触发唤醒检查：请检查当前子任务与后台状态并继续推进。"
                resp = self.rpc_call(
                    "SendAgentMessage",
                    {"recipient": cid, "senderId": "agy-flow-pilot", "displayTitle": "Flow Pilot", "content": msg_text},
                    timeout=4.0,
                    allow_retry=False,
                )
                via = "SendAgentMessage"
            else:
                prompt = text.strip() or "请从刚才中断或停滞的位置继续执行当前任务，无需重复已完成的工作。"
                resp = self.rpc_call(
                    "SendUserCascadeMessage",
                    self._build_send_user_payload(cid, [{"text": prompt}]),
                    timeout=5.0,
                    allow_retry=False,
                )
                via = "SendUserCascadeMessage"
            self.bump_rev()
            return {"ok": True, "conversationId": cid, "mode": "wake", "via": via, "response": resp}

        if m == "cancel_step":
            indices = self._resolve_running_step_indices(cid, step_index)
            if not indices and kill_background_tasks:
                with self._lock:
                    if (rt := self._runtimes.get(cid)) is not None:
                        if isinstance(bg_s := find_active_bg_script_locked(rt), dict) and int(bg_s.get("stepIndex", -1)) >= 0:
                            indices = [int(bg_s["stepIndex"])]
            if not indices:
                if kill_background_tasks:
                    resp = self.rpc_call(
                        "CancelCascadeInvocation",
                        {"cascadeId": cid, "killBackgroundTasks": True},
                        timeout=4.0,
                        allow_retry=False,
                    )
                    with self._lock:
                        if (rt := self._runtimes.get(cid)) is not None:
                            self._clear_cancelled_bg_steps_locked(rt, [], clear_all_bg=True)
                    self.bump_rev()
                    return {
                        "ok": True,
                        "conversationId": cid,
                        "mode": "cancel_step",
                        "via": "CancelCascadeInvocation",
                        "stepIndices": [],
                        "response": resp,
                    }
                return {"ok": True, "conversationId": cid, "mode": "cancel_step", "noop": True, "stepIndices": []}
            via = "CancelCascadeSteps"
            try:
                resp = self.rpc_call(
                    "CancelCascadeSteps",
                    {"cascadeId": cid, "stepIndices": indices},
                    timeout=4.0,
                    allow_retry=False,
                )
            except Exception:
                if not kill_background_tasks:
                    raise
                via = "CancelCascadeInvocation"
                resp = self.rpc_call(
                    "CancelCascadeInvocation",
                    {"cascadeId": cid, "killBackgroundTasks": True},
                    timeout=4.0,
                    allow_retry=False,
                )
            with self._lock:
                if (rt := self._runtimes.get(cid)) is not None:
                    self._clear_cancelled_bg_steps_locked(
                        rt, indices, clear_all_bg=bool(kill_background_tasks and via == "CancelCascadeInvocation")
                    )
            self.bump_rev()
            return {"ok": True, "conversationId": cid, "mode": "cancel_step", "via": via, "stepIndices": indices, "response": resp}

        if m == "cancel_invocation":
            resp = self.rpc_call(
                "CancelCascadeInvocation",
                {"cascadeId": cid, "killBackgroundTasks": bool(kill_background_tasks)},
                timeout=4.0,
                allow_retry=False,
            )
            if kill_background_tasks:
                with self._lock:
                    if (rt := self._runtimes.get(cid)) is not None:
                        self._clear_cancelled_bg_steps_locked(rt, [], clear_all_bg=True)
            self.bump_rev()
            return {"ok": True, "conversationId": cid, "mode": "cancel_invocation", "response": resp}

        if m == "force_stop_tree":
            resp = self.rpc_call(
                "ForceStopCascadeTree",
                {"conversationId": cid},
                timeout=5.0,
                allow_retry=False,
            )
            stopped_cids = self._clear_force_stopped_tree_local(cid, resp)
            self.bump_rev()
            return {
                "ok": True,
                "conversationId": cid,
                "mode": "force_stop_tree",
                "via": "ForceStopCascadeTree",
                "stoppedConversationIds": stopped_cids,
                "response": resp,
            }

        raise ValueError(f"Unsupported heal mode: {mode}")
