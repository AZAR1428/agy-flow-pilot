#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Shared parsing, config sanitization, token accounting, context humanizer, and protobuf wire helpers."""

from __future__ import annotations

import ctypes
import datetime
import json
import math
import os
import re
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Optional

from .tunables import (
    DEFAULT_CONTEXT_MAX_TOKENS,
    DEFAULT_FAST_IO_CONFIG,
    DEFAULT_HUD_CONFIG,
    INTENTIONAL_WAIT_TOOLS,
    SAFE_CID_CHARS,
    TUNABLES,
)

_CJK_RE = re.compile(r"[\u2e80-\u9fff\uf900-\ufaff\u3000-\u303f\uff00-\uffef]")
_PAREN_NAME_RE = re.compile(r"\(([^()]+)\)\s*$")
_ISO_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?([+-]\d{2}:\d{2})?$")
_WIN_DRIVE_URI_RE = re.compile(r"^/[A-Za-z]:")
_UUID_LIKE_RE = re.compile(r"[0-9a-fA-F-]{32,40}")
_ATTEMPT_RE = re.compile(r"attempt\s+(\d+)", re.IGNORECASE)
_LOCALHOST_RE = re.compile(r"(?i)^localhost(?=:|$)")
_DAEMON_JSON_RE = re.compile(r'"[Ii]sDaemon"\s*:\s*true\b')
_DURATION_SEC_RE = re.compile(r'"[Dd]urationSeconds"\s*:\s*(\d+(?:\.\d+)?)')
_CLAUDE_VER_RE = re.compile(r"\b(?:sonnet|opus)[-_ ]+(\d+(?:[.-]\d+)?)\b", re.IGNORECASE)
_GEMINI_FLASH_VER_RE = re.compile(r"\b(\d+(?:[.-]\d+)?)[-_ ]*flash\b", re.IGNORECASE)
_TOKEN_SPEC_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*([km])?$", re.IGNORECASE)
_TOKEN_UNIT_RE = re.compile(r"\b(\d+(?:\.\d+)?)\s*([km])\b", re.IGNORECASE)
_DRIVER_NUM_PREFIX_RE = re.compile(r"^\s*(\d+)\s*[:\-]\s*(.+?)\s*$")
_GENERIC_WORD_RE = re.compile(r"(?i)\bgeneric\b")

_CONTEXT_TOKEN_KEYS = (
    "maxContextTokens",
    "contextWindowTokens",
    "contextWindow",
    "maxTokens",
    "maxContextLength",
    "contextLength",
    "contextWindowSize",
    "defaultContextWindow",
)

_WELL_KNOWN_DRIVER_LABELS: dict[str, str] = {
    "system prompt": "系统提示词",
    "chat messages": "对话历史",
    "tools": "工具声明",
    "mcp tools": "MCP 工具",
    "extensions": "扩展与技能",
    "rules": "规则配置",
    "user rules": "用户规则",
    "skills": "技能说明",
    "workflows": "工作流定义",
    "memories": "长期记忆",
    "workspace": "工作区信息",
    "open files": "已打开文件",
    "planner_response": "模型思考与回复",
    "checkpoint": "会话检查点",
    "user_input": "用户输入",
    "tool_response": "工具返回结果",
    "ephemeral_message": "临时系统消息",
    "conversation_history": "历史对话摘要",
    "run_command": "命令执行记录",
    "view_file": "文件读取内容",
    "code_action": "代码编辑记录",
    "error_message": "异常报错记录",
}


def normalize_tool_key(raw: str) -> str:
    s = (raw or "").strip()
    if s.upper().startswith("CORTEX_STEP_TYPE_"):
        s = s[17:]
    return s.lower()


def is_intentional_wait_step(tool_name: str, step_type: str = "") -> bool:
    if tn := normalize_tool_key(tool_name):
        if tn in INTENTIONAL_WAIT_TOOLS or tn.startswith("mcp_") or tn.startswith("call_mcp"):
            return True
    if st := normalize_tool_key(step_type):
        if st in INTENTIONAL_WAIT_TOOLS or st.startswith("mcp_") or st.startswith("call_mcp"):
            return True
    return False


def is_daemon_step_dict(st: dict[str, Any], tc: dict[str, Any]) -> bool:
    rc = st.get("runCommand")
    if isinstance(rc, dict) and bool(rc.get("isDaemon")):
        return True
    for key in ("argumentsJson", "arguments"):
        raw = tc.get(key)
        if isinstance(raw, str) and _DAEMON_JSON_RE.search(raw):
            return True
    return False


def extract_schedule_duration_sec(st: dict[str, Any], tc: dict[str, Any]) -> float:
    raw_d = st.get("durationSec")
    if isinstance(raw_d, (int, float)) and not isinstance(raw_d, bool) and float(raw_d) > 0.0:
        return float(raw_d)
    for key in ("argumentsJson", "arguments"):
        raw = tc.get(key)
        if isinstance(raw, str) and (m := _DURATION_SEC_RE.search(raw)):
            try:
                val = float(m.group(1))
                if val > 0.0:
                    return val
            except ValueError:
                pass
    return 0.0


def stat_mtime_ns(path_str: str) -> int:
    try:
        return os.stat(path_str).st_mtime_ns
    except OSError:
        return 0


def stat_mtime_and_size(path_str: str) -> tuple[int, int]:
    try:
        st = os.stat(path_str)
        return int(st.st_mtime_ns), int(st.st_size)
    except OSError:
        return 0, 0


def query_parent_ls_start_ts() -> float:
    """Best-effort discovery of parent language_server process start timestamp (Unix epoch)."""
    if os.name != "nt":
        return 0.0
    ppid = os.getppid()
    if ppid <= 0:
        return 0.0
    try:
        from ctypes import wintypes

        class _FILETIME(ctypes.Structure):
            _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        k32.GetProcessTimes.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_FILETIME),
            ctypes.POINTER(_FILETIME),
            ctypes.POINTER(_FILETIME),
            ctypes.POINTER(_FILETIME),
        ]
        k32.GetProcessTimes.restype = wintypes.BOOL
        k32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        k32.QueryFullProcessImageNameW.restype = wintypes.BOOL

        h = k32.OpenProcess(0x1000, False, ppid)
        if not h:
            return 0.0
        try:
            buf_len = wintypes.DWORD(512)
            name_buf = ctypes.create_unicode_buffer(512)
            if not k32.QueryFullProcessImageNameW(h, 0, name_buf, ctypes.byref(buf_len)):
                return 0.0
            if "language_server" not in name_buf.value.lower():
                return 0.0
            ct, et, kt, ut = _FILETIME(), _FILETIME(), _FILETIME(), _FILETIME()
            if not k32.GetProcessTimes(h, ctypes.byref(ct), ctypes.byref(et), ctypes.byref(kt), ctypes.byref(ut)):
                return 0.0
            ft_val = (int(ct.dwHighDateTime) << 32) | int(ct.dwLowDateTime)
            unix_ts = (ft_val - 116_444_736_000_000_000) / 10_000_000.0
            return unix_ts if (1_600_000_000.0 < unix_ts <= time.time() + 60.0) else 0.0
        finally:
            k32.CloseHandle(h)
    except Exception:
        return 0.0


def scandir_files_sig(dir_str: str, limit: int = 96) -> int:
    sig = stat_mtime_ns(dir_str)
    if sig <= 0:
        return 0
    try:
        with os.scandir(dir_str) as it:
            for idx, e in enumerate(it):
                if idx >= limit:
                    break
                if not e.name.startswith("."):
                    st = e.stat(follow_symlinks=False)
                    sig ^= (hash(e.name) & 0x7FFFFFFF) ^ st.st_mtime_ns ^ (st.st_size << 16)
    except OSError:
        pass
    return sig


def needs_model_label_refresh(label: str) -> bool:
    s = (label or "").strip()
    up = s.upper()
    return (not s) or up.startswith("MODEL_PLACEHOLDER_") or up.startswith("MODEL (M")


def parse_token_count(val: Any) -> int:
    if val is None or isinstance(val, bool):
        return 0
    if isinstance(val, (int, float)):
        if not math.isfinite(float(val)):
            return 0
        iv = int(round(float(val)))
        return iv if iv >= 1024 else 0
    if isinstance(val, str):
        s = val.strip().replace(",", "")
        if not s:
            return 0
        if m := _TOKEN_SPEC_RE.match(s):
            num = float(m.group(1))
            unit = (m.group(2) or "").lower()
            mult = 1_000_000 if unit == "m" else (1_000 if unit == "k" else 1)
            iv = int(round(num * mult))
            return iv if iv >= 1024 else 0
    return 0


def extract_model_max_tokens_from_config(item: dict[str, Any]) -> int:
    """Extract live per-model max context tokens from a ClientModelConfig dict if present."""
    if not isinstance(item, dict):
        return 0
    for k in _CONTEXT_TOKEN_KEYS:
        if (v := item.get(k)) is not None:
            if isinstance(v, dict):
                for nk in _CONTEXT_TOKEN_KEYS:
                    if (nv := parse_token_count(v.get(nk))) > 0:
                        return nv
            elif (pv := parse_token_count(v)) > 0:
                return pv
    for sub_k in ("modelInfo", "capabilities", "limits", "contextWindowConfig"):
        if isinstance(sub := item.get(sub_k), dict):
            for k in _CONTEXT_TOKEN_KEYS:
                if (pv := parse_token_count(sub.get(k))) > 0:
                    return pv
    opts = item.get("contextWindowOptions")
    if isinstance(opts, dict) and isinstance(opts.get("options"), list):
        opts = opts["options"]
    if isinstance(opts, list) and opts:
        ordered = [o for o in opts if isinstance(o, dict) and not bool(o.get("expensive"))] + [
            o for o in opts if isinstance(o, dict) and bool(o.get("expensive"))
        ]
        for opt in ordered:
            for k in _CONTEXT_TOKEN_KEYS:
                if (pv := parse_token_count(opt.get(k))) > 0:
                    return pv
            for tk in ("name", "description"):
                txt = str(opt.get(tk) or "").strip().replace(",", "")
                if txt and (m := _TOKEN_UNIT_RE.search(txt)):
                    num = float(m.group(1))
                    mult = 1_000_000 if m.group(2).lower() == "m" else 1_000
                    iv = int(round(num * mult))
                    if iv >= 1024:
                        return iv
    return 0


def infer_model_max_tokens(model_str: str, live_max_tokens: Optional[dict[str, int]] = None) -> int:
    s = (model_str or "").strip()
    if s and live_max_tokens:
        for cand in (s, s.upper()):
            if (live_val := live_max_tokens.get(cand)) and live_val > 0:
                return int(live_val)
    low = s.lower()
    if "claude" in low or "gpt" in low:
        return 200000
    if "flash" in low or "gemini" in low:
        return DEFAULT_CONTEXT_MAX_TOKENS
    return DEFAULT_CONTEXT_MAX_TOKENS


def live_tps(ts: Any) -> float:
    if not isinstance(ts, dict) or not bool(ts.get("active")) or str(ts.get("phase") or "") == "waiting_ttft":
        return 0.0
    try:
        val = float(ts.get("displayTokensPerSec") or 0.0)
        return val if (math.isfinite(val) and val > 0.0) else 0.0
    except (ValueError, TypeError):
        return 0.0


def to_int_safe(val: Any) -> int:
    if val is None or isinstance(val, bool):
        return 0
    try:
        return int(val)
    except (ValueError, TypeError):
        try:
            return int(float(str(val).strip()))
        except Exception:
            return 0


def finite_float(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
        return f if math.isfinite(f) else None
    except (ValueError, TypeError):
        return None


def sanitize_fast_io_config(_raw: Any = None, _base: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    return dict(DEFAULT_FAST_IO_CONFIG)


def _sanitize_topology_entry(entry: Any) -> Optional[dict[str, Any]]:
    if not isinstance(entry, dict):
        return None
    clean: dict[str, Any] = {}
    for pk in ("left", "top", "physX", "physY"):
        if pk in entry:
            if entry[pk] is None:
                clean[pk] = None
            else:
                pf = finite_float(entry[pk])
                if pf is not None and -16000.0 < pf < 32768.0:
                    clean[pk] = int(round(pf))
    for ck in ("x", "y"):
        if ck in entry:
            if entry[ck] is None:
                clean[ck] = None
            else:
                cf = finite_float(entry[ck])
                if cf is not None and -10000.0 < cf < 30000.0:
                    clean[ck] = int(round(cf))
    wf = finite_float(entry.get("width"))
    if wf is not None:
        clean["width"] = int(round(max(320.0, min(960.0, wf))))
    hf_raw = finite_float(entry.get("height"))
    if hf_raw is not None and hf_raw > 0.0:
        clean["height"] = int(round(max(34.0, min(4096.0, hf_raw))))
    if "customHeight" in entry:
        ch = entry["customHeight"]
        if ch is None or ch == "" or ch is False:
            clean["customHeight"] = None
        else:
            hf = finite_float(ch)
            if hf is not None:
                clean["customHeight"] = int(round(max(68.0, min(4096.0, hf)))) if hf > 0.0 else None
    ac = entry.get("anchorCorner")
    if isinstance(ac, str) and ac.strip().lower() in ("top-left", "top-right", "bottom-left", "bottom-right"):
        clean["anchorCorner"] = ac.strip().lower()
    dk = entry.get("dock")
    if isinstance(dk, str) and dk.strip().lower() in ("none", "left", "right"):
        clean["dock"] = dk.strip().lower()
    ed = entry.get("edgeDock")
    if isinstance(ed, str) and ed.strip().lower() in ("none", "left", "right"):
        clean["edgeDock"] = ed.strip().lower()
    upd_ms = finite_float(entry.get("updatedAtMs"))
    if upd_ms is not None and upd_ms > 0.0:
        clean["updatedAtMs"] = int(round(upd_ms))
    upd = finite_float(entry.get("updatedAt"))
    if upd is not None and upd >= 0.0:
        clean["updatedAt"] = round(upd, 3)
    return clean if clean else None


def _sanitize_positions_by_topology(raw_map: Any, base_map: Any = None) -> dict[str, dict[str, Any]]:
    max_entries = TUNABLES.HUD_POSITIONS_BY_TOPOLOGY_MAX
    merged: dict[str, dict[str, Any]] = {}
    if isinstance(base_map, dict):
        for k, v in base_map.items():
            if isinstance(k, str) and (ks := k.strip()[:128]):
                if (sv := _sanitize_topology_entry(v)) is not None:
                    merged[ks] = sv

    if raw_map is None:
        return _trim_topology_map(merged, max_entries)
    if isinstance(raw_map, dict):
        if len(raw_map) == 0:
            return {}
        for k, v in raw_map.items():
            if not isinstance(k, str) or not (ks := k.strip()[:128]):
                continue
            if v is None:
                merged.pop(ks, None)
            elif (sv := _sanitize_topology_entry(v)) is not None:
                # Re-insert at end to preserve LRU freshness
                merged.pop(ks, None)
                merged[ks] = sv
    return _trim_topology_map(merged, max_entries)


def _trim_topology_map(topo_map: dict[str, dict[str, Any]], max_entries: int) -> dict[str, dict[str, Any]]:
    if len(topo_map) <= max_entries:
        return topo_map
    keys = list(topo_map.keys())
    has_ts = any(("updatedAtMs" in topo_map[k] or "updatedAt" in topo_map[k]) for k in keys)
    if has_ts:
        keys.sort(
            key=lambda k: float(
                topo_map[k].get("updatedAtMs")
                or (float(topo_map[k].get("updatedAt") or 0.0) * 1000.0)
                or 0.0
            )
        )
    drop = len(keys) - max_entries
    for old_k in keys[:drop]:
        topo_map.pop(old_k, None)
    return topo_map


def sanitize_hud_config(raw: Any, base: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    out = dict(DEFAULT_HUD_CONFIG)
    out["positionsByTopology"] = {}
    out["pinnedIds"] = []
    out["hiddenIds"] = []
    if isinstance(base, dict):
        for k in DEFAULT_HUD_CONFIG:
            if k in base and k not in ("positionsByTopology", "pinnedIds", "hiddenIds"):
                out[k] = base[k]
        out["pinnedIds"] = list(base.get("pinnedIds") or [])
        out["hiddenIds"] = list(base.get("hiddenIds") or [])
        out["positionsByTopology"] = _sanitize_positions_by_topology(None, base.get("positionsByTopology"))
        cb0 = finite_float(base.get("clearIdleBeforeTs"))
        out["clearIdleBeforeTs"] = round(max(0.0, cb0), 3) if cb0 is not None else 0.0

    if isinstance(raw, dict):
        for bk in ("enabled", "alwaysOnTop", "idleAutoIcon", "edgeAutoHide"):
            if raw.get(bk) is not None:
                out[bk] = bool(raw[bk])
        if "viewMode" in raw:
            vm = raw.get("viewMode")
            if isinstance(vm, str) and vm.strip().lower() in ("icon", "pill", "stack"):
                out["viewMode"] = vm.strip().lower()
            else:
                out["viewMode"] = ""
        ed = raw.get("edgeDock")
        if isinstance(ed, str) and ed.strip().lower() in ("none", "left", "right"):
            out["edgeDock"] = ed.strip().lower()
        op = finite_float(raw.get("opacity"))
        if op is not None:
            if op > 1.05:
                op /= 100.0
            out["opacity"] = round(max(0.50, min(1.0, op)), 2)
        wf = finite_float(raw.get("width"))
        if wf is not None:
            out["width"] = int(round(max(320.0, min(960.0, wf))))
        if "customHeight" in raw:
            ch = raw["customHeight"]
            hf = None if (ch is None or ch == "" or ch is False) else finite_float(ch)
            if ch is None or ch == "" or ch is False:
                out["customHeight"] = None
            elif hf is not None:
                out["customHeight"] = int(round(max(68.0, min(4096.0, hf)))) if hf > 0.0 else None
        for ck in ("x", "y"):
            if ck in raw:
                if raw[ck] is None:
                    out[ck] = None
                else:
                    cf = finite_float(raw[ck])
                    if cf is not None and -10000.0 < cf < 30000.0:
                        out[ck] = int(round(cf))
        for pk in ("physX", "physY"):
            if pk in raw:
                if raw[pk] is None:
                    out[pk] = None
                else:
                    pf = finite_float(raw[pk])
                    if pf is not None and -16000.0 < pf < 32768.0:
                        out[pk] = int(round(pf))
        ac = raw.get("anchorCorner")
        if isinstance(ac, str) and ac.strip().lower() in ("top-left", "top-right", "bottom-left", "bottom-right"):
            out["anchorCorner"] = ac.strip().lower()
        if "positionsByTopology" in raw:
            out["positionsByTopology"] = _sanitize_positions_by_topology(
                raw.get("positionsByTopology"), out.get("positionsByTopology")
            )
        if isinstance(raw.get("pinnedIds"), list):
            seen_p: set[str] = set()
            cleaned_p: list[str] = []
            for item in raw["pinnedIds"]:
                if isinstance(item, str) and (s := item.strip()) and s not in seen_p:
                    seen_p.add(s)
                    cleaned_p.append(s)
                    if len(cleaned_p) >= 32:
                        break
            out["pinnedIds"] = cleaned_p
        if isinstance(raw.get("hiddenIds"), list):
            seen_h: set[str] = set()
            cleaned_h: list[str] = []
            for item in raw["hiddenIds"]:
                if isinstance(item, str) and (s := item.strip()) and s not in seen_h:
                    seen_h.add(s)
                    cleaned_h.append(s)
                    if len(cleaned_h) >= 256:
                        break
            out["hiddenIds"] = cleaned_h
        if "clearIdleBeforeTs" in raw:
            cb_raw = finite_float(raw.get("clearIdleBeforeTs"))
            out["clearIdleBeforeTs"] = round(max(0.0, cb_raw), 3) if cb_raw is not None else 0.0

    pinned_guard = set(out.get("pinnedIds") or [])
    if pinned_guard and out.get("hiddenIds"):
        out["hiddenIds"] = [x for x in out["hiddenIds"] if x not in pinned_guard]
    cb_norm = finite_float(out.get("clearIdleBeforeTs"))
    out["clearIdleBeforeTs"] = round(max(0.0, cb_norm), 3) if cb_norm is not None else 0.0

    if out.get("viewMode") not in ("icon", "pill", "stack"):
        out["viewMode"] = "icon" if bool(out.get("idleAutoIcon", True)) else "pill"
    out["idleAutoIcon"] = bool(out.get("idleAutoIcon", True))
    out["edgeAutoHide"] = bool(out.get("edgeAutoHide", True))
    if out.get("edgeDock") not in ("none", "left", "right"):
        out["edgeDock"] = "none"
    if not out["edgeAutoHide"]:
        out["edgeDock"] = "none"
    op0 = finite_float(out.get("opacity"))
    out["opacity"] = round(
        max(0.50, min(1.0, op0 / 100.0 if (op0 is not None and op0 > 1.05) else (op0 if op0 is not None else 0.96))),
        2,
    )
    wf0 = finite_float(out.get("width"))
    out["width"] = int(round(max(320.0, min(960.0, wf0)))) if wf0 is not None else 388
    if out.get("customHeight") is not None:
        hf0 = finite_float(out["customHeight"])
        out["customHeight"] = int(round(max(68.0, min(4096.0, hf0)))) if (hf0 is not None and hf0 > 0.0) else None
    for ck in ("x", "y"):
        if out.get(ck) is not None:
            cf0 = finite_float(out[ck])
            out[ck] = int(round(cf0)) if (cf0 is not None and -10000.0 < cf0 < 30000.0) else None
    for pk in ("physX", "physY"):
        if out.get(pk) is not None:
            pf0 = finite_float(out[pk])
            out[pk] = int(round(pf0)) if (pf0 is not None and -16000.0 < pf0 < 32768.0) else None
    if out.get("anchorCorner") not in ("top-left", "top-right", "bottom-left", "bottom-right"):
        out["anchorCorner"] = "top-right"
    out.pop("theme", None)
    return out


def extract_workspace_info(summary: dict[str, Any]) -> tuple[str, str, str]:
    meta = summary.get("trajectoryMetadata") if isinstance(summary.get("trajectoryMetadata"), dict) else {}
    ws_list = summary.get("workspaces")
    if not isinstance(ws_list, list) or not ws_list:
        ws_list = meta.get("workspaces") if isinstance(meta.get("workspaces"), list) else []
    raw_uri = branch = ""
    for w in ws_list:
        if isinstance(w, dict):
            u = str(w.get("workspaceFolderAbsoluteUri") or w.get("gitRootAbsoluteUri") or "").strip()
            if u:
                raw_uri = u
                branch = str(w.get("branchName") or "").strip()
                break
    if not raw_uri and isinstance(meta.get("workspaceUris"), list) and meta["workspaceUris"]:
        raw_uri = str(meta["workspaceUris"][0] or "").strip()
    if not raw_uri:
        return "", "", branch
    path_str = (
        urllib.parse.unquote(urllib.parse.urlsplit(raw_uri).path or "")
        if "://" in raw_uri
        else urllib.parse.unquote(raw_uri)
    )
    path_str = path_str.replace("\\", "/").rstrip("/")
    if _WIN_DRIVE_URI_RE.match(path_str):
        path_str = path_str[1:]
    name = path_str.rsplit("/", 1)[-1] if "/" in path_str else path_str
    return name, path_str, branch


def safe_cid(cid: str) -> str:
    return "".join(ch if ch in SAFE_CID_CHARS else "_" for ch in (cid or "").strip())


def normalize_ls_address(raw_addr: str) -> str:
    addr = (raw_addr or "").strip()
    for prefix in ("http://", "https://"):
        if addr.startswith(prefix):
            addr = addr[len(prefix) :]
            break
    return _LOCALHOST_RE.sub("127.0.0.1", addr.rstrip("/"))


def parse_iso_ts(iso_str: str) -> float:
    if not iso_str or not isinstance(iso_str, str) or not (s := iso_str.strip()):
        return 0.0
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        if m := _ISO_TS_RE.match(s):
            base, frac, tz = m.group(1), m.group(2) or "", m.group(3) or "+00:00"
            return datetime.datetime.fromisoformat(f"{base}.{(frac + '000000')[:6]}{tz}").timestamp()
        return datetime.datetime.fromisoformat(s).timestamp()
    except Exception:
        return 0.0


def short_run_status(raw: str) -> str:
    if not raw:
        return "UNKNOWN"
    s = str(raw).upper()
    for prefix in ("CASCADE_RUN_STATUS_", "CORTEX_STEP_STATUS_"):
        if s.startswith(prefix):
            return s[len(prefix) :]
    return s


def extract_subagent_name(*candidates: Any, fallback_cid: str = "") -> str:
    cleaned: list[str] = []
    for raw in candidates:
        if isinstance(raw, str) and (s := raw.strip()):
            if (m := _PAREN_NAME_RE.search(s)) and m.group(1).strip():
                return m.group(1).strip()
            cleaned.append(s)
    for s in cleaned:
        if s.lower() not in ("swarm_worker", "swarm worker", "subagent"):
            return s
    return cleaned[0] if cleaned else (f"子代理-{fallback_cid[:6]}" if fallback_cid else "子代理")


def parse_proto_duration_sec(val: Any) -> float:
    if val is None or isinstance(val, bool):
        return 0.0
    if isinstance(val, (int, float)):
        return max(0.0, float(val))
    if not (s := str(val).strip()):
        return 0.0
    if s.endswith("ms"):
        f = finite_float(s[:-2])
        return max(0.0, f / 1000.0) if f is not None else 0.0
    f = finite_float(s[:-1] if s.endswith("s") else s)
    return max(0.0, f) if f is not None else 0.0


def estimate_raw_text_tokens(text: str) -> float:
    if not text:
        return 0.0
    if text.isascii():
        return len(text) * 0.265
    cjk_count = len(_CJK_RE.findall(text))
    return (cjk_count * 0.62) + (max(0, len(text) - cjk_count) * 0.265)


def extract_tool_calls_text(tool_calls: Any) -> str:
    if not isinstance(tool_calls, list) or not tool_calls:
        return ""
    parts: list[str] = []
    for tc in tool_calls:
        if not isinstance(tc, dict):
            continue
        if isinstance(tc.get("name"), str) and tc["name"]:
            parts.append(tc["name"])
        for ak in ("argumentsJson", "arguments", "argsJson", "input"):
            av = tc.get(ak)
            if isinstance(av, str) and av:
                parts.append(av)
                break
            if isinstance(av, (dict, list)) and av:
                parts.append(json.dumps(av, ensure_ascii=False, separators=(",", ":")))
                break
    return "\n".join(parts)


def empty_token_speed() -> dict[str, Any]:
    return {
        "active": False,
        "phase": "idle",
        "phaseLabel": "空闲",
        "displayTokensPerSec": 0.0,
        "liveTokensPerSec": 0.0,
        "avgTokensPerSec": 0.0,
        "peakTokensPerSec": 0.0,
        "outputTokens": 0,
        "thinkingTokens": 0,
        "responseTokens": 0,
        "isExact": False,
        "ttftMs": 0,
        "elapsedGenSec": 0.0,
        "stepIndex": -1,
        "isSilentThinking": False,
        "thinkingElapsedSec": 0.0,
    }


def humanize_context_driver(group: str, name: str) -> str:
    """Translate raw/numeric/GENERIC context breakdown item names into clean readable labels."""
    g_raw = (group or "").strip()
    n_raw = (name or "").strip()
    g_low = g_raw.lower()

    step_num = ""
    tail = n_raw
    if m := _DRIVER_NUM_PREFIX_RE.match(n_raw):
        step_num = m.group(1).strip()
        tail = m.group(2).strip()

    tail_up = tail.upper()
    if tail_up.startswith("TOKEN_GROUP_TYPE_"):
        tail = tail_up[17:].replace("_", " ").strip().title()
        tail_up = tail.upper()
    elif tail_up.startswith("CORTEX_STEP_TYPE_"):
        tail = tail_up[17:].strip()
        tail_up = tail.upper()

    is_chat_group = ("chat" in g_low or "message" in g_low or "history" in g_low)
    suffix = f" #{step_num}" if (step_num and is_chat_group) else ""

    is_generic = (
        not tail
        or tail_up in ("GENERIC", "UNKNOWN", "DEFAULT", "MISC", "OTHER", "UNNAMED", "UNSPECIFIED")
        or bool(_GENERIC_WORD_RE.search(tail))
    )
    if is_generic:
        if "mcp" in g_low:
            return "MCP 工具声明"
        if "tool" in g_low:
            return "内置工具声明"
        if "system" in g_low:
            return "系统基础指令"
        if "rule" in g_low or "skill" in g_low or "ext" in g_low or "plugin" in g_low:
            return "扩展与规则说明"
        if is_chat_group:
            return f"对话消息{suffix}" if suffix else "对话历史消息"
        if "file" in g_low or "workspace" in g_low or "context" in g_low:
            return "工作区上下文"
        return "通用工具/规则上下文"

    if mapped := _WELL_KNOWN_DRIVER_LABELS.get(tail.lower()):
        return f"{mapped}{suffix}"

    if tail.lower().startswith("mcp_"):
        parts = tail[4:].split("_", 1)
        if len(parts) == 2 and parts[0] and parts[1]:
            return f"MCP · {parts[0]}:{parts[1]}"

    cleaned = _GENERIC_WORD_RE.sub("", tail).strip(" :-_")
    return (f"{cleaned}{suffix}" if cleaned else "通用工具/规则上下文")


def _gm_key_rank_local(gm_key: str) -> tuple[int, int]:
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


def _unpack_subagent_tuple(u: tuple[Any, ...]) -> tuple[int, int, int, int]:
    """Unpack 5-tuple into (in_tok, cache_tok, out_tok, think_tok) supporting both native and cache-write layouts."""
    if len(u) < 3:
        return (0, 0, 0, 0)
    u0 = max(0, to_int_safe(u[0]))
    u1 = max(0, to_int_safe(u[1]))
    u2 = max(0, to_int_safe(u[2]))
    if len(u) >= 5:
        u3 = max(0, to_int_safe(u[3]))
        u4 = max(0, to_int_safe(u[4]))
        # Detect (in, cache_read, cache_write, out, think) where both out and think exceed cache_write and think <= out
        if u3 > u2 and u4 > u2 and u4 <= u3:
            return (u0, u1, u3, u4)
        return (u0, u1, u2, u3)
    if len(u) == 4:
        return (u0, u1, u2, max(0, to_int_safe(u[3])))
    return (u0, u1, u2, 0)


def build_subagent_token_usage(
    in_tok: Any,
    cache_tok: int = 0,
    out_tok: int = 0,
    last_turn: Optional[tuple[int, int, int, int, int]] = None,
    cache_miss_streak: int = 0,
    last_turn_cache_exempt: bool = False,
    thinking_tok: int = 0,
) -> dict[str, Any]:
    """Build subagent tokenUsage block from either usage_by_gm dict or explicit integer sums."""
    if isinstance(in_tok, dict):
        s_in = s_cache = s_out = s_think = 0
        ranked: list[tuple[str, tuple[Any, ...]]] = []
        for k, v in in_tok.items():
            if not isinstance(v, (tuple, list)) or len(v) < 3:
                continue
            ui, uc, uo, ut = _unpack_subagent_tuple(tuple(v))
            s_in += ui
            s_cache += uc
            s_out += uo
            s_think += ut
            if str(k) != "_folded":
                ranked.append((str(k), tuple(v)))
        in_v, cache_v, out_v, think_v = s_in, s_cache, s_out, s_think
        if last_turn is None and ranked:
            ranked.sort(key=lambda kv: (_gm_key_rank_local(kv[0]), kv[0]))
            lt_raw = ranked[-1][1]
            li, lc, lo, lth = _unpack_subagent_tuple(lt_raw)
            last_turn = (li, lc, lo, lth, max(0, lo - lth))
    else:
        in_v = max(0, int(in_tok))
        cache_v = max(0, int(cache_tok))
        out_v = max(0, int(out_tok))
        think_v = max(0, int(thinking_tok))

    denom = in_v + cache_v
    has_cache = denom > 0
    l_in = max(0, int(last_turn[0])) if last_turn is not None else 0
    l_cache = max(0, int(last_turn[1])) if last_turn is not None else 0
    l_denom = l_in + l_cache
    l_pct = round((l_cache / l_denom) * 100.0, 1) if l_denom > 0 else None
    return {
        "netTokens": in_v + out_v,
        "inputTokens": in_v,
        "cacheReadTokens": cache_v,
        "outputTokens": out_v,
        "thinkingTokens": think_v,
        "cacheHitPct": round((cache_v / denom) * 100.0, 1) if has_cache else 0.0,
        "hasCacheData": has_cache,
        "lastTurnCacheHitPct": l_pct,
        "lastTurnCacheTokens": l_cache,
        "lastTurnInputTokens": l_in,
        "lastTurnTotalTokens": l_denom,
        "cacheMissStreak": max(0, int(cache_miss_streak)),
        "lastTurnCacheExempt": bool(last_turn_cache_exempt),
    }


def _pick_tok_int(usage: dict[str, Any], *keys: str) -> int:
    for k in keys:
        if (val := usage.get(k)) is not None:
            iv = max(0, to_int_safe(val))
            if iv > 0:
                return iv
    return 0


def extract_usage_dict_5(usage: Any) -> Optional[tuple[int, int, int, int, int]]:
    if not isinstance(usage, dict) or not usage:
        return None
    in_tok = _pick_tok_int(usage, "inputTokens", "promptTokenCount", "promptTokens")
    cache_tok = _pick_tok_int(usage, "cacheReadTokens", "cachedContentTokenCount", "cacheReadInputTokens")
    think_tok = _pick_tok_int(usage, "thinkingOutputTokens", "thinkingTokens")
    resp_tok = _pick_tok_int(usage, "responseOutputTokens", "responseTokens")
    out_tok = _pick_tok_int(usage, "outputTokens", "candidatesTokenCount", "completionTokens")
    if out_tok == 0:
        out_tok = think_tok + resp_tok
    if in_tok <= 0 and cache_tok <= 0 and out_tok <= 0 and think_tok <= 0 and resp_tok <= 0:
        return None
    return (in_tok, cache_tok, out_tok, think_tok, resp_tok)


def extract_full_usage(chat_m: dict[str, Any]) -> Optional[tuple[int, int, int, int, int]]:
    """Extract (in, cache, out, think, resp) from chatModel with retry deduplication."""
    if not isinstance(chat_m, dict):
        return None
    retry_infos = chat_m.get("retryInfos")
    if isinstance(retry_infos, list) and len(retry_infos) > 1:
        seen_attempts: dict[tuple[str, Any], tuple[int, int, int, int, int]] = {}
        for idx_r, ri in enumerate(retry_infos):
            if not isinstance(ri, dict):
                continue
            ri_usage = (
                ri.get("usage")
                if isinstance(ri.get("usage"), dict)
                else (ri["chatModel"].get("usage") if isinstance(ri.get("chatModel"), dict) else None)
            )
            u5 = extract_usage_dict_5(ri_usage)
            if u5 is None:
                continue
            dedup_id = str(ri.get("responseId") or "").strip() or str(ri.get("messageId") or "").strip()
            dedup_key: tuple[str, Any] = ("id", dedup_id) if dedup_id else ("idx", idx_r)
            if dedup_key not in seen_attempts:
                seen_attempts[dedup_key] = u5
        if seen_attempts:
            return (
                sum(u[0] for u in seen_attempts.values()),
                sum(u[1] for u in seen_attempts.values()),
                sum(u[2] for u in seen_attempts.values()),
                sum(u[3] for u in seen_attempts.values()),
                sum(u[4] for u in seen_attempts.values()),
            )
    return extract_usage_dict_5(chat_m.get("usage"))


def sum_usage_by_gm(
    usage_by_gm: dict[str, tuple[int, int, int, int, int]],
    folded_turn_count: int = 0,
) -> tuple[int, int, int, int, int, int]:
    s_in = s_cache = s_out = s_think = s_resp = 0
    non_folded_turns = 0
    has_folded = False
    for k, u in usage_by_gm.items():
        s_in += u[0]
        s_cache += u[1]
        s_out += u[2]
        s_think += u[3]
        s_resp += u[4]
        if k == "_folded":
            has_folded = True
        else:
            non_folded_turns += 1
    extra_turns = max(0, int(folded_turn_count)) if folded_turn_count > 0 else (1 if has_folded else 0)
    return (s_in, s_cache, s_out, s_think, s_resp, non_folded_turns + extra_turns)


def build_root_token_usage(
    self_usage_by_gm: dict[str, tuple[int, int, int, int, int]],
    last_turn: Optional[tuple[int, int, int, int, int]],
    children_usage: dict[str, tuple[int, int, int, int, int, int]],
    cache_miss_streak: int = 0,
    folded_turn_count: int = 0,
    last_turn_cache_exempt: bool = False,
) -> dict[str, Any]:
    s_in, s_cache, s_out, s_think, s_resp, s_turns = sum_usage_by_gm(
        self_usage_by_gm, folded_turn_count=folded_turn_count
    )
    sub_in = sub_cache = sub_out = sub_think = sub_resp = sub_turns = sub_cnt = 0
    for cu in children_usage.values():
        sub_in += cu[0]
        sub_cache += cu[1]
        sub_out += cu[2]
        sub_think += cu[3]
        sub_resp += cu[4]
        sub_turns += cu[5]
        if cu[5] > 0 or (cu[0] + cu[1] + cu[2]) > 0:
            sub_cnt += 1
    tot_in, tot_cache, tot_out = s_in + sub_in, s_cache + sub_cache, s_out + sub_out
    tot_think, tot_resp = s_think + sub_think, s_resp + sub_resp
    denom = tot_in + tot_cache
    has_cache = denom > 0
    hit_pct = round((tot_cache / denom) * 100.0, 1) if has_cache else 0.0

    l_in = max(0, int(last_turn[0])) if last_turn is not None else 0
    l_cache = max(0, int(last_turn[1])) if last_turn is not None else 0
    l_out_raw = max(0, int(last_turn[2])) if (last_turn is not None and len(last_turn) > 2) else 0
    l_think = max(0, int(last_turn[3])) if (last_turn is not None and len(last_turn) > 3) else 0
    l_resp = max(0, int(last_turn[4])) if (last_turn is not None and len(last_turn) > 4) else 0
    l_out = max(l_out_raw, l_think + l_resp)
    l_think_share = round(min(100.0, (l_think / l_out) * 100.0), 1) if l_out > 0 else 0.0
    is_overthinking = bool(
        l_think_share >= TUNABLES.OVERTHINK_SHARE_PCT and l_think >= TUNABLES.OVERTHINK_MIN_TOKENS
    )

    l_denom = l_in + l_cache
    l_pct = round((l_cache / l_denom) * 100.0, 1) if l_denom > 0 else None
    return {
        "netTokens": tot_in + tot_out,
        "grossTokens": tot_in + tot_cache + tot_out,
        "inputTokens": tot_in,
        "cacheReadTokens": tot_cache,
        "outputTokens": tot_out,
        "thinkingTokens": tot_think,
        "responseTokens": tot_resp,
        "selfThinkingTokens": s_think,
        "subagentsThinkingTokens": sub_think,
        "cacheHitPct": hit_pct,
        "hasCacheData": has_cache,
        "lastTurnCacheHitPct": l_pct,
        "lastTurnCacheTokens": l_cache,
        "lastTurnInputTokens": l_in,
        "lastTurnTotalTokens": l_denom,
        "lastTurnThinkingTokens": l_think,
        "lastTurnOutputTokens": l_out,
        "lastTurnThinkingShare": l_think_share,
        "isOverthinking": is_overthinking,
        "cacheMissStreak": max(0, int(cache_miss_streak)),
        "lastTurnCacheExempt": bool(last_turn_cache_exempt),
        "subNetTokens": sub_in + sub_out,
        "subCacheReadTokens": sub_cache,
        "subCount": sub_cnt,
        "turnCount": s_turns + sub_turns,
    }


def extract_usage_tokens(usage: Any) -> Optional[tuple[int, int, int]]:
    if not isinstance(usage, dict) or not usage:
        return None
    keys = (
        "outputTokens",
        "thinkingOutputTokens",
        "responseOutputTokens",
        "thinkingTokens",
        "responseTokens",
        "candidatesTokenCount",
        "completionTokens",
    )
    if not any(k in usage for k in keys):
        return None
    out_raw = usage.get("outputTokens")
    if out_raw is None:
        out_raw = usage.get("candidatesTokenCount") or usage.get("completionTokens")
    out_tok = max(0, to_int_safe(out_raw))
    think_tok = max(
        0,
        to_int_safe(
            usage.get("thinkingOutputTokens")
            if usage.get("thinkingOutputTokens") is not None
            else usage.get("thinkingTokens")
        ),
    )
    resp_tok = max(
        0,
        to_int_safe(
            usage.get("responseOutputTokens")
            if usage.get("responseOutputTokens") is not None
            else usage.get("responseTokens")
        ),
    )
    if out_tok <= 0 and think_tok <= 0 and resp_tok <= 0:
        return None
    if think_tok > 0 and resp_tok == 0 and out_tok > 0:
        return (out_tok, think_tok, out_tok - think_tok) if out_tok >= think_tok else (think_tok + out_tok, think_tok, out_tok)
    total_out = max(out_tok, think_tok + resp_tok)
    if think_tok == 0:
        resp_tok = total_out
    elif total_out > think_tok + resp_tok:
        resp_tok = total_out - think_tok
    return (total_out, think_tok, resp_tok)


# --- Minimal pure-Python protobuf wire helpers for on-demand read-only SQLite diagnosis ---


def decode_varint(buf: bytes, pos: int) -> tuple[int, int]:
    val = shift = 0
    n = len(buf)
    while pos < n:
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7
        if shift > 70:
            break
    return val, pos


def iter_proto_fields(buf: bytes):
    pos, n = 0, len(buf)
    while pos < n:
        tag, next_pos = decode_varint(buf, pos)
        if next_pos <= pos or tag == 0:
            break
        pos = next_pos
        field_no, wire = tag >> 3, tag & 0x07
        if wire == 0:
            v, pos = decode_varint(buf, pos)
            yield field_no, wire, v
        elif wire == 2:
            ln, pos = decode_varint(buf, pos)
            if ln < 0 or pos + ln > n:
                break
            yield field_no, wire, buf[pos : pos + ln]
            pos += ln
        elif wire == 1 and pos + 8 <= n:
            yield field_no, wire, buf[pos : pos + 8]
            pos += 8
        elif wire == 5 and pos + 4 <= n:
            yield field_no, wire, buf[pos : pos + 4]
            pos += 4
        else:
            break


def parse_proto_timestamp(ts_bytes: bytes) -> float:
    sec = nanos = 0
    for fno, wire, val in iter_proto_fields(ts_bytes):
        if fno == 1 and wire == 0:
            sec = int(val)
        elif fno == 2 and wire == 0:
            nanos = int(val)
    return (float(sec) + float(nanos) / 1e9) if sec > 0 else 0.0


def extract_proto_strings(buf: bytes, max_depth: int = 3) -> list[str]:
    if not buf or max_depth < 0:
        return []
    found: list[str] = []
    for _fno, wire, val in iter_proto_fields(buf):
        if wire != 2 or not isinstance(val, (bytes, bytearray)) or not val:
            continue
        try:
            text = val.decode("utf-8")
            if len(text) >= 4 and all(ch.isprintable() or ch in "\r\n\t" for ch in text):
                found.append(text.strip())
                continue
        except UnicodeDecodeError:
            pass
        if max_depth > 0:
            found.extend(extract_proto_strings(bytes(val), max_depth - 1))
    return found


def parse_step_metadata_blob(meta_blob: Optional[bytes]) -> dict[str, Any]:
    res: dict[str, Any] = {"createdAt": 0.0, "startedAt": 0.0, "completedAt": 0.0, "toolName": ""}
    if not meta_blob:
        return res
    timestamps: list[float] = []
    for fno, wire, val in iter_proto_fields(meta_blob):
        if wire == 2 and isinstance(val, (bytes, bytearray)):
            if fno in (1, 6, 7, 8):
                ts = parse_proto_timestamp(bytes(val))
                if ts > 1_600_000_000:
                    timestamps.append(ts)
                    if fno == 1 and res["createdAt"] <= 0:
                        res["createdAt"] = ts
            elif fno == 4:
                for tfno, twire, tval in iter_proto_fields(bytes(val)):
                    if twire == 2 and tfno == 2 and isinstance(tval, (bytes, bytearray)):
                        res["toolName"] = bytes(tval).decode("utf-8", errors="ignore").strip()
    if timestamps:
        if res["createdAt"] <= 0:
            res["createdAt"] = min(timestamps)
        res["startedAt"] = timestamps[0]
        if len(timestamps) >= 2:
            res["completedAt"] = max(timestamps)
    return res


def read_exact(stream: Any, n: int) -> Optional[bytearray]:
    if n <= 0:
        return bytearray()
    buf = bytearray(n)
    mv = memoryview(buf)
    pos = 0
    try:
        if hasattr(stream, "readinto"):
            while pos < n:
                got = stream.readinto(mv[pos:])
                if not got:
                    return None
                pos += got
        else:
            while pos < n:
                chunk = stream.read(n - pos)
                if not chunk:
                    return None
                mv[pos : pos + len(chunk)] = chunk
                pos += len(chunk)
    finally:
        mv.release()
    return buf


def loads_json_buf(buf: bytes | bytearray) -> Any:
    if not buf:
        return {}
    try:
        return json.loads(buf)
    except UnicodeDecodeError:
        return json.loads(bytes(buf).decode("utf-8", errors="replace"))


def file_uri_to_local_path(uri: str) -> Optional[Path]:
    raw = (uri or "").strip()
    if not raw:
        return None
    if "://" in raw:
        parsed = urllib.parse.urlsplit(raw)
        if parsed.scheme.lower() != "file":
            return None
        if parsed.netloc and parsed.netloc.lower() not in ("", "localhost", "127.0.0.1"):
            return None
        path_str = urllib.parse.unquote(parsed.path or "")
        if _WIN_DRIVE_URI_RE.match(path_str):
            path_str = path_str[1:]
        if os.name == "nt":
            path_str = path_str.replace("/", "\\")
        return Path(path_str) if path_str else None
    return Path(raw)


def extract_bg_task_step_indices(idx_key: int, task: dict[str, Any]) -> tuple[int, ...]:
    found: set[int] = set()
    if isinstance(snap := task.get("taskSnapshot"), dict):
        for sk in ("stepIndex", "originStepIndex", "sourceStepIndex"):
            if isinstance(v := snap.get(sk), int) and not isinstance(v, bool):
                found.add(v)
    if isinstance(step := task.get("step"), dict):
        meta = step.get("metadata") if isinstance(step.get("metadata"), dict) else {}
        src_info = (
            meta.get("sourceTrajectoryStepInfo") if isinstance(meta.get("sourceTrajectoryStepInfo"), dict) else {}
        )
        if isinstance(sv := src_info.get("stepIndex"), int) and not isinstance(sv, bool):
            found.add(sv)
    for tk in ("stepIndex", "idx"):
        if isinstance(v := task.get(tk), int) and not isinstance(v, bool):
            found.add(v)
    if not found:
        found.add(idx_key)
    return tuple(sorted(found))


def write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.parent / f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
        tmp.write_bytes(raw)
        os.replace(tmp, path)
    except Exception:
        try:
            path.write_bytes(raw)
        except Exception:
            pass
