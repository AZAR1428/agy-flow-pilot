#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Narrow read-only SQLite fallback diagnosis for disconnected ERROR_MESSAGE and pre-window bg tasks."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Callable, Optional

from .proto_utils import (
    _ATTEMPT_RE,
    _DAEMON_JSON_RE,
    _DURATION_SEC_RE,
    _UUID_LIKE_RE,
    extract_proto_strings,
    is_quota_exhausted_text,
    parse_step_metadata_blob,
)
from .tunables import (
    GENUINE_STREAM_DROP_KEYWORDS,
    SERVER_RESTART_EXEMPT_KEYWORDS,
    TUNABLES,
)

_ERR_MESSAGE_KEYWORDS: tuple[str, ...] = (
    "interrupted due to server shutdown",
    "server shutdown",
    "server restart",
    "stream idle timeout",
    "stream was interrupted",
    "deadline exceeded",
    "api error",
    "resource_exhausted",
    "429",
    "quota",
    "rate limit",
    "exhausted your capacity",
    "request failed",
    "eof",
    "terminated",
)


def diagnose_sqlite_anomaly_db(
    db_file: Path,
    now: float,
    timeout: float = TUNABLES.SQLITE_READ_TIMEOUT_SEC,
    include_recent_steps: bool = False,
) -> Optional[dict[str, Any]]:
    """Read-only SQLite inspection for step_type=17 errors and recent steps."""
    conn: Optional[sqlite3.Connection] = None
    try:
        conn = sqlite3.connect(f"file:{db_file.as_posix()}?mode=ro", uri=True, timeout=timeout)
        cur = conn.cursor()
        origin_row = cur.execute(
            "SELECT COALESCE(MAX(idx), -1) FROM steps WHERE step_type = 14 AND status = 3"
        ).fetchone()
        origin_user_idx = int(origin_row[0] if (origin_row and origin_row[0] is not None) else -1)

        last_ok_row = cur.execute(
            "SELECT COALESCE(MAX(idx), -1) FROM steps WHERE idx > ? AND step_type = 15 AND status IN (2, 3)",
            (origin_user_idx,),
        ).fetchone()
        last_ok_idx = int(last_ok_row[0] if (last_ok_row and last_ok_row[0] is not None) else -1)
        err_floor_idx = max(origin_user_idx, last_ok_idx)
        consec_row = cur.execute(
            "SELECT COUNT(*) FROM steps WHERE step_type = 17 AND idx > ?",
            (err_floor_idx,),
        ).fetchone()
        consecutive_errors = int(consec_row[0] if (consec_row and consec_row[0] is not None) else 0)

        err_rows = cur.execute(
            "SELECT idx, status, metadata, error_details, step_payload FROM steps "
            "WHERE step_type = 17 AND idx > ? ORDER BY idx DESC LIMIT 8",
            (err_floor_idx,),
        ).fetchall()
        latest_err: Optional[dict[str, Any]] = None
        for e_idx, e_status, e_meta, e_details, e_payload in err_rows:
            if int(e_idx) <= err_floor_idx:
                continue
            meta_info = parse_step_metadata_blob(e_meta)
            err_texts = extract_proto_strings(e_details or b"") + extract_proto_strings(e_payload or b"")
            best_msg = next((s for s in err_texts if any(k in s.lower() for k in _ERR_MESSAGE_KEYWORDS)), "")
            if not best_msg and (non_uuid := [x for x in err_texts if not _UUID_LIKE_RE.fullmatch(x)]):
                best_msg = max(non_uuid, key=len)
            if best_msg:
                attempt_m = _ATTEMPT_RE.search(best_msg)
                low_msg = best_msg.lower()
                is_server_restart = any(rk in low_msg for rk in SERVER_RESTART_EXEMPT_KEYWORDS) or any(
                    any(rk in s.lower() for rk in SERVER_RESTART_EXEMPT_KEYWORDS) for s in err_texts
                )
                is_interrupted = (not is_server_restart) and any(
                    dk in low_msg for dk in GENUINE_STREAM_DROP_KEYWORDS
                )
                is_quota = (not is_server_restart) and (
                    is_quota_exhausted_text(best_msg) or any(is_quota_exhausted_text(s) for s in err_texts)
                )
                latest_err = {
                    "stepIndex": int(e_idx),
                    "status": int(e_status),
                    "message": best_msg[:360],
                    "isTimeout": "idle timeout" in low_msg or "deadline exceeded" in low_msg,
                    "isServerRestart": is_server_restart,
                    "isInterrupted": is_interrupted,
                    "isQuotaExhausted": is_quota,
                    "attempt": int(attempt_m.group(1)) if attempt_m else 0,
                    "consecutiveErrors": int(consecutive_errors),
                    "originTurnIdx": int(err_floor_idx),
                    "timestamp": meta_info["createdAt"] or now,
                }
                break

        db_steps: list[dict[str, Any]] = []
        if include_recent_steps or latest_err is not None:
            for r_idx, r_type, r_status, r_meta, r_payload in cur.execute(
                "SELECT idx, step_type, status, metadata, step_payload FROM steps ORDER BY idx DESC LIMIT 8"
            ).fetchall():
                m_info = parse_step_metadata_blob(r_meta)
                r_strs = extract_proto_strings(r_payload or b"") + extract_proto_strings(r_meta or b"")
                is_d = any(_DAEMON_JSON_RE.search(s) for s in r_strs)
                db_steps.append(
                    {
                        "idx": int(r_idx),
                        "stepTypeInt": int(r_type),
                        "statusInt": int(r_status),
                        "toolName": m_info["toolName"],
                        "isDaemon": is_d,
                        "createdAt": m_info["createdAt"],
                        "startedAt": m_info["startedAt"] or m_info["createdAt"],
                        "completedAt": m_info["completedAt"],
                    }
                )
        return {
            "originUserIdx": origin_user_idx,
            "latestError": latest_err,
            "recentSteps": db_steps,
        }
    except Exception:
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def scan_sqlite_bg_script_db(
    db_file: Path,
    cid: str,
    steps_snap: dict[int, dict[str, Any]],
    bg_indices_snap: set[int],
    stream_live: bool,
    is_conv_live_active: bool,
    ls_start_ts: float,
    now: float,
    log_fresh_fn: Callable[[str, int, str, float, float], bool],
    timeout: float = TUNABLES.SQLITE_READ_TIMEOUT_SEC,
) -> tuple[bool, Optional[dict[str, Any]]]:
    """Read-only SQLite scan for verified active status=2 background workflow/command/schedule steps."""
    conn: Optional[sqlite3.Connection] = None
    found: Optional[dict[str, Any]] = None
    try:
        conn = sqlite3.connect(f"file:{db_file.as_posix()}?mode=ro", uri=True, timeout=timeout)
        rows = conn.execute(
            "SELECT idx, step_type, metadata, step_payload FROM steps WHERE status = 2 ORDER BY idx DESC LIMIT 6"
        ).fetchall()
        for r_idx, _, r_meta, r_payload in rows:
            idx_int = int(r_idx)
            known_st = steps_snap.get(idx_int)
            if isinstance(known_st, dict) and (known_st.get("status") != "RUNNING" or bool(known_st.get("isDaemon"))):
                continue
            m_info = parse_step_metadata_blob(r_meta)
            tool_name = str(m_info.get("toolName") or "").strip()
            log_uri = ""
            duration_sec = 0.0
            if tool_name == "run_workflow":
                kind = "workflow"
            elif tool_name == "run_command":
                raw_blob = (r_payload or b"") + b"\x00" + (r_meta or b"")
                strs = extract_proto_strings(r_payload or b"") + extract_proto_strings(r_meta or b"")
                if any(_DAEMON_JSON_RE.search(s) for s in strs) or b'"is_daemon":true' in raw_blob.lower().replace(
                    b" ", b""
                ):
                    continue
                for s_val in strs:
                    low_s = s_val.lower()
                    if low_s.startswith("file://") and low_s.endswith(".log"):
                        log_uri = s_val.strip()
                        break
                kind = "command"
            elif tool_name == "schedule":
                raw_blob = (r_payload or b"") + b"\x00" + (r_meta or b"")
                strs = extract_proto_strings(r_payload or b"") + extract_proto_strings(r_meta or b"")
                if any(_DAEMON_JSON_RE.search(s) for s in strs) or b'"is_daemon":true' in raw_blob.lower().replace(
                    b" ", b""
                ):
                    continue
                for s_val in strs:
                    if m_dur := _DURATION_SEC_RE.search(s_val):
                        try:
                            val = float(m_dur.group(1))
                            if val > 0.0:
                                duration_sec = val
                                break
                        except ValueError:
                            pass
                kind = "schedule"
            else:
                continue

            started_at = float(m_info.get("startedAt") or m_info.get("createdAt") or 0.0)
            if started_at > 0.0 and started_at < (ls_start_ts - 2.0):
                continue
            if stream_live:
                confirmed_by_stream = (idx_int in bg_indices_snap) or (
                    isinstance(known_st, dict)
                    and known_st.get("status") == "RUNNING"
                    and not bool(known_st.get("isDaemon"))
                )
                if not confirmed_by_stream:
                    continue
            elif not is_conv_live_active:
                if idx_int not in bg_indices_snap:
                    if kind == "schedule":
                        if started_at <= 0.0:
                            continue
                        if duration_sec > 0.0:
                            if now > (started_at + duration_sec + 45.0):
                                continue
                        elif (now - started_at) > 3600.0:
                            continue
                    elif started_at <= 0.0 or not log_fresh_fn(
                        cid, idx_int, log_uri, now, float(TUNABLES.BG_SCRIPT_STALL_SILENCE_SEC)
                    ):
                        continue

            found = {
                "kind": kind,
                "toolName": tool_name,
                "stepIndex": idx_int,
                "startedAt": round(started_at, 3) if started_at > 0 else 0.0,
                "logUri": log_uri,
            }
            if duration_sec > 0.0:
                found["durationSec"] = round(duration_sec, 1)
            break
        return True, found
    except Exception:
        return False, None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
