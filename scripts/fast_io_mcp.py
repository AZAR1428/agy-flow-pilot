#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Zero-dependency lightweight read-only MCP Server for Flow Pilot v4.1.2 (`python -S -B -u` ready)."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import atexit
import base64
import json
import os
import re
import shutil
import subprocess
import threading
import time

SERVER_NAME = "fast_io"
SERVER_VERSION = "4.1.2"

MAX_OUTPUT_BYTES = 8_800          # Hard UTF-8 output cap across ALL tools (zero ~10KB spill)
MAX_OUTLINE_FILES = 30
MAX_GREP_QUERIES = 15
MAX_GREP_FILE_SIZE = 2_097_152    # 2 MB per-file grep/outline guard
MAX_STDIO_FRAME_BYTES = 4_194_304 # 4 MB defensive stdio Content-Length / JSONL frame cap
GREP_WALL_CLOCK_BUDGET_SEC = 12.0 # Hard per-call wall-clock cap to protect single-threaded stdio
MAX_REGEX_PATTERN_LEN = 1000
MAX_RG_JSON_EVENTS = 60_000
MAX_RG_STDOUT_BYTES = 32_000_000

DEFAULT_SKIP_DIRS = frozenset({
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
    ".tox", ".nox", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".next", ".nuxt", ".turbo", ".idea", ".vs", "obj", ".system_generated",
})

BINARY_EXTENSIONS = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp", ".tiff",
    ".mp3", ".mp4", ".wav", ".ogg", ".webm", ".avi", ".mov",
    ".zip", ".tar", ".gz", ".bz2", ".xz", ".7z", ".rar",
    ".exe", ".dll", ".so", ".dylib", ".pdb", ".obj", ".lib", ".a", ".o",
    ".pyc", ".pyo", ".pyd", ".whl", ".jar", ".class", ".wasm",
    ".ttf", ".otf", ".woff", ".woff2", ".eot",
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".db", ".sqlite", ".sqlite3", ".bin", ".dat", ".pack",
})

DEFAULT_STATS = {
    "grepCalls": 0,
    "globCalls": 0,
    "outlineCalls": 0,
    "totalCalls": 0,
    "filesScanned": 0,
    "rgCalls": 0,
}

_REGEX_META_CHARS = frozenset("$^.*+?[](){}|\\")
_INLINE_NO_M_RE = re.compile(r"\(\?[aiLmsux]*-[aiLmsux]*m")
_RG_BACKREF_RE = re.compile(r"(?<!\\)(?:\\\\)*\\[1-9]")
_RG_PY_INLINE_FLAG_RE = re.compile(r"\(\?[aiLmsux-]*[La]")
_RG_COUNT_STATS_SEARCHES_RE = re.compile(r"^\s*(\d+)\s+files?\s+searched\b")

_STATS_MEM_LOCK = threading.Lock()
_STATS_BUF_LOCK = threading.Lock()
_STATS_FLUSH_INTERVAL_SEC = 30.0
_STATS_FLUSH_BATCH_CALLS = 10
_STATS_IDLE_FLUSH_SEC = 2.0
_STATS_IDLE_TIMER: threading.Timer | None = None
_DEFER_STATS = False
_PENDING_STATS: dict[str, dict[str, int]] = {}
_PENDING_STATS_CALLS = 0
_PENDING_SINCE_MONO = 0.0
_RG_EXE_CACHE: tuple[bool, str | None] = (False, None)
_RG_EXE_LOCK = threading.Lock()
_IO_POOL = None
_IO_POOL_LOCK = threading.Lock()

_WIN_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _get_io_pool():
    global _IO_POOL
    if _IO_POOL is None:
        with _IO_POOL_LOCK:
            if _IO_POOL is None:
                from concurrent.futures import ThreadPoolExecutor

                _IO_POOL = ThreadPoolExecutor(max_workers=3, thread_name_prefix="fast-io")
    return _IO_POOL


def _safe_int(val, default: int, lo: int, hi: int) -> int:
    if isinstance(val, bool) or val is None:
        return default
    try:
        iv = int(val)
    except (ValueError, TypeError):
        return default
    return max(lo, min(hi, iv))


def _parse_bool(val, default: bool) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        s = val.strip().lower()
        if s in ("true", "1", "yes", "y", "on"):
            return True
        if s in ("false", "0", "no", "n", "off", ""):
            return False
    return default


def _get_grep_budget_sec() -> float:
    raw = os.environ.get("FAST_IO_GREP_TIMEOUT_SEC", "").strip()
    if raw:
        try:
            val = float(raw)
            if 0.2 <= val <= 60.0:
                return val
        except ValueError:
            pass
    return GREP_WALL_CLOCK_BUDGET_SEC


def _utf8_len(s: str) -> int:
    return len(s.encode("utf-8", errors="replace"))


def _clip_utf8_bytes(s: str, max_bytes: int) -> str:
    if max_bytes <= 0 or not s:
        return ""
    raw = s.encode("utf-8", errors="replace")
    if len(raw) <= max_bytes:
        return s
    return raw[:max_bytes].decode("utf-8", errors="ignore")


def _enforce_hard_cap(text: str, max_bytes: int = MAX_OUTPUT_BYTES, notice: str = "") -> str:
    if _utf8_len(text) <= max_bytes:
        return text
    tail = notice or "\n... [output capped at 8.8KB; narrow scope or use read_file]"
    tail_bytes = _utf8_len(tail)
    if tail_bytes >= max_bytes:
        return _clip_utf8_bytes(tail, max_bytes)
    avail = max_bytes - tail_bytes
    clipped = _clip_utf8_bytes(text, avail)
    nl = clipped.rfind("\n")
    if nl >= int(len(clipped) * 0.65):
        clipped = clipped[:nl]
    out = clipped.rstrip("\n") + tail
    if _utf8_len(out) > max_bytes:
        out = _clip_utf8_bytes(out, max_bytes)
    return out


def _compute_water_fill_budgets(needs: list[int], total_budget: int) -> list[int]:
    n = len(needs)
    if n == 0 or total_budget <= 0:
        return [0] * n
    sanitized = [max(0, int(v)) for v in needs]
    if sum(sanitized) <= total_budget:
        return sanitized
    budgets = [0] * n
    order = sorted(range(n), key=lambda i: sanitized[i])
    rem_budget = total_budget
    for pos, idx in enumerate(order):
        rem_count = n - pos
        fair = rem_budget // rem_count
        if sanitized[idx] <= fair:
            budgets[idx] = sanitized[idx]
            rem_budget -= sanitized[idx]
        else:
            extra = rem_budget - fair * rem_count
            for r_pos in range(pos, n):
                r_idx = order[r_pos]
                budgets[r_idx] = fair + (1 if (r_pos - pos) < extra else 0)
            break
    return budgets


def _home_dir() -> str:
    return os.environ.get("USERPROFILE") or os.environ.get("HOME") or os.path.expanduser("~")


def get_plugin_data_dir() -> str:
    d = os.environ.get("PLUGIN_DATA", "").strip()
    return d or os.path.join(_home_dir(), ".gemini", "antigravity", "plugin_data", "agy-flow-pilot")


def _write_stats_deltas(pdata: str, deltas: dict[str, int]) -> bool:
    clean = {k: int(v) for k, v in deltas.items() if k in DEFAULT_STATS and v}
    if not clean:
        return True
    stats_path = os.path.join(pdata, "fast_io_stats.json")
    lock_path = os.path.join(pdata, ".fast_io_stats.lock")

    with _STATS_MEM_LOCK:
        lock_fd = None
        locked = False
        tmp_path = ""
        try:
            if os.name == "nt":
                import msvcrt

                try:
                    lock_fd = open(lock_path, "a+b")
                except FileNotFoundError:
                    os.makedirs(pdata, exist_ok=True)
                    lock_fd = open(lock_path, "a+b")
                for _ in range(12):
                    try:
                        lock_fd.seek(0)
                        msvcrt.locking(lock_fd.fileno(), msvcrt.LK_NBLCK, 1)
                        locked = True
                        break
                    except OSError:
                        time.sleep(0.004)
                if not locked:
                    return False
            else:
                os.makedirs(pdata, exist_ok=True)

            cur = dict(DEFAULT_STATS)
            try:
                with open(stats_path, "rb") as fh:
                    loaded = json.loads(fh.read().decode("utf-8", errors="replace"))
                if isinstance(loaded, dict):
                    for k in DEFAULT_STATS:
                        rv = loaded.get(k, 0)
                        try:
                            cur[k] = int(float(rv)) if rv is not None else 0
                        except (ValueError, TypeError):
                            cur[k] = 0
                    if cur["totalCalls"] == 0:
                        legacy_sum = cur["grepCalls"] + cur["globCalls"] + cur["outlineCalls"]
                        if legacy_sum > 0:
                            cur["totalCalls"] = legacy_sum
            except Exception:
                pass

            for k, dv in clean.items():
                cur[k] = int(cur[k]) + int(dv)

            tmp_path = os.path.join(pdata, f".fast_io_stats.{os.getpid()}.{threading.get_ident()}.tmp")
            with open(tmp_path, "wb") as fh:
                fh.write(json.dumps(cur, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
            for attempt in range(4):
                try:
                    os.replace(tmp_path, stats_path)
                    tmp_path = ""
                    return True
                except PermissionError:
                    if attempt < 3:
                        time.sleep(0.005 * (attempt + 1))
                    else:
                        return False
            return True
        except Exception:
            return False
        finally:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            if lock_fd is not None:
                if locked and os.name == "nt":
                    try:
                        import msvcrt

                        lock_fd.seek(0)
                        msvcrt.locking(lock_fd.fileno(), msvcrt.LK_UNLCK, 1)
                    except Exception:
                        pass
                try:
                    lock_fd.close()
                except Exception:
                    pass


def _cancel_idle_stats_timer_locked() -> None:
    global _STATS_IDLE_TIMER
    t = _STATS_IDLE_TIMER
    _STATS_IDLE_TIMER = None
    if t is not None:
        try:
            t.cancel()
        except Exception:
            pass


def _idle_stats_flush_cb() -> None:
    global _STATS_IDLE_TIMER
    with _STATS_BUF_LOCK:
        _STATS_IDLE_TIMER = None
    flush_pending_stats(force=True)


def flush_pending_stats(force: bool = True) -> None:
    global _PENDING_STATS, _PENDING_STATS_CALLS, _PENDING_SINCE_MONO
    with _STATS_BUF_LOCK:
        if force:
            _cancel_idle_stats_timer_locked()
        if not _PENDING_STATS:
            return
        if not force:
            elapsed = (time.monotonic() - _PENDING_SINCE_MONO) if _PENDING_SINCE_MONO > 0.0 else 0.0
            if _PENDING_STATS_CALLS < _STATS_FLUSH_BATCH_CALLS and elapsed < _STATS_FLUSH_INTERVAL_SEC:
                return
            _cancel_idle_stats_timer_locked()
        snapshot = _PENDING_STATS
        _PENDING_STATS = {}
        _PENDING_STATS_CALLS = 0
        _PENDING_SINCE_MONO = 0.0
    failed: dict[str, dict[str, int]] = {}
    for pd, dl in snapshot.items():
        if not _write_stats_deltas(pd, dl):
            failed[pd] = dl
    if failed:
        with _STATS_BUF_LOCK:
            for pd, dl in failed.items():
                acc = _PENDING_STATS.setdefault(pd, {})
                for k, v in dl.items():
                    if k not in DEFAULT_STATS:
                        continue
                    acc[k] = int(acc.get(k, 0)) + int(v)
            if _PENDING_SINCE_MONO <= 0.0:
                _PENDING_SINCE_MONO = time.monotonic()


def update_fast_io_stats(plugin_data: str | None = None, **deltas: int) -> None:
    global _PENDING_STATS_CALLS, _PENDING_SINCE_MONO, _STATS_IDLE_TIMER
    if not deltas:
        return
    clean = {k: int(v) for k, v in deltas.items() if k in DEFAULT_STATS and v}
    if not clean:
        return
    pdata = plugin_data or get_plugin_data_dir()
    should_flush = False
    with _STATS_BUF_LOCK:
        acc = _PENDING_STATS.setdefault(pdata, {})
        for k, v in clean.items():
            acc[k] = int(acc.get(k, 0)) + int(v)
        _PENDING_STATS_CALLS += 1
        now = time.monotonic()
        if _PENDING_SINCE_MONO <= 0.0:
            _PENDING_SINCE_MONO = now
        if not _DEFER_STATS and (
            _PENDING_STATS_CALLS >= _STATS_FLUSH_BATCH_CALLS
            or (now - _PENDING_SINCE_MONO) >= _STATS_FLUSH_INTERVAL_SEC
        ):
            should_flush = True
        elif _DEFER_STATS and _STATS_IDLE_TIMER is None:
            t = threading.Timer(_STATS_IDLE_FLUSH_SEC, _idle_stats_flush_cb)
            t.daemon = True
            _STATS_IDLE_TIMER = t
            t.start()
    if should_flush:
        flush_pending_stats(force=True)


atexit.register(flush_pending_stats)


def check_safe_local_path(raw_path, allow_directory: bool = True) -> tuple[bool, str, str]:
    if not isinstance(raw_path, str):
        return False, "", "路径参数必须为非空字符串"
    s = raw_path.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
        s = s[1:-1].strip()
    if not s:
        return False, "", "路径不能为空"
    if any(ord(ch) < 32 for ch in s):
        return False, "", "路径包含非法控制字符"

    if s[:5].lower() == "file:":
        if len(s) >= 8 and s[:8].lower() == "file:///":
            rest = s[8:]
            if "%" in rest:
                import urllib.parse

                rest = urllib.parse.unquote(rest)
            if os.name == "nt" and len(rest) >= 2 and rest[0].isalpha() and rest[1] == ":":
                s = rest
            elif os.name != "nt":
                s = "/" + rest.lstrip("/")
            else:
                s = rest
        elif s[:7].lower() == "file://":
            rest = s[7:]
            if "%" in rest:
                import urllib.parse

                rest = urllib.parse.unquote(rest)
            low_r = rest.lower()
            if low_r.startswith("localhost/"):
                rest = rest[len("localhost/") :]
            elif low_r.startswith("127.0.0.1/"):
                rest = rest[len("127.0.0.1/") :]
            if os.name == "nt":
                if len(rest) >= 3 and rest[0] == "/" and rest[1].isalpha() and rest[2] == ":":
                    rest = rest[1:]
                s = rest
            else:
                s = "/" + rest.lstrip("/")
        else:
            s = s[5:]

    if s.startswith("~"):
        home = _home_dir()
        s = home if s == "~" else (os.path.join(home, s[2:]) if s.startswith(("~/", "~\\")) else os.path.expanduser(s))

    norm = os.path.normpath(os.path.abspath(s))
    if not allow_directory and os.path.isdir(norm):
        return False, norm, f"目标路径是目录而非文件: {norm}"
    return True, norm, ""


def _check_safe_scan_root(norm_path: str) -> tuple[bool, str]:
    p = os.path.normpath(os.path.abspath(norm_path))
    p_clean = p[4:] if (os.name == "nt" and p.startswith(("\\\\?\\", "\\\\.\\")) and len(p) > 4) else p
    p_clean = os.path.normpath(p_clean)
    if os.path.dirname(p) == p or os.path.dirname(p_clean) == p_clean:
        return False, f"拒绝直接扫描盘符/文件系统根目录 ({p})，请指定具体子目录"
    home = os.path.normpath(os.path.abspath(_home_dir()))
    if os.path.normcase(p_clean.rstrip("\\/")) == os.path.normcase(home.rstrip("\\/")):
        return False, f"拒绝直接扫描用户家目录 ({p})，请指定具体项目子目录"
    return True, ""


def decode_text_bytes(raw: bytes, truncated: bool = False) -> str | None:
    if not raw:
        return ""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return raw.decode("utf-16")
        except UnicodeDecodeError as exc:
            if truncated and exc.start >= len(raw) - 2 and exc.start > 2:
                try:
                    return raw[: exc.start].decode("utf-16")
                except UnicodeDecodeError:
                    pass
            return None
    if b"\x00" in raw[:4096]:
        return None
    buf = raw[3:] if raw.startswith(b"\xef\xbb\xbf") else raw
    try:
        return buf.decode("utf-8")
    except UnicodeDecodeError as exc:
        if (truncated or len(buf) >= 65536) and exc.start >= len(buf) - 3 and exc.start > 0:
            try:
                return buf[: exc.start].decode("utf-8")
            except UnicodeDecodeError:
                pass
    utf8_rep = buf.decode("utf-8", errors="replace")
    rep_cnt = utf8_rep.count("\ufffd")
    if rep_cnt > 0 and rep_cnt <= max(4, len(buf) // 200):
        return utf8_rep
    try:
        return buf.decode("gb18030")
    except UnicodeDecodeError:
        pass
    if rep_cnt <= max(8, len(utf8_rep) // 5):
        return utf8_rep
    try:
        return buf.decode("latin-1")
    except UnicodeDecodeError:
        return utf8_rep


_GLOB_REGEX_CACHE: dict[tuple[str, bool], re.Pattern] = {}


def _compile_glob_regex(pat: str, case_insensitive: bool) -> re.Pattern:
    key = (pat, case_insensitive)
    cached = _GLOB_REGEX_CACHE.get(key)
    if cached is not None:
        return cached
    p = pat.replace("\\", "/")
    out: list[str] = ["^"]
    i = 0
    n = len(p)
    while i < n:
        ch = p[i]
        if ch == "*":
            if i + 1 < n and p[i + 1] == "*":
                if i + 2 < n and p[i + 2] == "/":
                    out.append("(?:.+/)?")
                    i += 3
                    continue
                out.append(".*")
                i += 2
                continue
            out.append("[^/]*")
            i += 1
        elif ch == "?":
            out.append("[^/]")
            i += 1
        elif ch == "[":
            j = i + 1
            if j < n and p[j] in ("!", "^"):
                j += 1
            if j < n and p[j] == "]":
                j += 1
            while j < n and p[j] != "]":
                j += 1
            if j >= n:
                out.append(re.escape(ch))
                i += 1
            else:
                cls = p[i + 1 : j]
                if cls.startswith("!"):
                    cls = "^" + cls[1:]
                out.append("[" + cls + "]")
                i = j + 1
        else:
            out.append(re.escape(ch))
            i += 1
    out.append("$")
    rx = re.compile("".join(out), re.IGNORECASE if case_insensitive else 0)
    if len(_GLOB_REGEX_CACHE) > 256:
        _GLOB_REGEX_CACHE.clear()
    _GLOB_REGEX_CACHE[key] = rx
    return rx


def _match_glob_pattern(rel_posix: str, name: str, full_posix: str, raw_pat: str) -> bool:
    pat = raw_pat.replace("\\", "/").strip()
    if not pat:
        return False
    ci = os.name == "nt"
    if "/" not in pat:
        return bool(_compile_glob_regex(pat, ci).match(name))
    clean = pat[2:] if pat.startswith("./") else pat
    rx = _compile_glob_regex(clean, ci)
    if rx.match(rel_posix):
        return True
    if full_posix and rx.match(full_posix):
        return True
    if clean.startswith("/"):
        rx2 = _compile_glob_regex(clean.lstrip("/"), ci)
        if rx2.match(rel_posix):
            return True
    return False


class _GitIgnoreMatcher:
    def __init__(self, root_dir: str) -> None:
        self.root_dir = os.path.normpath(root_dir)
        self._base_layers: list[tuple[str, list[tuple[bool, bool, bool, bool, str]]]] = []
        self._nested_layers: dict[str, tuple[str, list[tuple[bool, bool, bool, bool, str]]]] = {}
        self._checked_dirs: set[str] = set()
        candidates: list[tuple[str, str]] = []
        cur = self.root_dir
        for _ in range(8):
            gi = os.path.join(cur, ".gitignore")
            self._checked_dirs.add(os.path.normcase(cur))
            if os.path.isfile(gi):
                candidates.append((cur, gi))
            if os.path.isdir(os.path.join(cur, ".git")):
                break
            parent = os.path.dirname(cur)
            if not parent or parent == cur:
                break
            cur = parent
        for base_dir, gi_path in reversed(candidates):
            parsed = self._parse_file(gi_path)
            if parsed:
                self._base_layers.append((base_dir, parsed))

    def _parse_file(self, gi_path: str) -> list[tuple[bool, bool, bool, bool, str]]:
        rules: list[tuple[bool, bool, bool, bool, str]] = []
        try:
            with open(gi_path, "rb") as fh:
                raw = fh.read(65536)
            for line in (decode_text_bytes(raw, truncated=(len(raw) == 65536)) or "").splitlines():
                s = line.strip()
                if not s or s.startswith("#"):
                    continue
                neg = s.startswith("!")
                if neg:
                    s = s[1:].strip()
                if not s:
                    continue
                if s.startswith(r"\#") or s.startswith(r"\!"):
                    s = s[1:]
                dir_only = s.endswith("/")
                if dir_only:
                    s = s.rstrip("/")
                anchored = s.startswith("/")
                if anchored:
                    s = s.lstrip("/")
                if not s:
                    continue
                has_slash = anchored or ("/" in s)
                rules.append((neg, dir_only, anchored, has_slash, s))
        except Exception:
            pass
        return rules

    def ensure_dir_loaded(self, dir_path: str) -> None:
        norm_d = os.path.normpath(dir_path)
        key = os.path.normcase(norm_d)
        if key in self._checked_dirs:
            return
        self._checked_dirs.add(key)
        gi_path = os.path.join(norm_d, ".gitignore")
        if os.path.isfile(gi_path):
            parsed = self._parse_file(gi_path)
            if parsed:
                self._nested_layers[key] = (norm_d, parsed)

    def _eval_rules(
        self,
        base_dir: str,
        rules: list[tuple[bool, bool, bool, bool, str]],
        full_path: str,
        name: str,
        is_dir: bool,
        ignored: bool,
    ) -> bool:
        try:
            rel = os.path.relpath(full_path, base_dir).replace("\\", "/")
        except ValueError:
            return ignored
        if rel == "." or rel.startswith("../"):
            return ignored
        ci = os.name == "nt"
        for neg, dir_only, _anchored, has_slash, pat in rules:
            if dir_only and not is_dir:
                continue
            if has_slash:
                matched = bool(_compile_glob_regex(pat, ci).match(rel))
            else:
                matched = bool(_compile_glob_regex(pat, ci).match(name))
            if matched:
                ignored = not neg
        return ignored

    def is_ignored(self, full_path: str, name: str, is_dir: bool, skip_binary: bool = True) -> bool:
        low_name = name.lower()
        if is_dir and low_name in DEFAULT_SKIP_DIRS:
            return True
        if skip_binary and not is_dir and os.path.splitext(low_name)[1] in BINARY_EXTENSIONS:
            return True
        if not self._base_layers and not self._nested_layers:
            return False

        ignored = False
        for base_dir, rules in self._base_layers:
            ignored = self._eval_rules(base_dir, rules, full_path, name, is_dir, ignored)

        if self._nested_layers:
            anc_layers: list[tuple[str, list[tuple[bool, bool, bool, bool, str]]]] = []
            cur = os.path.dirname(os.path.normpath(full_path))
            root_nc = os.path.normcase(self.root_dir)
            for _ in range(32):
                cur_nc = os.path.normcase(cur)
                if cur_nc == root_nc:
                    break
                layer = self._nested_layers.get(cur_nc)
                if layer is not None:
                    anc_layers.append(layer)
                parent = os.path.dirname(cur)
                if not parent or parent == cur:
                    break
                cur = parent
            for base_dir, rules in reversed(anc_layers):
                ignored = self._eval_rules(base_dir, rules, full_path, name, is_dir, ignored)
        return ignored


_BRACE_RE = re.compile(r"\{([^{}]+)\}")


def _expand_glob_patterns(raw_glob: str) -> list[str]:
    if not raw_glob or not isinstance(raw_glob, str):
        return []
    s = raw_glob.strip()
    if not s:
        return []
    m = _BRACE_RE.search(s)
    if m:
        pre, suf = s[: m.start()], s[m.end() :]
        return [g for opt in m.group(1).split(",") if opt.strip() for g in _expand_glob_patterns(f"{pre}{opt.strip()}{suf}")]
    return [p.strip() for p in s.split(",") if p.strip()]


def _fmt_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes}B"
    kb = num_bytes / 1024.0
    return f"{kb:.1f}KB" if kb < 1024 else f"{kb / 1024.0:.2f}MB"


def _extract_path_list(args: dict) -> list[str]:
    raw_paths = args.get("paths")
    if isinstance(raw_paths, list):
        return [str(p) for p in raw_paths if isinstance(p, str) and p.strip()]
    if isinstance(raw_paths, str) and raw_paths.strip():
        return [raw_paths.strip()]
    if isinstance(args.get("path"), str) and args["path"].strip():
        return [args["path"].strip()]
    return []


# --- Tool 1: fast_io_grep (ripgrep-accelerated + isolated Python timeout worker fallback) ---

def _probe_windows_rg_candidates() -> str | None:
    if os.name != "nt":
        return None
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    prog_files = os.environ.get("ProgramFiles", "").strip()
    prog_x86 = os.environ.get("ProgramFiles(x86)", "").strip()
    prog_data = os.environ.get("ProgramData", "").strip() or r"C:\ProgramData"
    home = _home_dir()

    candidates: list[str] = []
    editor_roots = [r for r in (os.path.join(local_app, "Programs") if local_app else "", prog_files, prog_x86) if r]
    editor_subpaths = (
        os.path.join("cursor", "resources", "app", "node_modules", "@cursor", "ripgrep-win32-x64", "bin", "rg.exe"),
        os.path.join("cursor", "resources", "app", "node_modules", "@vscode", "ripgrep", "bin", "rg.exe"),
        os.path.join("Microsoft VS Code", "resources", "app", "node_modules", "@vscode", "ripgrep", "bin", "rg.exe"),
        os.path.join("Microsoft VS Code Insiders", "resources", "app", "node_modules", "@vscode", "ripgrep", "bin", "rg.exe"),
        os.path.join("Antigravity", "resources", "app", "node_modules", "@vscode", "ripgrep", "bin", "rg.exe"),
        os.path.join("Antigravity", "resources", "app", "node_modules", "@cursor", "ripgrep-win32-x64", "bin", "rg.exe"),
    )
    for root_dir in editor_roots:
        for rel in editor_subpaths:
            candidates.append(os.path.join(root_dir, rel))

    if local_app:
        candidates.append(os.path.join(local_app, "Microsoft", "WinGet", "Links", "rg.exe"))
    if home:
        candidates.append(os.path.join(home, "scoop", "shims", "rg.exe"))
        candidates.append(os.path.join(home, "scoop", "apps", "ripgrep", "current", "rg.exe"))
        candidates.append(os.path.join(home, ".cargo", "bin", "rg.exe"))
    if prog_data:
        candidates.append(os.path.join(prog_data, "chocolatey", "bin", "rg.exe"))

    for cand in candidates:
        if os.path.isfile(cand):
            return cand

    if local_app:
        wg_pkgs = os.path.join(local_app, "Microsoft", "WinGet", "Packages")
        try:
            with os.scandir(wg_pkgs) as it:
                for entry in it:
                    if entry.is_dir() and entry.name.lower().startswith("burntsushi.ripgrep"):
                        direct = os.path.join(entry.path, "rg.exe")
                        if os.path.isfile(direct):
                            return direct
                        try:
                            with os.scandir(entry.path) as sub_it:
                                for sub in sub_it:
                                    if sub.is_dir():
                                        nested = os.path.join(sub.path, "rg.exe")
                                        if os.path.isfile(nested):
                                            return nested
                        except OSError:
                            pass
        except OSError:
            pass
    return None


def _find_rg_executable() -> str | None:
    global _RG_EXE_CACHE
    if _parse_bool(os.environ.get("FAST_IO_DISABLE_RG"), False):
        return None
    with _RG_EXE_LOCK:
        probed, cached = _RG_EXE_CACHE
        if probed:
            if cached is None or os.path.isfile(cached):
                return cached
    found = shutil.which("rg") or _probe_windows_rg_candidates()
    with _RG_EXE_LOCK:
        _RG_EXE_CACHE = (True, found)
    return found


def _rg_supports_query(q_str: str, is_regex: bool) -> bool:
    if "\n" in q_str or "\r" in q_str:
        return False
    if not is_regex:
        return True
    if any(tok in q_str for tok in ("(?=", "(?!", "(?<=", "(?<!", "(?P=")):
        return False
    if _RG_BACKREF_RE.search(q_str) or _RG_PY_INLINE_FLAG_RE.search(q_str):
        return False
    return True


def _rg_decode_field(obj: dict) -> str:
    if not isinstance(obj, dict):
        return ""
    txt = obj.get("text")
    if isinstance(txt, str):
        return txt
    b64 = obj.get("bytes")
    if isinstance(b64, str):
        try:
            raw = base64.b64decode(b64)
            return decode_text_bytes(raw) or raw.decode("utf-8", errors="replace")
        except Exception:
            return ""
    return ""


def _build_entries_from_rows(
    fp: str,
    rows: list[tuple[int, bool, str]],
    ctx_lines: int,
) -> list[tuple[int, int, str, int]]:
    if not rows:
        return []
    if ctx_lines == 0:
        entries: list[tuple[int, int, str, int]] = []
        for ln, is_hit, lt in rows:
            if not is_hit:
                continue
            if len(lt) > 240:
                lt = lt[:240] + " ..."
            entries.append((ln, ln, f"{fp}:{ln}: {lt}", 1))
        return entries

    # Deduplicate by line number (preferring is_hit=True if somehow duplicated) and sort
    by_ln: dict[int, tuple[bool, str]] = {}
    for ln, is_hit, lt in rows:
        prev = by_ln.get(ln)
        if prev is None or (is_hit and not prev[0]):
            by_ln[ln] = (is_hit, lt)
    ordered = sorted(by_ln.items())

    windows: list[list[tuple[int, bool, str]]] = []
    for ln, (is_hit, lt) in ordered:
        if windows and ln <= windows[-1][-1][0] + 1:
            windows[-1].append((ln, is_hit, lt))
        else:
            windows.append([(ln, is_hit, lt)])

    entries = []
    for wi, win in enumerate(windows):
        w_lines: list[str] = ["--"] if wi > 0 else []
        w_hits = 0
        for ln, is_hit, lt in win:
            if is_hit:
                w_hits += 1
            sep = ":" if is_hit else "-"
            if len(lt) > 240:
                lt = lt[:240] + " ..."
            w_lines.append(f"{fp}{sep}{ln}{sep} {lt}")
        entries.append((win[0][0], win[-1][0], "\n".join(w_lines), max(1, w_hits)))
    return entries


def _run_rg_single_query(
    rg_bin: str,
    q_str: str,
    rg_targets: list[str],
    is_regex: bool,
    case_sensitive: bool,
    output_mode: str,
    ctx_lines: int,
    include_globs: list[str],
    extra_excl: set[str],
    per_file_store_cap: int,
    deadline: float,
) -> dict:
    rem = deadline - time.perf_counter()
    if rem <= 0.05:
        return {"records": [], "files_searched": 0, "timed_out": True, "fallback": False}

    cmd = [
        rg_bin,
        "--no-config",
        "--hidden",
        "--max-filesize",
        "2M",
        "--color=never",
    ]
    if not is_regex:
        cmd.append("--fixed-strings")
    cmd.append("--case-sensitive" if case_sensitive else "--ignore-case")

    glob_flag = "--iglob" if os.name == "nt" else "--glob"
    for g in include_globs:
        clean_g = g.replace("\\", "/").strip()
        if clean_g.startswith("./"):
            clean_g = clean_g[2:]
        if clean_g:
            cmd.extend([glob_flag, clean_g])
    for d in sorted(DEFAULT_SKIP_DIRS | extra_excl):
        if d:
            cmd.extend([glob_flag, f"!**/{d}/**"])

    if output_mode == "count":
        cmd.extend(["--count", "--with-filename", "--no-heading", "--stats", "-e", q_str, "--", *rg_targets])
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=_WIN_NO_WINDOW,
            )
        except OSError:
            return {"records": [], "files_searched": 0, "timed_out": False, "fallback": True}

        try:
            raw_out, raw_err = proc.communicate(timeout=max(0.2, rem))
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.communicate(timeout=1.5)
            except Exception:
                pass
            return {"records": [], "files_searched": 0, "timed_out": True, "fallback": False}

        out_text = raw_out.decode("utf-8", errors="replace")
        err_text = raw_err.decode("utf-8", errors="replace")
        records: list[dict] = []
        files_searched = 0
        in_stats = False
        for line in out_text.splitlines():
            if not line.strip():
                in_stats = True
                continue
            if in_stats:
                ms = _RG_COUNT_STATS_SEARCHES_RE.match(line)
                if ms:
                    files_searched = int(ms.group(1))
                continue
            if ":" in line:
                fp_raw, cnt_raw = line.rsplit(":", 1)
                try:
                    cnt = int(cnt_raw.strip())
                except ValueError:
                    continue
                fp = os.path.normpath(fp_raw)
                if os.path.splitext(fp.lower())[1] in BINARY_EXTENSIONS:
                    continue
                records.append({"fp": fp, "total_count": cnt, "last_hit_ln": 0, "entries": []})

        if proc.returncode == 2 and not records and ("regex parse error" in err_text.lower() or "pcre2" in err_text.lower()):
            return {"records": [], "files_searched": 0, "timed_out": False, "fallback": True}
        records.sort(key=lambda r: r["fp"].lower())
        return {
            "records": records,
            "files_searched": max(files_searched, len(records)),
            "timed_out": False,
            "fallback": False,
        }

    # output_mode in ("matches", "files_only") -> stream rg --json
    cmd.append("--json")
    if output_mode == "files_only":
        cmd.extend(["--max-count", "1"])
    elif ctx_lines > 0:
        cmd.extend(["-C", str(ctx_lines)])
    cmd.extend(["-e", q_str, "--", *rg_targets])

    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=_WIN_NO_WINDOW,
        )
    except OSError:
        return {"records": [], "files_searched": 0, "timed_out": False, "fallback": True}

    stderr_chunks: list[bytes] = []

    def _drain_stderr() -> None:
        if proc.stderr is None:
            return
        total_err = 0
        try:
            while True:
                chunk = proc.stderr.read(4096)
                if not chunk:
                    break
                if total_err < 16_384:
                    stderr_chunks.append(chunk)
                    total_err += len(chunk)
        except Exception:
            pass

    err_thread = threading.Thread(target=_drain_stderr, daemon=True)
    err_thread.start()

    killed_by_timeout = [False]

    def _kill_proc() -> None:
        killed_by_timeout[0] = True
        try:
            proc.kill()
        except OSError:
            pass

    timer = threading.Timer(max(0.2, rem), _kill_proc)
    timer.daemon = True
    timer.start()

    records: list[dict] = []
    files_searched = 0
    cur_fp = ""
    cur_rows: list[tuple[int, bool, str]] = []
    cur_match_cnt = 0
    cur_kept_hits = 0
    cur_last_hit_ln = 0
    cur_last_kept_hit_ln = 0
    events_seen = 0
    bytes_read = 0
    truncated_stream = False

    def _flush_cur(end_matched_lines: int = 0) -> None:
        nonlocal cur_fp, cur_rows, cur_match_cnt, cur_kept_hits, cur_last_hit_ln, cur_last_kept_hit_ln
        total_cnt = max(cur_match_cnt, end_matched_lines)
        if cur_fp and total_cnt > 0 and os.path.splitext(cur_fp.lower())[1] not in BINARY_EXTENSIONS:
            if output_mode == "files_only":
                entries: list[tuple[int, int, str, int]] = []
            else:
                entries = _build_entries_from_rows(cur_fp, cur_rows, ctx_lines)
            if output_mode == "files_only" or entries:
                records.append({
                    "fp": cur_fp,
                    "total_count": total_cnt,
                    "last_hit_ln": cur_last_hit_ln,
                    "entries": entries,
                })
        cur_fp = ""
        cur_rows = []
        cur_match_cnt = 0
        cur_kept_hits = 0
        cur_last_hit_ln = 0
        cur_last_kept_hit_ln = 0

    try:
        assert proc.stdout is not None
        while True:
            raw_line = proc.stdout.readline()
            if not raw_line:
                break
            bytes_read += len(raw_line)
            events_seen += 1
            if events_seen > MAX_RG_JSON_EVENTS or bytes_read > MAX_RG_STDOUT_BYTES:
                truncated_stream = True
                try:
                    proc.kill()
                except OSError:
                    pass
                break
            try:
                ev = json.loads(raw_line.decode("utf-8", errors="replace"))
            except Exception:
                continue
            if not isinstance(ev, dict):
                continue
            ev_type = ev.get("type")
            data = ev.get("data")
            if not isinstance(data, dict):
                continue
            if ev_type == "begin":
                _flush_cur()
                raw_fp = _rg_decode_field(data.get("path") or {})
                cur_fp = os.path.normpath(raw_fp) if raw_fp else ""
            elif ev_type == "match":
                if not cur_fp:
                    raw_fp = _rg_decode_field(data.get("path") or {})
                    cur_fp = os.path.normpath(raw_fp) if raw_fp else ""
                ln = int(data.get("line_number") or 0)
                cur_match_cnt += 1
                if ln > cur_last_hit_ln:
                    cur_last_hit_ln = ln
                if output_mode == "matches" and cur_kept_hits < per_file_store_cap:
                    lt = _rg_decode_field(data.get("lines") or {}).rstrip("\r\n")
                    cur_kept_hits += 1
                    cur_last_kept_hit_ln = ln
                    cur_rows.append((ln, True, lt))
            elif ev_type == "context":
                if output_mode == "matches":
                    ln = int(data.get("line_number") or 0)
                    if cur_kept_hits < per_file_store_cap or (cur_last_kept_hit_ln > 0 and ln <= cur_last_kept_hit_ln + ctx_lines):
                        lt = _rg_decode_field(data.get("lines") or {}).rstrip("\r\n")
                        cur_rows.append((ln, False, lt))
            elif ev_type == "end":
                st = data.get("stats") if isinstance(data.get("stats"), dict) else {}
                _flush_cur(int(st.get("matched_lines") or 0))
            elif ev_type == "summary":
                st = data.get("stats") if isinstance(data.get("stats"), dict) else {}
                files_searched = int(st.get("searches") or 0)
        _flush_cur()
    finally:
        timer.cancel()
        try:
            proc.wait(timeout=2.0)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=1.0)
            except Exception:
                pass
        err_thread.join(timeout=1.0)

    err_text = b"".join(stderr_chunks).decode("utf-8", errors="replace")
    if (
        proc.returncode == 2
        and not records
        and not killed_by_timeout[0]
        and not truncated_stream
        and ("regex parse error" in err_text.lower() or "pcre2" in err_text.lower())
    ):
        return {"records": [], "files_searched": 0, "timed_out": False, "fallback": True}

    records.sort(key=lambda r: r["fp"].lower())
    return {
        "records": records,
        "files_searched": max(files_searched, len(records)),
        "timed_out": killed_by_timeout[0],
        "fallback": False,
    }


def _collect_search_files(
    targets: list[str],
    include_globs: list[str],
    extra_exclude_dirs: set[str],
    max_files: int = 4000,
) -> tuple[list[str], list[str], dict]:
    files: list[str] = []
    errors: list[str] = []
    seen: set[str] = set()
    skipped_large = 0
    hit_max_files = False

    def _matches_include(fp: str, scan_root: str) -> bool:
        if not include_globs:
            return True
        name = os.path.basename(fp)
        fp_s = fp.replace("\\", "/")
        try:
            rel_s = os.path.relpath(fp, scan_root).replace("\\", "/") if scan_root else name
        except ValueError:
            rel_s = name
        return any(_match_glob_pattern(rel_s, name, fp_s, g) for g in include_globs)

    def _add(fp: str, scan_root: str) -> bool:
        key = fp.lower() if os.name == "nt" else fp
        if key in seen:
            return False
        name = os.path.basename(fp)
        if os.path.splitext(name.lower())[1] in BINARY_EXTENSIONS:
            return False
        if not _matches_include(fp, scan_root):
            return False
        seen.add(key)
        files.append(fp)
        return True

    for raw_t in targets:
        ok, norm, err = check_safe_local_path(raw_t, allow_directory=True)
        if not ok:
            errors.append(f"{raw_t}: {err}")
            continue
        if not os.path.exists(norm):
            errors.append(f"{norm}: 路径不存在")
            continue
        if os.path.isfile(norm):
            try:
                sz = os.path.getsize(norm)
            except OSError:
                sz = 0
            if sz > MAX_GREP_FILE_SIZE:
                skipped_large += 1
            elif sz > 0:
                _add(norm, os.path.dirname(norm))
            continue
        if not os.path.isdir(norm):
            continue

        root_ok, root_err = _check_safe_scan_root(norm)
        if not root_ok:
            errors.append(root_err)
            continue

        gi = _GitIgnoreMatcher(norm)
        stack = [norm]
        while stack:
            if len(files) >= max_files:
                hit_max_files = True
                break
            cur_dir = stack.pop()
            gi.ensure_dir_loaded(cur_dir)
            try:
                with os.scandir(cur_dir) as it:
                    subdirs: list[str] = []
                    for entry in it:
                        try:
                            if entry.is_symlink():
                                continue
                            ename = entry.name
                            if entry.is_dir(follow_symlinks=False):
                                if ename.lower() not in extra_exclude_dirs and not gi.is_ignored(entry.path, ename, True):
                                    subdirs.append(entry.path)
                            elif entry.is_file(follow_symlinks=False):
                                if not gi.is_ignored(entry.path, ename, False):
                                    if not _matches_include(entry.path, norm):
                                        continue
                                    st = entry.stat(follow_symlinks=False)
                                    if st.st_size > MAX_GREP_FILE_SIZE:
                                        skipped_large += 1
                                    elif st.st_size > 0:
                                        if len(files) >= max_files:
                                            hit_max_files = True
                                            break
                                        _add(entry.path, norm)
                        except OSError:
                            continue
                    if hit_max_files:
                        break
                    subdirs.sort(reverse=True)
                    stack.extend(subdirs)
            except OSError:
                continue
    return files, errors, {"skipped_large": skipped_large, "hit_max_files": hit_max_files, "max_files": max_files}


def _extract_grep_queries(args: dict) -> tuple[list[str], int]:
    raw_list: list[str] = []
    seen: set[str] = set()

    def _push(val) -> None:
        if isinstance(val, str) and val:
            if val not in seen:
                seen.add(val)
                raw_list.append(val)
        elif isinstance(val, dict):
            p = val.get("pattern") or val.get("query")
            if isinstance(p, str) and p and p not in seen:
                seen.add(p)
                raw_list.append(p)

    raw_queries = args.get("queries")
    if isinstance(raw_queries, list):
        for item in raw_queries:
            _push(item)
    elif isinstance(raw_queries, str) and raw_queries:
        _push(raw_queries)

    pat = args.get("pattern")
    if isinstance(pat, str) and pat:
        _push(pat)

    dropped = max(0, len(raw_list) - MAX_GREP_QUERIES)
    return raw_list[:MAX_GREP_QUERIES], dropped


def _compile_python_queries(
    query_list: list[str],
    is_regex: bool,
    case_sensitive: bool,
) -> tuple[list[tuple[str, re.Pattern, re.Pattern, str, bool, bool, bool]], str]:
    compiled: list[tuple[str, re.Pattern, re.Pattern, str, bool, bool, bool]] = []
    flags = 0 if case_sensitive else re.IGNORECASE
    for q_str in query_list:
        if len(q_str) > MAX_REGEX_PATTERN_LEN:
            return [], f"检索表达式过长 ({len(q_str)} > {MAX_REGEX_PATTERN_LEN} 字符)，请精简或设 is_regex=false"
        raw_pat = q_str if is_regex else re.escape(q_str)
        try:
            rx = re.compile(raw_pat, flags)
        except re.error as exc:
            return [], f"正则表达式语法错误 ({q_str!r}): {exc}（若需纯字面量搜索请设 is_regex=false）"
        is_pure_lit = (not is_regex) or (not _REGEX_META_CHARS.intersection(q_str))
        lit_needle = q_str if (is_pure_lit and case_sensitive and "\n" not in q_str and "\r" not in q_str) else ""
        if lit_needle or is_pure_lit:
            pre_rx = rx
            can_prefilter = True
            needs_lf = False
            has_lookaround = False
        else:
            unsafe_pre = (
                "\\A" in q_str
                or "\\Z" in q_str
                or "(?!" in q_str
                or "(?<!" in q_str
                or bool(_INLINE_NO_M_RE.search(q_str))
            )
            if unsafe_pre:
                pre_rx = rx
                can_prefilter = False
                needs_lf = False
                has_lookaround = False
            else:
                pre_rx = re.compile(raw_pat, flags | re.MULTILINE)
                can_prefilter = True
                needs_lf = ("$" in q_str) or ("^" in q_str)
                has_lookaround = ("(?=" in q_str) or ("(?<=" in q_str)
        compiled.append((q_str, rx, pre_rx, lit_needle, can_prefilter, needs_lf, has_lookaround))
    return compiled, ""


def _run_python_grep_core(
    files: list[str],
    compiled: list[tuple[str, re.Pattern, re.Pattern, str, bool, bool, bool]],
    output_mode: str,
    ctx_lines: int,
    max_matches: int,
    deadline: float,
    use_pool: bool = True,
) -> tuple[list[list[dict]], int, bool]:
    per_file_store_cap = min(max_matches, 60)
    is_files_only = output_mode == "files_only"
    timed_out_flag = [False]
    scanned_count = [0]

    def _scan_file(fp: str) -> list[tuple[int, dict]]:
        if time.perf_counter() > deadline:
            timed_out_flag[0] = True
            return []
        try:
            with open(fp, "rb") as fh:
                raw = fh.read(MAX_GREP_FILE_SIZE)
            text = decode_text_bytes(raw, truncated=(len(raw) == MAX_GREP_FILE_SIZE))
            del raw
            scanned_count[0] += 1
            if not text:
                return []

            out_hits: list[tuple[int, dict]] = []
            candidate_qs: list[int] = []
            lf_text: str | None = None
            has_cr = "\r" in text
            has_exotic_nl = ("\x0c" in text) or ("\x0b" in text) or ("\u2028" in text) or ("\u2029" in text)
            is_minified = len(text) > 16_384 and (text.count("\n") * 4096 < len(text))

            for qi, (_, _rx, pre_rx, lit_needle, can_prefilter, needs_lf, has_lookaround) in enumerate(compiled):
                if time.perf_counter() > deadline:
                    timed_out_flag[0] = True
                    break
                if lit_needle:
                    pos = text.find(lit_needle)
                    if pos < 0:
                        continue
                    if is_files_only and not has_exotic_nl and not has_cr:
                        first_ln = text.count("\n", 0, pos) + 1
                        out_hits.append((qi, {"fp": fp, "total_count": 1, "last_hit_ln": first_ln, "entries": []}))
                    else:
                        candidate_qs.append(qi)
                    continue

                if not can_prefilter or is_minified:
                    candidate_qs.append(qi)
                    continue

                if has_cr and (needs_lf or is_files_only or "\r\n" not in text or "\r" in text.replace("\r\n", "")):
                    if lf_text is None:
                        lf_text = text.replace("\r\n", "\n")
                        if "\r" in lf_text:
                            lf_text = lf_text.replace("\r", "\n")
                    scan_text = lf_text
                else:
                    scan_text = text

                m = pre_rx.search(scan_text)
                if m is None:
                    continue

                if is_files_only and not has_exotic_nl:
                    ms = m.group(0)
                    if (
                        "\n" not in ms
                        and "\r" not in ms
                        and not has_lookaround
                        and not (m.start() == len(scan_text) and scan_text.endswith(("\n", "\r")))
                    ):
                        first_ln = scan_text.count("\n", 0, m.start()) + 1
                        out_hits.append((qi, {"fp": fp, "total_count": 1, "last_hit_ln": first_ln, "entries": []}))
                    else:
                        candidate_qs.append(qi)
                else:
                    candidate_qs.append(qi)

            if not candidate_qs:
                return out_hits

            lines = text.splitlines()
            del text, lf_text

            for qi in candidate_qs:
                if time.perf_counter() > deadline:
                    timed_out_flag[0] = True
                    break
                _, rx, _, lit_needle, _, _, _ = compiled[qi]
                if is_files_only:
                    first_ln = 0
                    for idx, line in enumerate(lines):
                        if (idx & 127) == 0 and time.perf_counter() > deadline:
                            timed_out_flag[0] = True
                            break
                        if (lit_needle in line) if lit_needle else bool(rx.search(line)):
                            first_ln = idx + 1
                            break
                    if first_ln:
                        out_hits.append((qi, {"fp": fp, "total_count": 1, "last_hit_ln": first_ln, "entries": []}))
                    continue

                if output_mode == "count":
                    cnt = 0
                    last_ln = 0
                    for idx, line in enumerate(lines):
                        if (idx & 127) == 0 and time.perf_counter() > deadline:
                            timed_out_flag[0] = True
                            break
                        if (lit_needle in line) if lit_needle else bool(rx.search(line)):
                            cnt += 1
                            last_ln = idx + 1
                    if cnt:
                        out_hits.append((qi, {"fp": fp, "total_count": cnt, "last_hit_ln": last_ln, "entries": []}))
                    continue

                kept_hits: list[int] = []
                total_in_file = 0
                last_hit_ln = 0
                for idx, line in enumerate(lines):
                    if (idx & 127) == 0 and time.perf_counter() > deadline:
                        timed_out_flag[0] = True
                        break
                    if (lit_needle in line) if lit_needle else bool(rx.search(line)):
                        total_in_file += 1
                        last_hit_ln = idx + 1
                        if len(kept_hits) < per_file_store_cap:
                            kept_hits.append(idx)
                if not kept_hits:
                    continue

                entries: list[tuple[int, int, str, int]] = []
                if ctx_lines == 0:
                    for h in kept_hits:
                        lt = lines[h]
                        if len(lt) > 240:
                            lt = lt[:240] + " ..."
                        entries.append((h + 1, h + 1, f"{fp}:{h + 1}: {lt}", 1))
                else:
                    windows: list[tuple[int, int]] = []
                    hit_set = set(kept_hits)
                    for h in kept_hits:
                        ws, we = max(0, h - ctx_lines), min(len(lines) - 1, h + ctx_lines)
                        if windows and ws <= windows[-1][1] + 1:
                            windows[-1] = (windows[-1][0], max(windows[-1][1], we))
                        else:
                            windows.append((ws, we))
                    for wi, (ws, we) in enumerate(windows):
                        w_lines: list[str] = ["--"] if wi > 0 else []
                        w_hits = 0
                        for li in range(ws, we + 1):
                            is_h = li in hit_set
                            if is_h:
                                w_hits += 1
                            sep = ":" if is_h else "-"
                            lt = lines[li]
                            if len(lt) > 240:
                                lt = lt[:240] + " ..."
                            w_lines.append(f"{fp}{sep}{li + 1}{sep} {lt}")
                        entries.append((ws + 1, we + 1, "\n".join(w_lines), max(1, w_hits)))

                out_hits.append((qi, {"fp": fp, "total_count": total_in_file, "last_hit_ln": last_hit_ln, "entries": entries}))
            return out_hits
        except Exception:
            return []

    if not use_pool or len(files) <= 24:
        scanned = []
        for fp in files:
            if time.perf_counter() > deadline:
                timed_out_flag[0] = True
                break
            scanned.append(_scan_file(fp))
    else:
        pool = _get_io_pool()
        scanned = []
        for i in range(0, len(files), 64):
            if time.perf_counter() > deadline:
                timed_out_flag[0] = True
                break
            scanned.extend(pool.map(_scan_file, files[i : i + 64]))

    per_query_records: list[list[dict]] = [[] for _ in compiled]
    for file_hit_list in scanned:
        for qi, rec in file_hit_list:
            per_query_records[qi].append(rec)
    for recs in per_query_records:
        recs.sort(key=lambda r: r["fp"].lower())
    return per_query_records, scanned_count[0], timed_out_flag[0]


def _run_python_grep_isolated(
    files: list[str],
    query_list: list[str],
    is_regex: bool,
    case_sensitive: bool,
    output_mode: str,
    ctx_lines: int,
    max_matches: int,
    budget_sec: float,
) -> tuple[list[list[dict]], int, bool, bool, str]:
    """Run Python regex grep inside an isolated hard-timeout subprocess so catastrophic backtracking can be killed."""
    payload = json.dumps(
        {
            "files": files,
            "queries": query_list,
            "is_regex": is_regex,
            "case_sensitive": case_sensitive,
            "output_mode": output_mode,
            "context_lines": ctx_lines,
            "max_matches": max_matches,
            "budget_sec": max(0.2, budget_sec),
        },
        ensure_ascii=False,
    ).encode("utf-8")

    cmd = [sys.executable, "-S", "-B", os.path.abspath(__file__), "--_worker-grep"]
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=_WIN_NO_WINDOW,
        )
    except OSError as exc:
        return [[] for _ in query_list], 0, False, False, f"无法启动隔离正则工作进程: {exc}"

    try:
        raw_out, raw_err = proc.communicate(input=payload, timeout=max(0.25, budget_sec))
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.communicate(timeout=1.5)
        except Exception:
            pass
        return [[] for _ in query_list], 0, True, True, ""

    if proc.returncode != 0:
        err_txt = raw_err.decode("utf-8", errors="replace").strip()
        return [[] for _ in query_list], 0, False, False, err_txt or f"隔离正则工作进程异常退出 (code={proc.returncode})"

    try:
        res = json.loads(raw_out.decode("utf-8", errors="replace"))
        if not isinstance(res, dict) or not res.get("ok"):
            return [[] for _ in query_list], 0, False, False, str(res.get("error") or "隔离正则工作进程返回格式错误")
        return (
            res.get("per_query_records") or [[] for _ in query_list],
            int(res.get("scanned_count") or 0),
            bool(res.get("timed_out")),
            False,
            "",
        )
    except Exception as exc:
        return [[] for _ in query_list], 0, False, False, f"隔离正则工作进程输出解析失败: {exc}"


def _run_worker_grep_main() -> int:
    try:
        raw = sys.stdin.buffer.read()
        req = json.loads(raw.decode("utf-8", errors="replace"))
        files = req.get("files") or []
        query_list = req.get("queries") or []
        is_regex = bool(req.get("is_regex", True))
        case_sensitive = bool(req.get("case_sensitive", True))
        output_mode = str(req.get("output_mode") or "matches")
        ctx_lines = int(req.get("context_lines") or 0)
        max_matches = int(req.get("max_matches") or 120)
        budget_sec = float(req.get("budget_sec") or GREP_WALL_CLOCK_BUDGET_SEC)

        compiled, err = _compile_python_queries(query_list, is_regex, case_sensitive)
        if err:
            out = {"ok": False, "error": err}
        else:
            deadline = time.perf_counter() + max(0.2, budget_sec)
            per_q, scanned, timed_out = _run_python_grep_core(
                files, compiled, output_mode, ctx_lines, max_matches, deadline, use_pool=False
            )
            out = {
                "ok": True,
                "per_query_records": per_q,
                "scanned_count": scanned,
                "timed_out": timed_out,
            }
        sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        sys.stdout.buffer.flush()
        return 0
    except Exception as exc:
        err_obj = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        try:
            sys.stdout.buffer.write(json.dumps(err_obj, ensure_ascii=False).encode("utf-8"))
            sys.stdout.buffer.flush()
        except Exception:
            pass
        return 1


def _render_grep_single_query(
    file_records: list[dict],
    output_mode: str,
    max_matches: int,
    budget: int,
    section_header: str,
) -> str:
    hdr_bytes = _utf8_len(section_header) + 1 if section_header else 0
    if not file_records:
        return section_header

    body_budget = max(0, budget - hdr_bytes)

    if output_mode == "files_only":
        lines_out: list[str] = []
        used = 0
        foot_reserve = 78
        omitted = 0
        for idx, rec in enumerate(file_records):
            line = rec["fp"]
            b = _utf8_len(line) + 1
            rem_after = len(file_records) - idx - 1
            limit = body_budget - (foot_reserve if rem_after > 0 else 0)
            if used + b > limit and lines_out:
                omitted = len(file_records) - idx
                break
            if used + b > body_budget:
                omitted = len(file_records) - idx
                break
            lines_out.append(line)
            used += b
        if omitted > 0:
            lines_out.append(f"... [+{omitted} more matched files omitted (8.8KB cap); narrow paths/include_glob]")
        body = "\n".join(lines_out)
        return f"{section_header}\n{body}" if section_header else body

    if output_mode == "count":
        ordered = sorted(file_records, key=lambda r: (-r["total_count"], r["fp"].lower()))
        lines_out = []
        used = 0
        foot_reserve = 78
        omitted = 0
        for idx, rec in enumerate(ordered):
            line = f"{rec['fp']}: {rec['total_count']}"
            b = _utf8_len(line) + 1
            rem_after = len(ordered) - idx - 1
            limit = body_budget - (foot_reserve if rem_after > 0 else 0)
            if used + b > limit and lines_out:
                omitted = len(ordered) - idx
                break
            if used + b > body_budget:
                omitted = len(ordered) - idx
                break
            lines_out.append(line)
            used += b
        if omitted > 0:
            lines_out.append(f"... [+{omitted} more matched files omitted (8.8KB cap)]")
        body = "\n".join(lines_out)
        return f"{section_header}\n{body}" if section_header else body

    # output_mode == "matches": two-phase fair per-file budgeting
    foot_reserve = 105
    p1_chunks: list[tuple[int, str, int]] = []
    p1_used = 0
    omitted_files: list[dict] = []

    for idx, rec in enumerate(file_records):
        first_txt = rec["entries"][0][2]
        b = _utf8_len(first_txt) + 1
        rem_files = len(file_records) - idx - 1
        limit = body_budget - (foot_reserve if rem_files > 0 else 0)
        if p1_used + b > limit and p1_chunks:
            omitted_files = file_records[idx:]
            break
        if p1_used + b > body_budget:
            if not p1_chunks and body_budget > 48:
                clipped = _clip_utf8_bytes(first_txt, body_budget - 4) + " ..."
                p1_chunks.append((idx, clipped, _utf8_len(clipped) + 1))
                p1_used += p1_chunks[-1][2]
                omitted_files = file_records[idx + 1 :]
            else:
                omitted_files = file_records[idx:]
            break
        p1_chunks.append((idx, first_txt, b))
        p1_used += b

    if omitted_files:
        out_parts = [txt for _, txt, _ in p1_chunks]
        rem_hits = sum(r["total_count"] for r in omitted_files)
        out_parts.append(
            f"... [+{len(omitted_files)} more matched files ({rem_hits} hits) omitted (8.8KB cap); use output_mode=\"files_only\" or narrow paths]"
        )
        body = "\n".join(out_parts)
        return f"{section_header}\n{body}" if section_header else body

    per_file_shown: list[list[str]] = [[txt] for _, txt, _ in p1_chunks]
    per_file_shown_hits: list[int] = [file_records[i]["entries"][0][3] for i in range(len(file_records))]
    total_shown_hits = sum(per_file_shown_hits)

    extra_indices: list[int] = []
    extra_needs: list[int] = []
    note_reserve_total = 0
    for idx, rec in enumerate(file_records):
        if rec["total_count"] > per_file_shown_hits[idx]:
            note_reserve_total += 74
        if len(rec["entries"]) > 1:
            extra_indices.append(idx)
            extra_needs.append(sum(_utf8_len(e[2]) + 1 for e in rec["entries"][1:]))

    rem_for_extra = max(0, body_budget - p1_used - min(note_reserve_total, max(0, body_budget - p1_used) // 2))
    if extra_indices and rem_for_extra > 0 and total_shown_hits < max_matches:
        extra_budgets = _compute_water_fill_budgets(extra_needs, rem_for_extra)
        for pos, f_idx in enumerate(extra_indices):
            fb = extra_budgets[pos]
            used_f = 0
            rec = file_records[f_idx]
            for _e_start, _e_end, e_txt, e_cnt in rec["entries"][1:]:
                if total_shown_hits >= max_matches:
                    break
                b = _utf8_len(e_txt) + 1
                if used_f + b > fb:
                    break
                per_file_shown[f_idx].append(e_txt)
                per_file_shown_hits[f_idx] += e_cnt
                total_shown_hits += e_cnt
                used_f += b

    out_parts: list[str] = []
    used_final = 0
    omitted_summary_files = 0
    omitted_summary_hits = 0
    for idx, rec in enumerate(file_records):
        chunk = "\n".join(per_file_shown[idx])
        out_parts.append(chunk)
        used_final += _utf8_len(chunk) + 1
        rem_in_file = rec["total_count"] - per_file_shown_hits[idx]
        if rem_in_file > 0:
            shown_e_cnt = len(per_file_shown[idx])
            if shown_e_cnt < len(rec["entries"]):
                next_ln = rec["entries"][shown_e_cnt][0]
            else:
                next_ln = rec["entries"][-1][1] + 1
            last_ln = max(next_ln, rec["last_hit_ln"])
            hint = f"  ... [+{rem_in_file} more in {os.path.basename(rec['fp'])}; read_file L{next_ln}-L{min(last_ln, next_ln + 799)}]"
            hb = _utf8_len(hint) + 1
            if used_final + hb <= body_budget - 60:
                out_parts.append(hint)
                used_final += hb
            else:
                omitted_summary_files += 1
                omitted_summary_hits += rem_in_file

    if omitted_summary_files > 0:
        out_parts.append(
            f"... [+{omitted_summary_hits} additional hits across {omitted_summary_files} files omitted (8.8KB cap); use read_file or narrow pattern]"
        )

    body = "\n".join(out_parts)
    return f"{section_header}\n{body}" if section_header else body


def handle_grep(args: dict, plugin_data: str | None = None) -> tuple[str, bool]:
    t0 = time.perf_counter()
    query_list, dropped_queries = _extract_grep_queries(args)
    if not query_list:
        return "参数错误：请提供非空的 pattern 字符串或 queries 字符串数组（最多 15 条）", True

    targets = _extract_path_list(args)
    if not targets:
        return "参数错误：请提供 paths 搜索目录或文件列表", True

    raw_mode = str(args.get("output_mode") or "matches").strip().lower()
    mode_map = {
        "matches": "matches",
        "content": "matches",
        "files_only": "files_only",
        "files_with_matches": "files_only",
        "count": "count",
    }
    output_mode = mode_map.get(raw_mode)
    if output_mode is None:
        return f'参数错误：无效的 output_mode="{raw_mode}"，仅支持 "matches"、"files_only"、"count"', True

    is_regex = _parse_bool(args.get("is_regex"), True)
    case_sensitive = _parse_bool(args.get("case_sensitive"), True)
    ctx_lines = _safe_int(args.get("context_lines"), 0, 0, 5)
    max_matches = _safe_int(args.get("max_matches"), 120, 1, 400)
    include_globs = _expand_glob_patterns(str(args.get("include_glob") or ""))
    raw_excl = args.get("exclude_dirs")
    extra_excl = {str(d).strip().lower() for d in raw_excl if isinstance(d, str)} if isinstance(raw_excl, list) else set()

    compiled, comp_err = _compile_python_queries(query_list, is_regex, case_sensitive)
    if comp_err:
        return comp_err, True

    budget_sec = _get_grep_budget_sec()
    deadline = t0 + budget_sec
    per_file_store_cap = min(max_matches, 60)

    # Validate targets once up front (blocks C:\ and user home dir for both rg and Python paths)
    valid_targets: list[str] = []
    path_errors: list[str] = []
    skipped_explicit_large = 0
    for raw_t in targets:
        ok, norm, err = check_safe_local_path(raw_t, allow_directory=True)
        if not ok:
            path_errors.append(f"{raw_t}: {err}")
            continue
        if not os.path.exists(norm):
            path_errors.append(f"{norm}: 路径不存在")
            continue
        if os.path.isdir(norm):
            root_ok, root_err = _check_safe_scan_root(norm)
            if not root_ok:
                path_errors.append(root_err)
                continue
            valid_targets.append(norm)
        elif os.path.isfile(norm):
            name = os.path.basename(norm)
            if os.path.splitext(name.lower())[1] in BINARY_EXTENSIONS:
                continue
            try:
                sz = os.path.getsize(norm)
            except OSError:
                sz = 0
            if sz > MAX_GREP_FILE_SIZE:
                skipped_explicit_large += 1
                continue
            if sz <= 0:
                continue
            if include_globs:
                norm_p = norm.replace("\\", "/")
                if not any(_match_glob_pattern(name, name, norm_p, g) for g in include_globs):
                    continue
            valid_targets.append(norm)

    if not valid_targets and path_errors:
        return _enforce_hard_cap("搜索路径校验未通过:\n" + "\n".join(f"- {e}" for e in path_errors), MAX_OUTPUT_BYTES), True

    per_query_records: list[list[dict]] = [[] for _ in query_list]
    total_files_scanned = 0
    total_candidate_files = 0
    timed_out = False
    killed_by_worker_timeout = False
    used_rg = False
    collect_meta = {"skipped_large": skipped_explicit_large, "hit_max_files": False, "max_files": 4000}

    rg_bin = _find_rg_executable()
    rg_indices: list[int] = []
    py_indices: list[int] = []
    if rg_bin and valid_targets:
        for qi, q_str in enumerate(query_list):
            if _rg_supports_query(q_str, is_regex):
                rg_indices.append(qi)
            else:
                py_indices.append(qi)
    else:
        py_indices = list(range(len(query_list)))

    if rg_indices and valid_targets:
        def _run_one_rg(qi: int) -> tuple[int, dict]:
            res = _run_rg_single_query(
                rg_bin,
                query_list[qi],
                valid_targets,
                is_regex,
                case_sensitive,
                output_mode,
                ctx_lines,
                include_globs,
                extra_excl,
                per_file_store_cap,
                deadline,
            )
            return qi, res

        if len(rg_indices) == 1:
            rg_results = [_run_one_rg(rg_indices[0])]
        else:
            pool = _get_io_pool()
            rg_results = list(pool.map(_run_one_rg, rg_indices))

        for qi, res in rg_results:
            if res.get("fallback"):
                py_indices.append(qi)
                continue
            used_rg = True
            per_query_records[qi] = res.get("records") or []
            fs = int(res.get("files_searched") or 0)
            if fs > total_files_scanned:
                total_files_scanned = fs
            if res.get("timed_out"):
                timed_out = True
        total_candidate_files = total_files_scanned

    if py_indices and valid_targets:
        py_indices.sort()
        files, py_path_errors, py_meta = _collect_search_files(valid_targets, include_globs, extra_excl)
        for pe in py_path_errors:
            if pe not in path_errors:
                path_errors.append(pe)
        collect_meta["skipped_large"] = max(collect_meta["skipped_large"], py_meta["skipped_large"])
        collect_meta["hit_max_files"] = py_meta["hit_max_files"]
        collect_meta["max_files"] = py_meta["max_files"]
        total_candidate_files = max(total_candidate_files, len(files))

        if files:
            sub_queries = [query_list[qi] for qi in py_indices]
            sub_compiled = [compiled[qi] for qi in py_indices]
            needs_isolated_regex = is_regex and any(bool(_REGEX_META_CHARS.intersection(q)) for q in sub_queries)
            if needs_isolated_regex:
                rem_budget = max(0.25, deadline - time.perf_counter())
                sub_recs, py_scanned, py_to, worker_killed, worker_err = _run_python_grep_isolated(
                    files,
                    sub_queries,
                    is_regex,
                    case_sensitive,
                    output_mode,
                    ctx_lines,
                    max_matches,
                    rem_budget,
                )
                if worker_err:
                    return f"正则检索失败: {worker_err}", True
                if py_to:
                    timed_out = True
                if worker_killed:
                    killed_by_worker_timeout = True
                total_files_scanned = max(total_files_scanned, py_scanned)
                for pos, qi in enumerate(py_indices):
                    per_query_records[qi] = sub_recs[pos]
            else:
                sub_recs, py_scanned, py_to = _run_python_grep_core(
                    files,
                    sub_compiled,
                    output_mode,
                    ctx_lines,
                    max_matches,
                    deadline,
                    use_pool=True,
                )
                if py_to:
                    timed_out = True
                total_files_scanned = max(total_files_scanned, py_scanned)
                for pos, qi in enumerate(py_indices):
                    per_query_records[qi] = sub_recs[pos]

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    update_fast_io_stats(
        plugin_data,
        grepCalls=1,
        totalCalls=1,
        filesScanned=total_files_scanned,
        rgCalls=(1 if used_rg else 0),
    )

    warn_lines: list[str] = []
    if path_errors:
        warn_lines.append("路径提示: " + _clip_utf8_bytes("; ".join(path_errors), 320))
    if dropped_queries:
        warn_lines.append(f"[提示：单次最多 {MAX_GREP_QUERIES} 条 queries，已忽略其余 {dropped_queries} 条]")
    if collect_meta["skipped_large"] > 0:
        warn_lines.append(f"[提示：跳过 {collect_meta['skipped_large']} 个超过 2MB 的大文件；如需检索大文件请缩小范围或直接 read_file]")
    if collect_meta["hit_max_files"]:
        warn_lines.append(f"[提示：候选文件已达 {collect_meta['max_files']} 上限（存在未扫描文件）；请缩小 paths 或加 include_glob]")
    if killed_by_worker_timeout:
        warn_lines.append(
            f"[警告：正则检索触发 {budget_sec:.1f}s 隔离进程硬超时并已强杀（可能存在指数级回溯）；请改写正则、设 is_regex=false 或缩小 paths/include_glob]"
        )
    elif timed_out:
        warn_lines.append(
            f"[警告：检索触达 {budget_sec:.1f}s 超时护栏，已扫描 {total_files_scanned}/{max(total_candidate_files, total_files_scanned)} 个文件；请缩小 paths/include_glob 或设 is_regex=false]"
        )
    warn_prefix = ("\n".join(warn_lines) + "\n") if warn_lines else ""
    mode_tag = f" · mode={output_mode}" if output_mode != "matches" else ""
    engine_tag = " · rg" if used_rg else ""
    file_denom = max(total_candidate_files, total_files_scanned)

    if len(query_list) == 1:
        recs = per_query_records[0]
        total_hits = sum(r["total_count"] for r in recs)
        top_hdr = f"{warn_prefix}[{total_hits} matches in {len(recs)}/{file_denom} files{engine_tag}{mode_tag} · {elapsed_ms:.1f}ms]"
        if not recs:
            return _enforce_hard_cap(top_hdr, MAX_OUTPUT_BYTES), False
        avail = MAX_OUTPUT_BYTES - _utf8_len(top_hdr) - 4
        body = _render_grep_single_query(recs, output_mode, max_matches, avail, "")
        return _enforce_hard_cap(f"{top_hdr}\n{body}", MAX_OUTPUT_BYTES), False

    grand_hits = sum(sum(r["total_count"] for r in q_recs) for q_recs in per_query_records)
    top_hdr = f"{warn_prefix}[{len(query_list)} queries · {grand_hits} matches across {file_denom} files{engine_tag}{mode_tag} · {elapsed_ms:.1f}ms]"
    sec_headers: list[str] = []
    q_needs: list[int] = []
    for qi, q_str in enumerate(query_list):
        recs = per_query_records[qi]
        q_total = sum(r["total_count"] for r in recs)
        q_disp = q_str if len(q_str) <= 60 else (q_str[:57] + "...")
        sh = f'## [Q{qi + 1}] "{q_disp}" ({q_total} matches in {len(recs)} files)'
        sec_headers.append(sh)
        if not recs:
            q_needs.append(_utf8_len(sh))
        elif output_mode == "files_only":
            q_needs.append(_utf8_len(sh) + 1 + sum(_utf8_len(r["fp"]) + 1 for r in recs))
        elif output_mode == "count":
            q_needs.append(_utf8_len(sh) + 1 + sum(_utf8_len(f"{r['fp']}: {r['total_count']}") + 1 for r in recs))
        else:
            q_needs.append(_utf8_len(sh) + 1 + sum(sum(_utf8_len(e[2]) + 1 for e in r["entries"]) for r in recs))

    sep_total = max(0, len(query_list) - 1) * 2
    avail_all = max(0, MAX_OUTPUT_BYTES - _utf8_len(top_hdr) - 1 - sep_total - 16)
    q_budgets = _compute_water_fill_budgets(q_needs, avail_all)

    sections: list[str] = []
    for qi in range(len(query_list)):
        sections.append(_render_grep_single_query(per_query_records[qi], output_mode, max_matches, q_budgets[qi], sec_headers[qi]))
    return _enforce_hard_cap(top_hdr + "\n" + "\n\n".join(sections), MAX_OUTPUT_BYTES), False


# --- Tool 2: fast_io_glob_tree ---

def handle_glob_tree(args: dict, plugin_data: str | None = None) -> tuple[str, bool]:
    t0 = time.perf_counter()
    raw_root = args.get("root_path") or args.get("path") or ""
    ok, root, err = check_safe_local_path(raw_root, allow_directory=True)
    if not ok:
        return f"路径错误: {err}", True
    if not os.path.exists(root):
        return f"目录不存在: {root}", True
    if not os.path.isdir(root):
        return f"目标不是目录: {root}", True
    root_ok, root_err = _check_safe_scan_root(root)
    if not root_ok:
        return root_err, True

    raw_pattern = str(args.get("pattern") or "").strip()
    globs = _expand_glob_patterns(raw_pattern)

    max_depth = _safe_int(args.get("max_depth"), 4, 1, 12)
    max_entries = _safe_int(args.get("max_entries"), 200, 1, 500)

    gi = _GitIgnoreMatcher(root)
    entries_out: list[str] = []
    truncated_by_entries = False
    scanned_files = 0

    def _walk(cur_dir: str, depth: int) -> None:
        nonlocal truncated_by_entries, scanned_files
        if depth > max_depth or len(entries_out) >= max_entries:
            if len(entries_out) >= max_entries:
                truncated_by_entries = True
            return
        gi.ensure_dir_loaded(cur_dir)
        try:
            with os.scandir(cur_dir) as it:
                items = list(it)
        except OSError:
            return
        items.sort(key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()))
        for entry in items:
            if len(entries_out) >= max_entries:
                truncated_by_entries = True
                return
            try:
                if entry.is_symlink():
                    continue
                is_dir = entry.is_dir(follow_symlinks=False)
                if gi.is_ignored(entry.path, entry.name, is_dir, skip_binary=False):
                    continue
                rel = os.path.relpath(entry.path, root).replace("\\", "/")
                if not is_dir:
                    scanned_files += 1
                if globs:
                    if is_dir:
                        _walk(entry.path, depth + 1)
                    elif any(_match_glob_pattern(rel, entry.name, "", g) for g in globs):
                        entries_out.append(f"{rel}  ({_fmt_size(entry.stat(follow_symlinks=False).st_size)})")
                elif is_dir:
                    entries_out.append(f"{rel}/")
                    _walk(entry.path, depth + 1)
                else:
                    entries_out.append(f"{rel}  ({_fmt_size(entry.stat(follow_symlinks=False).st_size)})")
            except OSError:
                continue

    _walk(root, 1)

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    update_fast_io_stats(plugin_data, globCalls=1, totalCalls=1, filesScanned=scanned_files)

    if not entries_out:
        header = f"=== {root} [0 entries · {elapsed_ms:.1f}ms] ==="
        return _enforce_hard_cap(f"{header}\n(无匹配条目)", MAX_OUTPUT_BYTES), False

    est_hdr = f"=== {root} [{len(entries_out)} entries (truncated at {max_entries}) · {elapsed_ms:.1f}ms] ==="
    foot_reserve = 100
    body_budget = max(0, MAX_OUTPUT_BYTES - _utf8_len(est_hdr) - 2)

    kept: list[str] = []
    used = 0
    byte_omitted = 0
    for idx, line in enumerate(entries_out):
        b = _utf8_len(line) + 1
        rem_after = len(entries_out) - idx - 1
        limit = body_budget - (foot_reserve if (rem_after > 0 or truncated_by_entries) else 0)
        if used + b > limit and kept:
            byte_omitted = len(entries_out) - idx
            break
        if used + b > body_budget:
            byte_omitted = len(entries_out) - idx
            break
        kept.append(line)
        used += b

    trunc_tag = ""
    if byte_omitted > 0:
        trunc_tag = " (8.8KB cap)"
    elif truncated_by_entries:
        trunc_tag = f" (capped at {max_entries})"

    header = f"=== {root} [{len(kept)} entries{trunc_tag} · {elapsed_ms:.1f}ms] ==="
    footer = ""
    if byte_omitted > 0 or truncated_by_entries:
        more_txt = f"+{byte_omitted} more" if byte_omitted > 0 else "more"
        footer = f"\n... [truncated ({more_txt} entries); narrow root_path, set pattern, or lower max_depth]"
    return _enforce_hard_cap(header + "\n" + "\n".join(kept) + footer, MAX_OUTPUT_BYTES), False


# --- Tool 3: fast_io_outline (pagination + symbol drilldown + HTML script-first) ---

# Symbol tuple: (level: int, display_line: str, start_line: int, end_line: int, symbol_name: str)
_SymbolItem = tuple[int, str, int, int, str]

_PY_FALLBACK_RE = re.compile(r"^(\s*)(async\s+def|def|class)\s+([A-Za-z_]\w*)\s*(\([^)\r\n]*\))?", re.MULTILINE)


def _outline_python(text: str) -> list[_SymbolItem]:
    import ast

    out: list[_SymbolItem] = []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        for m in _PY_FALLBACK_RE.finditer(text):
            ln = text.count("\n", 0, m.start()) + 1
            indent_lvl = 0 if len(m.group(1)) == 0 else 1
            name = m.group(3)
            out.append((indent_lvl, f"{'  ' * (len(m.group(1)) // 4)}[L{ln}] {m.group(2)} {name}{m.group(4) or ''}", ln, ln, name))
        return out

    def _args(a) -> str:
        ns = [x.arg for x in getattr(a, "posonlyargs", []) + a.args]
        if a.vararg:
            ns.append("*" + a.vararg.arg)
        ns.extend(x.arg for x in a.kwonlyargs)
        if a.kwarg:
            ns.append("**" + a.kwarg.arg)
        return f"({', '.join(ns[:6])}{', ...' if len(ns) > 6 else ''})"

    for node in tree.body:
        el = getattr(node, "end_lineno", node.lineno) or node.lineno
        if isinstance(node, ast.ClassDef):
            out.append((0, f"[L{node.lineno}-L{el}] class {node.name}", node.lineno, el, node.name))
            for ch in node.body:
                if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    kw = "async def" if isinstance(ch, ast.AsyncFunctionDef) else "def"
                    cel = getattr(ch, "end_lineno", ch.lineno) or ch.lineno
                    out.append((1, f"  [L{ch.lineno}-L{cel}] {kw} {ch.name}{_args(ch.args)}", ch.lineno, cel, f"{node.name}.{ch.name}"))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            kw = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
            out.append((0, f"[L{node.lineno}-L{el}] {kw} {node.name}{_args(node.args)}", node.lineno, el, node.name))
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id.isupper() and len(t.id) >= 3:
                    out.append((0, f"[L{node.lineno}-L{el}] const {t.id}", node.lineno, el, t.id))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id.isupper() and len(node.target.id) >= 3:
            out.append((0, f"[L{node.lineno}-L{el}] const {node.target.id}", node.lineno, el, node.target.id))
    del tree
    return out


def _find_brace_block_end(lines: list[str], start_idx: int) -> int:
    depth, entered = 0, False
    for idx in range(start_idx, min(len(lines), start_idx + 2000)):
        ln = lines[idx]
        opens, closes = ln.count("{"), ln.count("}")
        if not opens and not closes:
            continue
        if opens and not closes:
            depth += opens
            entered = True
        elif closes and not opens:
            if entered:
                depth -= closes
                if depth <= 0:
                    return idx + 1
        else:
            for ch in ln:
                if ch == "{":
                    depth += 1
                    entered = True
                elif ch == "}" and entered:
                    depth -= 1
                    if depth <= 0:
                        return idx + 1
    return start_idx + 1


_JS_TS_PATTERNS = (
    re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?(class|interface|type|enum)\s+([A-Za-z_$][\w$]*)"),
    re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)\s*\("),
    re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>"),
    re.compile(r"^\s*export\s+(?:default\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\b"),
    re.compile(r"^(?:\s{2,8}|\t)(?:public\s+|private\s+|protected\s+|static\s+|async\s+|get\s+|set\s+)*([A-Za-z_$][\w$]*)\s*\([^;]*\)\s*(?::\s*[^{]+)?\{"),
)
_JS_KEYWORDS = frozenset({"if", "for", "while", "switch", "catch", "return", "sizeof", "typeof", "function"})


def _outline_js_ts(lines: list[str], line_offset: int = 0) -> list[_SymbolItem]:
    out: list[_SymbolItem] = []
    for idx, line in enumerate(lines):
        if len(out) >= 2000:
            break
        s = line.rstrip()
        if not s or s.lstrip().startswith(("//", "/*", "*")):
            continue
        indent = len(line) - len(line.lstrip(" \t"))
        ln1 = idx + 1 + line_offset
        m0 = _JS_TS_PATTERNS[0].match(s)
        if m0:
            el = (_find_brace_block_end(lines, idx) if "{" in s else idx + 1) + line_offset
            name = m0.group(2)
            out.append((0 if indent == 0 else 1, f"[L{ln1}-L{el}] {m0.group(1)} {name}", ln1, el, name))
            continue
        if "function" in s:
            m1 = _JS_TS_PATTERNS[1].match(s)
            if m1:
                el = _find_brace_block_end(lines, idx) + line_offset
                name = m1.group(2)
                out.append((0 if indent == 0 else 1, f"[L{ln1}-L{el}] {'async function' if m1.group(1) else 'function'} {name}()", ln1, el, name))
                continue
        if "=>" in s:
            m2 = _JS_TS_PATTERNS[2].match(s)
            if m2:
                el = (_find_brace_block_end(lines, idx) if "{" in s else idx + 1) + line_offset
                name = m2.group(1)
                out.append((0 if indent == 0 else 1, f"[L{ln1}-L{el}] const {name} =>", ln1, el, name))
                continue
        if "export" in s:
            m_exp = _JS_TS_PATTERNS[3].match(s)
            if m_exp:
                el = (_find_brace_block_end(lines, idx) if "{" in s else idx + 1) + line_offset
                name = m_exp.group(1)
                out.append((0 if indent == 0 else 1, f"[L{ln1}-L{el}] export {name}", ln1, el, name))
                continue
        if "(" in s and "{" in s:
            m3 = _JS_TS_PATTERNS[4].match(s)
            if m3 and m3.group(1) not in _JS_KEYWORDS:
                el = _find_brace_block_end(lines, idx) + line_offset
                name = m3.group(1)
                out.append((1, f"  [L{ln1}-L{el}] method {name}()", ln1, el, name))
    return out


_CS_NAMESPACE_RE = re.compile(r"^\s*namespace\s+([A-Za-z_][\w.]*)")
_CS_TYPE_RE = re.compile(r"^\s*(?:(?:public|internal|private|protected|static|sealed|abstract|partial)\s+)*(class|struct|interface|enum|record)\s+([A-Za-z_]\w*)")
_CS_METHOD_RE = re.compile(
    r"^\s*(?:(?:public|internal|private|protected|static|virtual|override|async|extern|unsafe|new|readonly)\s+)+[\w<>\[\]?,.]+(?:\s*,\s*[\w<>\[\]?,.]+)*\s+([A-Za-z_]\w*)\s*\(([^)]*)\)"
)
_CS_TYPE_KEYWORDS = ("class ", "struct ", "interface ", "enum ", "record ")
_CS_MODIFIER_HEADS = frozenset({
    "public", "internal", "private", "protected", "static", "virtual", "override",
    "async", "extern", "unsafe", "new", "readonly", "sealed", "abstract", "partial",
})


def _outline_csharp(lines: list[str]) -> list[_SymbolItem]:
    out: list[_SymbolItem] = []
    for idx, line in enumerate(lines):
        if len(out) >= 2000:
            break
        s = line.strip()
        if not s or s[0] in ("/", "[", "#", "{", "}"):
            continue
        ft = s.split(None, 1)[0]
        if ft == "namespace":
            mn = _CS_NAMESPACE_RE.match(line)
            if mn:
                el = _find_brace_block_end(lines, idx)
                name = mn.group(1)
                out.append((0, f"[L{idx + 1}-L{el}] namespace {name}", idx + 1, el, name))
                continue
        if any(kw in s for kw in _CS_TYPE_KEYWORDS):
            mt = _CS_TYPE_RE.match(line)
            if mt:
                el = _find_brace_block_end(lines, idx)
                name = mt.group(2)
                out.append((0, f"[L{idx + 1}-L{el}] {mt.group(1)} {name}", idx + 1, el, name))
                continue
        if "(" in s and ft in _CS_MODIFIER_HEADS:
            mm = _CS_METHOD_RE.match(line)
            if mm and mm.group(1) not in _JS_KEYWORDS:
                has_body = ("{" in s) or (not s.endswith(";") and idx + 1 < len(lines) and "{" in lines[idx + 1])
                el = _find_brace_block_end(lines, idx) if has_body else (idx + 1)
                name = mm.group(1)
                out.append((1, f"  [L{idx + 1}-L{el}] {name}()", idx + 1, el, name))
    return out


_GO_RE = re.compile(r"^\s*(?:type\s+([A-Za-z_]\w*)\s+(struct|interface)|func\s+(?:\([^)]+\)\s*)?([A-Za-z_]\w*)\s*\()")
_RS_RE = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?(mod|struct|enum|trait|impl|fn)\s+([A-Za-z_][\w<>:]*)")
_MD_HEAD_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*$")
_HTML_TAG_RE = re.compile(r"<\s*(style|script|template|header|section|footer|main|nav)\b([^>]*)>", re.IGNORECASE)
_HTML_ID_RE = re.compile(r'\bid\s*=\s*["\']([^"\']+)["\']', re.IGNORECASE)
_HTML_SRC_RE = re.compile(r'\bsrc\s*=\s*["\']([^"\']+)["\']', re.IGNORECASE)
_VUE_SFC_TAG_RE = re.compile(r"^<\s*(template|script|style)\b([^>]*)>", re.IGNORECASE)
_VUE_TMPL_OPEN_RE = re.compile(r"<\s*template\b[^>]*>", re.IGNORECASE)
_VUE_TMPL_CLOSE_RE = re.compile(r"</\s*template\b[^>]*>", re.IGNORECASE)
_VUE_EXPORT_RE = re.compile(r"^\s*(export\s+default\b|export\s+(?:const|let|var)\s+([A-Za-z_$][\w$]*)|(?:const\s+\w+\s*=\s*)?(defineProps|defineEmits|defineExpose|defineModel|defineOptions)\b)")
_YAML_KEY_RE = re.compile(r'^([ \t]*)([A-Za-z0-9_.\-/]+|"[^"]+"|\'[^\']+\')\s*:(?:\s+(.*)|\s*)$')
_LINE_RANGE_SHIFT_RE = re.compile(r"\[L(\d+)-L(\d+)\]")


def _outline_go_or_rust(lines: list[str], is_go: bool) -> list[_SymbolItem]:
    out: list[_SymbolItem] = []
    rx = _GO_RE if is_go else _RS_RE
    for idx, line in enumerate(lines):
        if len(out) >= 2000:
            break
        m = rx.match(line)
        if m:
            indent = len(line) - len(line.lstrip(" \t"))
            el = _find_brace_block_end(lines, idx) if "{" in line else idx + 1
            if is_go:
                name = m.group(1) or m.group(3)
                lbl = f"type {m.group(1)} {m.group(2)}" if m.group(1) else f"func {m.group(3)}()"
            else:
                name = m.group(2)
                lbl = f"{m.group(1)} {name}"
            out.append((0 if indent == 0 else 1, f"[L{idx + 1}-L{el}] {lbl}", idx + 1, el, name))
    return out


def _outline_markdown(lines: list[str]) -> list[_SymbolItem]:
    in_fence, headings = False, []
    for idx, line in enumerate(lines):
        if line.lstrip().startswith(("```", "~~~")):
            in_fence = not in_fence
        elif not in_fence:
            m = _MD_HEAD_RE.match(line)
            if m:
                headings.append((idx + 1, len(m.group(1)), m.group(2)))
    out: list[_SymbolItem] = []
    for i, (ln, lvl, title) in enumerate(headings):
        end_ln = next((nl - 1 for nl, nlvl, _ in headings[i + 1 :] if nlvl <= lvl), len(lines))
        prio = 0 if lvl <= 2 else 1
        out.append((prio, f"{'  ' * (lvl - 1)}[L{ln}-L{end_ln}] {'#' * lvl} {title}", ln, end_ln, title))
    return out


def _outline_css(lines: list[str]) -> list[_SymbolItem]:
    out: list[_SymbolItem] = []
    for idx, line in enumerate(lines):
        if len(out) >= 1000:
            break
        s = line.strip()
        if not s or s.startswith(("/*", "*", "//", "--")) or (":" in s and not s.startswith((":root", "@media", "@keyframes")) and not s.endswith("{")):
            continue
        if s.endswith("{") and not s.startswith(("from", "to", "0%", "100%")):
            sel = s[:-1].strip()
            if sel:
                indent = len(line) - len(line.lstrip(" \t"))
                el = _find_brace_block_end(lines, idx)
                out.append((0 if indent == 0 else 1, f"[L{idx + 1}-L{el}] {sel[:90]}", idx + 1, el, sel[:90]))
    return out


def _outline_html(lines: list[str]) -> list[_SymbolItem]:
    """HTML outline prioritizing <script> JS functions/classes/exports FIRST, then compact structural & <style> summary."""
    script_syms: list[_SymbolItem] = []
    struct_syms: list[_SymbolItem] = []
    style_syms: list[_SymbolItem] = []

    idx, col, total = 0, 0, len(lines)
    while idx < total:
        line = lines[idx]
        m = _HTML_TAG_RE.search(line, col)
        if not m:
            idx += 1
            col = 0
            continue
        tag = m.group(1).lower()
        attrs = m.group(2) or ""
        mid = _HTML_ID_RE.search(attrs)
        msrc = _HTML_SRC_RE.search(attrs) if tag == "script" else None
        close_needle = f"</{tag}"

        # Search for matching closing tag starting after opening tag on current line
        end_idx = idx
        next_col = m.end()
        same_pos = line.lower().find(close_needle, m.end())
        if same_pos >= 0:
            gt = line.find(">", same_pos)
            next_col = (gt + 1) if gt >= 0 else len(line)
        else:
            found_close = False
            for j in range(idx + 1, total):
                cpos = lines[j].lower().find(close_needle)
                if cpos >= 0:
                    end_idx = j
                    gt = lines[j].find(">", cpos)
                    next_col = (gt + 1) if gt >= 0 else len(lines[j])
                    found_close = True
                    break
            if not found_close:
                end_idx = idx
                next_col = m.end()

        s_ln, e_ln = idx + 1, end_idx + 1
        if tag == "script":
            tag_meta = f"#{mid.group(1)}" if mid else (f' src="{msrc.group(1)}"' if msrc else "")
            script_syms.append((0, f"[L{s_ln}-L{e_ln}] <script{tag_meta}>", s_ln, e_ln, f"script{tag_meta}"))
            if end_idx > idx + 1:
                for lvl, sym_txt, sln, sel, sname in _outline_js_ts(lines[idx + 1 : end_idx], line_offset=idx + 1):
                    script_syms.append((lvl, "  " + sym_txt, sln, sel, sname))
            idx = end_idx
            col = next_col
        elif tag == "style":
            if end_idx > idx + 1:
                style_slice = lines[idx + 1 : end_idx]
                rule_cnt = max(len(_outline_css(style_slice)), sum(sl.count("{") for sl in style_slice))
            else:
                rule_cnt = 0
            style_syms.append((2, f"[L{s_ln}-L{e_ln}] <style> ({rule_cnt} rules)", s_ln, e_ln, "style"))
            idx = end_idx
            col = next_col
        else:
            id_suf = f"#{mid.group(1)}" if mid else ""
            struct_syms.append((2, f"[L{s_ln}-L{e_ln}] <{tag}{id_suf}>", s_ln, e_ln, f"{tag}{id_suf}"))
            col = m.end()

    return script_syms + struct_syms + style_syms


def _outline_json(lines: list[str], text: str) -> list[_SymbolItem]:
    stripped = text.lstrip()
    if not stripped:
        return []
    parsed_meta: dict[str, str] = {}
    root_array_len: int | None = None
    try:
        loaded = json.loads(text)
        if isinstance(loaded, dict):
            for k, v in loaded.items():
                if isinstance(v, dict):
                    parsed_meta[str(k)] = f"object, {len(v)} keys"
                elif isinstance(v, list):
                    parsed_meta[str(k)] = f"array, {len(v)} items"
                elif isinstance(v, bool):
                    parsed_meta[str(k)] = "bool"
                elif v is None:
                    parsed_meta[str(k)] = "null"
                elif isinstance(v, (int, float)):
                    parsed_meta[str(k)] = "number"
                elif isinstance(v, str):
                    parsed_meta[str(k)] = "string"
        elif isinstance(loaded, list):
            root_array_len = len(loaded)
    except Exception:
        pass

    if stripped.startswith("["):
        cnt_lbl = f" ({root_array_len} items)" if root_array_len is not None else ""
        end_ln = max(1, len(lines))
        return [(0, f"[L1-L{end_ln}] [root array]{cnt_lbl}", 1, end_ln, "root")]
    if not stripped.startswith("{"):
        return []

    out: list[_SymbolItem] = []
    n = len(text)
    i = 0
    ln = 1
    depth = 0
    in_str = False
    esc = False
    expect_key = False
    cur_key: str | None = None
    cur_key_line = 1
    cur_val_type = ""
    await_val_type = False

    def _finish_key(end_ln: int) -> None:
        nonlocal cur_key, cur_val_type
        if cur_key is not None:
            vmeta = parsed_meta.get(cur_key) or cur_val_type or "value"
            el = max(cur_key_line, end_ln)
            out.append((0, f'[L{cur_key_line}-L{el}] "{cur_key}" ({vmeta})', cur_key_line, el, cur_key))
            cur_key = None
            cur_val_type = ""

    while i < n and len(out) < 1000:
        ch = text[i]
        if ch == "\n":
            ln += 1
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            i += 1
            continue

        if ch == '"':
            if depth == 1 and expect_key:
                start_q = i + 1
                k_ln = ln
                j = start_q
                k_esc = False
                while j < n:
                    cj = text[j]
                    if cj == "\n":
                        ln += 1
                    if k_esc:
                        k_esc = False
                    elif cj == "\\":
                        k_esc = True
                    elif cj == '"':
                        break
                    j += 1
                raw_k = text[start_q:j]
                try:
                    cur_key = json.loads('"' + raw_k + '"')
                except Exception:
                    cur_key = raw_k
                cur_key_line = k_ln
                expect_key = False
                i = j + 1
                continue
            if depth == 1 and await_val_type:
                cur_val_type = "string"
                await_val_type = False
            in_str = True
            i += 1
            continue

        if ch == "{":
            if depth == 1 and await_val_type:
                cur_val_type = "object"
                await_val_type = False
            depth += 1
            if depth == 1:
                expect_key = True
        elif ch == "}":
            if depth == 1:
                _finish_key(ln)
            depth = max(0, depth - 1)
        elif ch == "[":
            if depth == 1 and await_val_type:
                cur_val_type = "array"
                await_val_type = False
            depth += 1
        elif ch == "]":
            depth = max(0, depth - 1)
        elif depth == 1 and ch == ":" and cur_key is not None:
            await_val_type = True
        elif depth == 1 and ch == ",":
            _finish_key(ln)
            expect_key = True
            await_val_type = False
        elif depth == 1 and await_val_type and not ch.isspace():
            if ch in "tf":
                cur_val_type = "bool"
            elif ch == "n":
                cur_val_type = "null"
            elif ch in "-0123456789":
                cur_val_type = "number"
            await_val_type = False
        i += 1

    if cur_key is not None and len(out) < 1000:
        _finish_key(ln)
    return out


def _outline_yaml(lines: list[str]) -> list[_SymbolItem]:
    top_entries: list[tuple[int, str, str]] = []
    sub_entries: list[tuple[int, str]] = []
    block_indent: int | None = None

    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if block_indent is not None:
            if indent > block_indent:
                continue
            block_indent = None
        if stripped in ("---", "..."):
            continue
        if stripped.startswith("-"):
            continue
        m = _YAML_KEY_RE.match(line)
        if not m:
            continue
        ind_str, key, val = m.group(1), m.group(2), (m.group(3) or "").strip()
        if "\t" in ind_str:
            continue
        ind_len = len(ind_str)
        if val in ("|", "|-", "|+", ">", ">-", ">+"):
            block_indent = ind_len
        if ind_len == 0:
            preview = ""
            if val and not val.startswith(("#", "|", ">")):
                clean_v = val.split(" #", 1)[0].strip()
                preview = f": {clean_v[:36]}{'...' if len(clean_v) > 36 else ''}" if clean_v else ""
            top_entries.append((idx + 1, key, preview))
        elif ind_len in (2, 4) and len(sub_entries) < 400:
            sub_entries.append((idx + 1, key))

    out: list[_SymbolItem] = []
    sub_idx = 0
    total_lines = len(lines)
    for i, (ln, key, preview) in enumerate(top_entries):
        next_top_ln = top_entries[i + 1][0] if i + 1 < len(top_entries) else (total_lines + 1)
        end_ln = next_top_ln - 1
        while end_ln > ln and (not lines[end_ln - 1].strip() or lines[end_ln - 1].strip().startswith("#")):
            end_ln -= 1
        el = max(ln, end_ln)
        out.append((0, f"[L{ln}-L{el}] {key}{preview}", ln, el, key))
        while sub_idx < len(sub_entries) and sub_entries[sub_idx][0] < next_top_ln:
            sln, skey = sub_entries[sub_idx]
            if sln > ln:
                out.append((1, f"  [L{sln}] {skey}", sln, sln, f"{key}.{skey}"))
            sub_idx += 1
    return out


def _outline_vue(lines: list[str]) -> list[_SymbolItem]:
    out: list[_SymbolItem] = []
    idx, total = 0, len(lines)
    while idx < total:
        m = _VUE_SFC_TAG_RE.match(lines[idx])
        if not m:
            idx += 1
            continue
        tag = m.group(1).lower()
        attrs = " ".join((m.group(2) or "").strip().split())
        if tag == "template":
            depth = 0
            end_idx = total - 1
            for j in range(idx, total):
                lj = lines[j]
                opens = sum(1 for om in _VUE_TMPL_OPEN_RE.finditer(lj) if not om.group(0).rstrip().endswith("/>"))
                closes = len(_VUE_TMPL_CLOSE_RE.findall(lj))
                depth += opens - closes
                if depth <= 0:
                    end_idx = j
                    break
        else:
            close_needle = f"</{tag}"
            end_idx = next((j for j in range(idx, total) if close_needle in lines[j].lower()), idx)
        attr_suffix = f" {attrs[:48]}" if attrs else ""
        s_ln, e_ln = idx + 1, end_idx + 1
        out.append((0, f"[L{s_ln}-L{e_ln}] <{tag}{attr_suffix}>", s_ln, e_ln, tag))

        if tag == "script" and end_idx > idx + 1:
            script_lines = lines[idx + 1 : end_idx]
            off = idx + 1
            js_syms = _outline_js_ts(script_lines, line_offset=off)
            seen_lns = {sln for _, _, sln, _, _ in js_syms}
            extra_vue: list[_SymbolItem] = []
            for s_i, s_line in enumerate(script_lines):
                abs_ln = s_i + 1 + off
                if abs_ln in seen_lns:
                    continue
                mv = _VUE_EXPORT_RE.match(s_line)
                if mv:
                    lbl = mv.group(3) or (f"export {mv.group(2)}" if mv.group(2) else "export default")
                    sname = mv.group(3) or mv.group(2) or "default"
                    el = (_find_brace_block_end(script_lines, s_i) if "{" in s_line else s_i + 1) + off
                    extra_vue.append((1, f"  [L{abs_ln}-L{el}] {lbl}", abs_ln, el, sname))
            merged = [(lvl + 1, "  " + sym, sln, sel, sname) for lvl, sym, sln, sel, sname in js_syms] + extra_vue
            merged.sort(key=lambda item: item[2])
            out.extend(merged[:500])
            idx = end_idx + 1
        elif tag == "style" and end_idx > idx + 1:
            off = idx + 1
            for lvl, csym, cln, cel, cname in _outline_css(lines[off:end_idx])[:20]:
                shifted = _LINE_RANGE_SHIFT_RE.sub(lambda mm: f"[L{int(mm.group(1)) + off}-L{int(mm.group(2)) + off}]", csym)
                out.append((lvl + 2, "  " + shifted, cln + off, cel + off, cname))
            idx = end_idx + 1
        else:
            idx = end_idx + 1
    return out


def _render_outline_symbol_drilldown(rec: dict, symbol_query: str, budget: int) -> str:
    norm = rec["norm"]
    line_cnt = rec["line_cnt"]
    syms: list[_SymbolItem] = rec["syms"]
    lines: list[str] = rec.get("lines") or []

    q_raw = symbol_query.strip()
    q_low = q_raw.lower()
    q_bare = q_low[:-2] if q_low.endswith("()") else q_low

    exact: list[_SymbolItem] = []
    partial: list[_SymbolItem] = []
    for item in syms:
        _lvl, disp, _sln, _eln, sname = item
        full_l = sname.lower()
        leaf_l = full_l.rsplit(".", 1)[-1]
        if full_l == q_bare or leaf_l == q_bare:
            exact.append(item)
        elif q_bare in full_l or q_bare in disp.lower():
            partial.append(item)

    matched = exact if exact else partial
    extra_related = len(partial) if exact else 0

    if not matched:
        header = f'=== {norm} ({line_cnt} lines) [symbol="{q_raw}" · 0 matches] ==='
        out = f'{header}\n(未找到匹配 "{q_raw}" 的符号；可去掉 symbol 参数查看完整大纲)'
        return _clip_utf8_bytes(out, budget) if budget > 0 and _utf8_len(out) > budget else out

    extra_note = f" · +{extra_related} related" if extra_related > 0 else ""
    header = f'=== {norm} ({line_cnt} lines) [symbol="{q_raw}" · {len(matched)} match{"es" if len(matched) != 1 else ""}{extra_note}] ==='
    hdr_bytes = _utf8_len(header) + 1
    if budget <= hdr_bytes:
        return _clip_utf8_bytes(header, max(32, budget))

    body_budget = max(0, budget - hdr_bytes)
    snippet_items = matched[:8]
    overflow_items = matched[8:]
    overflow_reserve = min(400, sum(_utf8_len(it[1].strip()) + 3 for it in overflow_items[:6]) + 64) if overflow_items else 0
    snip_total_budget = max(128, body_budget - overflow_reserve)

    # Estimate snippet needs for water-fill across matched symbols
    needs: list[int] = []
    for _lvl, disp, sln, eln, _sname in snippet_items:
        s_idx = max(0, sln - 1)
        e_idx = min(line_cnt, max(sln, eln))
        est = _utf8_len(disp.strip()) + 32
        for li in range(s_idx, min(e_idx, s_idx + 220)):
            est += min(310, _utf8_len(lines[li]) + 10)
        needs.append(est)

    sep_bytes = max(0, len(snippet_items) - 1) * 2
    per_budgets = _compute_water_fill_budgets(needs, max(64, snip_total_budget - sep_bytes))

    blocks: list[str] = []
    for item, sb in zip(snippet_items, per_budgets):
        _lvl, disp, sln, eln, _sname = item
        s_clamped = max(1, min(line_cnt, sln))
        e_clamped = max(s_clamped, min(line_cnt, eln))
        span = e_clamped - s_clamped + 1
        title = f"--- {disp.strip()} ({span} lines) ---"
        out_lines = [title]
        used = _utf8_len(title) + 1
        tail_reserve = 96
        last_shown = s_clamped - 1
        for ln_no in range(s_clamped, e_clamped + 1):
            raw_l = lines[ln_no - 1]
            if len(raw_l) > 280:
                raw_l = raw_l[:280] + " ..."
            fmt_l = f"L{ln_no}: {raw_l}"
            b = _utf8_len(fmt_l) + 1
            rem_lines = e_clamped - ln_no
            limit = sb - (tail_reserve if rem_lines > 0 else 0)
            if used + b > limit and last_shown >= s_clamped:
                break
            if used + b > sb:
                break
            out_lines.append(fmt_l)
            used += b
            last_shown = ln_no
        if last_shown < e_clamped:
            next_start = last_shown + 1
            out_lines.append(
                f"... [truncated at L{last_shown} of L{s_clamped}-L{e_clamped}; read_file L{next_start}-L{min(e_clamped, next_start + 799)}]"
            )
        blocks.append("\n".join(out_lines))

    body = "\n\n".join(blocks)
    if overflow_items:
        extra_lines = [f"... [+{len(overflow_items)} additional matching symbols:]"]
        for it in overflow_items[:6]:
            extra_lines.append("  " + it[1].strip())
        if len(overflow_items) > 6:
            extra_lines.append(f"  ... (+{len(overflow_items) - 6} more)")
        cand = body + "\n\n" + "\n".join(extra_lines)
        if _utf8_len(cand) <= body_budget:
            body = cand

    out = header + "\n" + body
    return _clip_utf8_bytes(out, budget) if _utf8_len(out) > budget else out


def _render_outline_file_with_budget(rec: dict, budget: int, page: int = 1) -> str:
    norm, line_cnt, syms = rec["norm"], rec["line_cnt"], rec["syms"]
    total_syms = len(syms)
    if not syms:
        header = f"=== {norm} ({line_cnt} lines, 0 symbols) ==="
        out = f"{header}\n(未提取到顶层符号定义)"
        return _clip_utf8_bytes(out, budget) if budget > 0 and _utf8_len(out) > budget else out

    plain_hdr = f"=== {norm} ({line_cnt} lines, {total_syms} symbols) ==="
    paged_hdr_sample = f"=== {norm} ({line_cnt} lines) [page {page}/99 · total {total_syms} symbols] ==="
    hdr_bytes = max(_utf8_len(plain_hdr), _utf8_len(paged_hdr_sample)) + 1
    if budget <= _utf8_len(plain_hdr) + 1:
        return _clip_utf8_bytes(plain_hdr, max(32, budget))

    full_body_bytes = sum(_utf8_len(s[1]) + 1 for s in syms)
    if page == 1 and _utf8_len(plain_hdr) + 1 + full_body_bytes <= budget:
        return plain_hdr + "\n" + "\n".join(s[1] for s in syms)

    foot_reserve = 108
    usable = max(128, budget - hdr_bytes - foot_reserve)

    # Pack symbols sequentially into deterministic pages within usable byte budget
    pages: list[list[_SymbolItem]] = []
    cur_page: list[_SymbolItem] = []
    cur_bytes = 0
    for item in syms:
        b = _utf8_len(item[1]) + 1
        if cur_page and cur_bytes + b > usable:
            pages.append(cur_page)
            cur_page = [item]
            cur_bytes = b
        else:
            cur_page.append(item)
            cur_bytes += b
    if cur_page:
        pages.append(cur_page)

    total_pages = max(1, len(pages))
    header = f"=== {norm} ({line_cnt} lines) [page {page}/{total_pages} · total {total_syms} symbols] ==="
    if page > total_pages:
        out = f"{header}\n(页码超出范围：共 {total_pages} 页，请改用 page=1..{total_pages})"
        return _clip_utf8_bytes(out, budget) if _utf8_len(out) > budget else out

    chosen = pages[page - 1]
    lines_out = [s[1] for s in chosen]

    footer = ""
    if page < total_pages:
        next_start = pages[page][0][2]
        next_end = max(s[3] for s in pages[-1])
        footer = f'... [page {page}/{total_pages} · next: page={page + 1} (L{next_start}-L{next_end}) or symbol="<name>"]'
    elif total_pages > 1:
        footer = f'... [page {page}/{total_pages} (end) · use symbol="<name>" to inspect body]'

    body_budget = max(0, budget - _utf8_len(header) - 1)
    if footer:
        while len(lines_out) > 1 and _utf8_len("\n".join(lines_out)) + 1 + _utf8_len(footer) > body_budget:
            lines_out.pop()
        lines_out.append(footer)

    out = header + "\n" + "\n".join(lines_out)
    return _clip_utf8_bytes(out, budget) if _utf8_len(out) > budget else out


def _read_outline_raw(norm: str) -> tuple[bytes | None, str]:
    try:
        with open(norm, "rb") as fh:
            return fh.read(MAX_GREP_FILE_SIZE), ""
    except Exception as exc:
        return None, str(exc)


def handle_outline(args: dict, plugin_data: str | None = None) -> tuple[str, bool]:
    raw_paths = _extract_path_list(args)
    if not raw_paths:
        return "参数错误：请提供 paths 文件路径数组", True

    page = _safe_int(args.get("page"), 1, 1, 999)
    symbol_query = str(args.get("symbol") or "").strip()

    omitted_files = max(0, len(raw_paths) - MAX_OUTLINE_FILES)
    trunc_note = f"\n\n[提示：单次最多提取 {MAX_OUTLINE_FILES} 个文件骨架，已忽略其余 {omitted_files} 个]" if omitted_files else ""
    paths = raw_paths[:MAX_OUTLINE_FILES]

    slots: list[dict] = []
    valid_indices: list[int] = []
    total_read_bytes = 0
    for p in paths:
        ok, norm, err = check_safe_local_path(p, allow_directory=False)
        if not ok:
            slots.append({"static": f"=== {p} -> ERROR: {err} ==="})
            continue
        if not os.path.isfile(norm):
            slots.append({"static": f"=== {norm} -> ERROR: 文件不存在 ==="})
            continue
        try:
            fsize = os.path.getsize(norm)
        except OSError:
            fsize = 0
        valid_indices.append(len(slots))
        total_read_bytes += min(fsize, MAX_GREP_FILE_SIZE)
        slots.append({"norm": norm})

    use_pool = len(valid_indices) > 12 or total_read_bytes > MAX_GREP_FILE_SIZE
    prefetched: dict[int, tuple[bytes | None, str]] = {}
    if use_pool:
        pool = _get_io_pool()
        valid_norms = [slots[idx]["norm"] for idx in valid_indices]
        for idx, res in zip(valid_indices, pool.map(_read_outline_raw, valid_norms)):
            prefetched[idx] = res

    records: list[dict] = []
    ok_count = 0
    for idx, slot in enumerate(slots):
        if "static" in slot:
            records.append(slot)
            continue
        norm = slot["norm"]
        raw, read_err = prefetched.pop(idx) if use_pool else _read_outline_raw(norm)
        if read_err or raw is None:
            records.append({"static": f"=== {norm} -> ERROR: {read_err} ==="})
            continue
        try:
            text = decode_text_bytes(raw, truncated=(len(raw) == MAX_GREP_FILE_SIZE))
            del raw
            if text is None:
                records.append({"static": f"=== {norm} -> SKIPPED: 二进制文件 ==="})
                continue
            lines = text.splitlines()
            line_cnt = len(lines)
            ext = os.path.splitext(norm.lower())[1]
            if ext == ".py":
                syms = _outline_python(text)
            elif ext in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"):
                syms = _outline_js_ts(lines)
            elif ext == ".cs":
                syms = _outline_csharp(lines)
            elif ext == ".go":
                syms = _outline_go_or_rust(lines, True)
            elif ext == ".rs":
                syms = _outline_go_or_rust(lines, False)
            elif ext in (".md", ".markdown"):
                syms = _outline_markdown(lines)
            elif ext in (".html", ".htm"):
                syms = _outline_html(lines)
            elif ext in (".css", ".scss"):
                syms = _outline_css(lines)
            elif ext == ".json":
                syms = _outline_json(lines, text)
            elif ext in (".yaml", ".yml"):
                syms = _outline_yaml(lines)
            elif ext == ".vue":
                syms = _outline_vue(lines)
            else:
                syms = [(0, f"(暂未内置 {ext or '无扩展名'} 语法树提取，总计 {line_cnt} 行，请用 read_file 读取)", 1, max(1, line_cnt), "")]
            del text
            rec = {"norm": norm, "line_cnt": line_cnt, "syms": syms}
            if symbol_query:
                rec["lines"] = lines
            else:
                del lines
            ok_count += 1
            records.append(rec)
        except Exception as exc:
            records.append({"static": f"=== {norm} -> ERROR: {exc} ==="})

    sep_bytes = max(0, len(records) - 1) * 2
    trunc_bytes = _utf8_len(trunc_note)
    static_total = 0
    dyn_indices: list[int] = []
    dyn_needs: list[int] = []
    for i, r in enumerate(records):
        if "static" in r:
            r["static"] = _clip_utf8_bytes(r["static"], 320)
            static_total += _utf8_len(r["static"])
        else:
            if symbol_query:
                need = MAX_OUTPUT_BYTES
            else:
                hdr = f"=== {r['norm']} ({r['line_cnt']} lines, {len(r['syms'])} symbols) ==="
                need = _utf8_len(hdr) + 1 + (sum(_utf8_len(s[1]) + 1 for s in r["syms"]) if r["syms"] else 32)
            dyn_indices.append(i)
            dyn_needs.append(need)

    avail = max(0, MAX_OUTPUT_BYTES - sep_bytes - trunc_bytes - static_total - 24)
    dyn_budgets = _compute_water_fill_budgets(dyn_needs, avail)

    rendered: list[str] = [""] * len(records)
    for i, r in enumerate(records):
        if "static" in r:
            rendered[i] = r["static"]
    for pos, r_idx in enumerate(dyn_indices):
        if symbol_query:
            rendered[r_idx] = _render_outline_symbol_drilldown(records[r_idx], symbol_query, dyn_budgets[pos])
        else:
            rendered[r_idx] = _render_outline_file_with_budget(records[r_idx], dyn_budgets[pos], page=page)

    if ok_count > 0:
        update_fast_io_stats(plugin_data, outlineCalls=1, totalCalls=1, filesScanned=ok_count)
    return _enforce_hard_cap("\n\n".join(rendered) + trunc_note, MAX_OUTPUT_BYTES), (ok_count == 0)


# --- MCP Tool Schemas & Stdio JSON-RPC 2.0 Loop ---

_READONLY_ANNOTATIONS = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "openWorldHint": False,
}

MCP_TOOLS = [
    {
        "name": "fast_io_grep",
        "description": "Multi-query code search (pattern or queries<=15, skips .gitignore/binary; auto-uses ripgrep).",
        "annotations": dict(_READONLY_ANNOTATIONS),
        "inputSchema": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string"},
                "queries": {"type": "array", "items": {"type": "string"}},
                "paths": {"type": "array", "items": {"type": "string"}, "description": "abs paths"},
                "output_mode": {"type": "string", "enum": ["matches", "files_only", "count"]},
                "include_glob": {"type": "string", "description": "'*.py' or 'src/**/*.py'"},
                "exclude_dirs": {"type": "array", "items": {"type": "string"}},
                "is_regex": {"type": "boolean", "default": True, "description": "false for literal ()[]{}"},
                "case_sensitive": {"type": "boolean", "default": True},
                "context_lines": {"type": "integer"},
                "max_matches": {"type": "integer"},
            },
            "required": ["paths"],
        },
    },
    {
        "name": "fast_io_glob_tree",
        "description": "Dir tree or glob file search (.gitignore-aware).",
        "annotations": dict(_READONLY_ANNOTATIONS),
        "inputSchema": {
            "type": "object",
            "properties": {
                "root_path": {"type": "string", "description": "abs dir"},
                "pattern": {"type": "string", "description": "glob e.g. '*.cs'"},
                "max_depth": {"type": "integer"},
                "max_entries": {"type": "integer"},
            },
            "required": ["root_path"],
        },
    },
    {
        "name": "fast_io_outline",
        "description": "Outlines [Lstart-Lend] for <=30 files (py/ts/js/cs/go/rs/md/html/css/json/yaml/vue); supports page & symbol drilldown.",
        "annotations": dict(_READONLY_ANNOTATIONS),
        "inputSchema": {
            "type": "object",
            "properties": {
                "paths": {"type": "array", "items": {"type": "string"}, "description": "abs paths<=30"},
                "page": {"type": "integer", "default": 1, "description": "1-based page for large files"},
                "symbol": {"type": "string", "description": "symbol name to inspect body"},
            },
            "required": ["paths"],
        },
    },
]


def _dispatch_rpc_request(msg: dict, plugin_data: str | None = None) -> dict | None:
    if "id" not in msg or msg["id"] is None:
        return None
    req_id = msg["id"]
    method = str(msg.get("method") or "")
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": str(params.get("protocolVersion") or "2024-11-05"),
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": MCP_TOOLS}}
    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": []}}
    if method == "prompts/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"prompts": []}}

    if method == "tools/call":
        tname = str(params.get("name") or "").strip()
        targs = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        handlers = {
            "fast_io_grep": handle_grep,
            "fast_io_glob_tree": handle_glob_tree,
            "fast_io_outline": handle_outline,
        }
        fn = handlers.get(tname)
        if fn is None:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": f"Unknown tool: {tname}"}}
        try:
            text_out, is_err = fn(targs, plugin_data)
        except Exception as exc:
            text_out, is_err = f"[fast_io_mcp 内部错误] {type(exc).__name__}: {exc}", True
        text_out = _enforce_hard_cap(text_out, MAX_OUTPUT_BYTES)
        return {"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": text_out}], "isError": bool(is_err)}}

    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}


class _FatalFrameError(Exception):
    pass


def _read_exact(stream, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = stream.read(n - len(buf))
        if not chunk:
            break
        buf.extend(chunk)
    return bytes(buf)


def _drain_exact(stream, n: int) -> bool:
    rem = n
    while rem > 0:
        chunk = stream.read(min(rem, 65536))
        if not chunk:
            return False
        rem -= len(chunk)
    return True


def read_stdio_frame(stream):
    while True:
        line = stream.readline(MAX_STDIO_FRAME_BYTES + 1)
        if not line:
            return None, "jsonl"
        if len(line) > MAX_STDIO_FRAME_BYTES and not line.endswith(b"\n"):
            while True:
                extra = stream.readline(65536)
                if not extra or extra.endswith(b"\n"):
                    break
            raise ValueError(f"JSONL frame exceeds {MAX_STDIO_FRAME_BYTES} byte limit")
        stripped = line.strip()
        if not stripped:
            continue
        first = stripped[:1]
        if first in (b"{", b"["):
            return json.loads(stripped.decode("utf-8", errors="replace")), "jsonl"
        if first in (b"C", b"c") and stripped.lower().startswith(b"content-length:"):
            raw_len = stripped.split(b":", 1)[1].strip()
            try:
                content_len = int(raw_len)
            except ValueError as exc:
                while True:
                    hline = stream.readline(8192)
                    if not hline or hline in (b"\r\n", b"\n"):
                        break
                raise _FatalFrameError(f"Malformed Content-Length header: {raw_len!r}") from exc
            while True:
                hline = stream.readline(8192)
                if not hline or hline in (b"\r\n", b"\n"):
                    break
            if content_len <= 0:
                raise _FatalFrameError(f"Invalid Content-Length: {content_len}")
            if content_len > MAX_STDIO_FRAME_BYTES:
                if content_len <= MAX_STDIO_FRAME_BYTES * 4 and _drain_exact(stream, content_len):
                    raise ValueError(f"Content-Length {content_len} exceeds {MAX_STDIO_FRAME_BYTES} byte limit (drained)")
                raise _FatalFrameError(f"Content-Length {content_len} exceeds safe drain limit")
            body = _read_exact(stream, content_len)
            return (json.loads(body.decode("utf-8", errors="replace")), "content-length") if len(body) == content_len else (None, "content-length")


def write_stdio_frame(stream, payload, mode: str) -> None:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8", errors="replace")
    stream.write((f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii") + raw) if mode == "content-length" else (raw + b"\n"))
    stream.flush()


def serve_stdio() -> None:
    global _DEFER_STATS
    _DEFER_STATS = True
    stdin, stdout, last_mode = sys.stdin.buffer, sys.stdout.buffer, "jsonl"
    try:
        while True:
            parsed = None
            try:
                parsed, mode = read_stdio_frame(stdin)
                if parsed is None:
                    break
                last_mode = mode
                if isinstance(parsed, dict):
                    resp = _dispatch_rpc_request(parsed)
                    if resp is not None:
                        write_stdio_frame(stdout, resp, mode)
                elif isinstance(parsed, list):
                    resps = [r for item in parsed if isinstance(item, dict) for r in (_dispatch_rpc_request(item),) if r is not None]
                    if resps:
                        write_stdio_frame(stdout, resps, mode)
                flush_pending_stats(force=False)
            except (BrokenPipeError, EOFError, KeyboardInterrupt, _FatalFrameError) as exc:
                if isinstance(exc, _FatalFrameError):
                    try:
                        sys.stderr.write(f"[fast_io_mcp] fatal frame error: {exc}\n")
                        sys.stderr.flush()
                    except Exception:
                        pass
                break
            except json.JSONDecodeError as exc:
                try:
                    write_stdio_frame(stdout, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}}, last_mode)
                except Exception:
                    break
            except Exception as exc:
                try:
                    req_id = parsed.get("id") if isinstance(parsed, dict) else None
                    write_stdio_frame(
                        stdout,
                        {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32603, "message": f"Internal error: {exc}"}},
                        last_mode,
                    )
                except Exception:
                    try:
                        sys.stderr.write(f"[fast_io_mcp] frame error: {exc}\n")
                        sys.stderr.flush()
                    except Exception:
                        pass
    finally:
        _DEFER_STATS = False
        flush_pending_stats(force=True)


# --- Lightweight Local CLI Mode (always enabled for subagents & /swarm workers) ---

_CLI_TOOL_MAP = {
    "grep": handle_grep,
    "search": handle_grep,
    "fast_io_grep": handle_grep,
    "glob_tree": handle_glob_tree,
    "glob": handle_glob_tree,
    "tree": handle_glob_tree,
    "fast_io_glob_tree": handle_glob_tree,
    "outline": handle_outline,
    "fast_io_outline": handle_outline,
}


def _parse_cli_args(tool_key: str, rest: list[str]) -> tuple[dict | None, str]:
    if len(rest) == 1 and rest[0] == "-":
        raw = sys.stdin.buffer.read(MAX_STDIO_FRAME_BYTES).decode("utf-8", errors="replace").strip()
        try:
            obj = json.loads(raw) if raw else {}
        except json.JSONDecodeError as exc:
            return None, f"JSON 解析错误 (stdin): {exc}"
        return (obj, "") if isinstance(obj, dict) else (None, "stdin JSON 必须为对象")

    if len(rest) == 1 and rest[0].startswith("{") and rest[0].rstrip().endswith("}") and not os.path.exists(rest[0]):
        try:
            obj = json.loads(rest[0])
        except json.JSONDecodeError as exc:
            return None, f"JSON 解析错误: {exc}"
        return (obj, "") if isinstance(obj, dict) else (None, "JSON 参数必须为对象")

    args: dict = {}
    pos: list[str] = []
    paths: list[str] = []
    queries: list[str] = []
    excl: list[str] = []
    i = 0
    while i < len(rest):
        tok = rest[i]
        if tok == "--":
            pos.extend(rest[i + 1 :])
            break
        if tok == "--json" and i + 1 < len(rest):
            try:
                obj = json.loads(rest[i + 1])
            except json.JSONDecodeError as exc:
                return None, f"JSON 解析错误: {exc}"
            if not isinstance(obj, dict):
                return None, "--json 参数必须为对象"
            args.update(obj)
            i += 2
        elif tok in ("-p", "--path", "--paths") and i + 1 < len(rest):
            paths.append(rest[i + 1])
            i += 2
        elif tok in ("-r", "--root", "--root-path") and i + 1 < len(rest):
            args["root_path"] = rest[i + 1]
            i += 2
        elif tok in ("-e", "--pattern") and i + 1 < len(rest):
            args["pattern"] = rest[i + 1]
            i += 2
        elif tok in ("-q", "--query") and i + 1 < len(rest):
            queries.append(rest[i + 1])
            i += 2
        elif tok in ("--mode", "--output-mode") and i + 1 < len(rest):
            args["output_mode"] = rest[i + 1]
            i += 2
        elif tok in ("--glob", "--include-glob") and i + 1 < len(rest):
            args["include_glob"] = rest[i + 1]
            i += 2
        elif tok in ("--exclude-dir", "--exclude") and i + 1 < len(rest):
            excl.append(rest[i + 1])
            i += 2
        elif tok in ("-C", "--context-lines") and i + 1 < len(rest):
            args["context_lines"] = int(rest[i + 1])
            i += 2
        elif tok == "--max-depth" and i + 1 < len(rest):
            args["max_depth"] = int(rest[i + 1])
            i += 2
        elif tok == "--max-entries" and i + 1 < len(rest):
            args["max_entries"] = int(rest[i + 1])
            i += 2
        elif tok == "--max-matches" and i + 1 < len(rest):
            args["max_matches"] = int(rest[i + 1])
            i += 2
        elif tok == "--page" and i + 1 < len(rest):
            args["page"] = int(rest[i + 1])
            i += 2
        elif tok in ("-s", "--symbol") and i + 1 < len(rest):
            args["symbol"] = rest[i + 1]
            i += 2
        elif tok in ("--no-regex", "--fixed", "--literal", "-F"):
            args["is_regex"] = False
            i += 1
        elif tok in ("-i", "--ignore-case"):
            args["case_sensitive"] = False
            i += 1
        else:
            pos.append(tok)
            i += 1

    if queries:
        args["queries"] = queries
    if excl:
        args["exclude_dirs"] = excl

    fn = _CLI_TOOL_MAP.get(tool_key)
    if fn is handle_grep:
        if "pattern" not in args and "queries" not in args and pos:
            args["pattern"] = pos.pop(0)
        all_p = paths + pos
        if all_p:
            args.setdefault("paths", all_p)
    elif fn is handle_glob_tree:
        if "root_path" not in args and pos:
            args["root_path"] = pos.pop(0)
        if "pattern" not in args and pos:
            args["pattern"] = pos.pop(0)
    else:
        all_p = paths + pos
        if all_p:
            args.setdefault("paths", all_p)
    return args, ""


def run_cli(argv: list[str]) -> int:
    usage = (
        f"Flow Pilot Fast I/O CLI v{SERVER_VERSION}\n"
        "Usage: fast_io_mcp.py --cli <grep|glob_tree|outline> [JSON | flags & args]\n"
        "Examples:\n"
        "  fast_io_mcp.py --cli outline a.py --page 2\n"
        "  fast_io_mcp.py --cli outline a.py --symbol MyClass\n"
        "  fast_io_mcp.py --cli grep --literal 'foo(bar)' C:/repo\n"
        "  fast_io_mcp.py --cli grep -q foo -q bar --mode count C:/repo\n"
        "  fast_io_mcp.py --cli glob_tree C:/repo '*.py' --max-depth 4\n"
    )
    if not argv or argv[0] in ("-h", "--help"):
        sys.stdout.buffer.write(usage.encode("utf-8"))
        sys.stdout.buffer.flush()
        return 0

    tool_key = argv[0].strip().lower()
    fn = _CLI_TOOL_MAP.get(tool_key)
    if fn is None:
        sys.stderr.buffer.write(f"Unknown CLI tool: {argv[0]}\n{usage}".encode("utf-8"))
        sys.stderr.buffer.flush()
        return 2

    try:
        targs, err = _parse_cli_args(tool_key, argv[1:])
    except ValueError as exc:
        targs, err = None, f"参数数值格式错误: {exc}"
    if err or targs is None:
        sys.stderr.buffer.write((err + "\n").encode("utf-8"))
        sys.stderr.buffer.flush()
        return 2

    text_out, is_err = fn(targs)
    flush_pending_stats(force=True)
    text_out = _enforce_hard_cap(text_out, MAX_OUTPUT_BYTES)
    out_stream = sys.stderr.buffer if is_err else sys.stdout.buffer
    out_stream.write((text_out + "\n").encode("utf-8", errors="replace"))
    out_stream.flush()
    return 1 if is_err else 0


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "--_worker-grep":
        sys.exit(_run_worker_grep_main())
    if len(sys.argv) >= 2 and sys.argv[1] in ("--cli", "cli"):
        sys.exit(run_cli(sys.argv[2:]))
    serve_stdio()
