#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Win32 process/mutex helper and multi-window PeerNodeCoordinator bus."""

from __future__ import annotations

import http.client
import json
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Optional

from .proto_utils import stat_mtime_ns, write_json_atomic
from .tunables import TUNABLES
from .views import finalize_tasks_and_summary

HUD_MUTEX_NAME = "Local\\AgyFlowPilot_DesktopHud_SingleInstance_v2"


class Win32Helper:
    SYNCHRONIZE = 0x00100000
    PROCESS_QUERY_LIMITED_INFORMATION = 0x00001000
    WAIT_OBJECT_0 = 0x00000000
    WAIT_FAILED = 0xFFFFFFFF
    STILL_ACTIVE = 259
    ERROR_ACCESS_DENIED = 5

    def __init__(self) -> None:
        self.available = False
        self.ctypes: Any = None
        self.wintypes: Any = None
        self.kernel32: Any = None
        self.filetime_cls: Any = None
        if os.name != "nt":
            return
        try:
            import ctypes
            from ctypes import wintypes

            class _FILETIME(ctypes.Structure):
                _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            k32.WaitForSingleObject.restype = wintypes.DWORD
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            k32.CloseHandle.restype = wintypes.BOOL
            k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            k32.GetExitCodeProcess.restype = wintypes.BOOL
            k32.GetProcessTimes.argtypes = [
                wintypes.HANDLE,
                ctypes.POINTER(_FILETIME),
                ctypes.POINTER(_FILETIME),
                ctypes.POINTER(_FILETIME),
                ctypes.POINTER(_FILETIME),
            ]
            k32.GetProcessTimes.restype = wintypes.BOOL
            k32.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
            k32.OpenMutexW.restype = wintypes.HANDLE
            self.ctypes, self.wintypes, self.kernel32, self.filetime_cls = ctypes, wintypes, k32, _FILETIME
            self.available = True
        except Exception:
            self.available = False

    def is_mutex_held(self, mutex_name: str = HUD_MUTEX_NAME) -> bool:
        if not self.available or self.kernel32 is None or self.ctypes is None:
            return False
        h = self.kernel32.OpenMutexW(self.SYNCHRONIZE, False, mutex_name)
        if h:
            self.kernel32.CloseHandle(h)
            return True
        return int(self.ctypes.get_last_error()) == self.ERROR_ACCESS_DENIED

    def _read_ctime_handle(self, h: Any) -> Optional[int]:
        if self.filetime_cls is None:
            return None
        ct, et, kt, ut = self.filetime_cls(), self.filetime_cls(), self.filetime_cls(), self.filetime_cls()
        if self.kernel32.GetProcessTimes(
            h, self.ctypes.byref(ct), self.ctypes.byref(et), self.ctypes.byref(kt), self.ctypes.byref(ut)
        ):
            return (int(ct.dwHighDateTime) << 32) | int(ct.dwLowDateTime)
        return None

    def get_process_creation_time(self, pid: int) -> Optional[int]:
        if not self.available or pid <= 0:
            return None
        h = self.kernel32.OpenProcess(self.SYNCHRONIZE | self.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            return None
        try:
            return None if self.kernel32.WaitForSingleObject(h, 0) == self.WAIT_OBJECT_0 else self._read_ctime_handle(h)
        finally:
            self.kernel32.CloseHandle(h)

    def is_pid_alive(self, pid: int, expected_ctime: Optional[int] = None) -> bool:
        if pid <= 0:
            return False
        if not self.available:
            try:
                os.kill(pid, 0)
                return True
            except OSError:
                return False

        h = self.kernel32.OpenProcess(self.SYNCHRONIZE | self.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            if int(self.ctypes.get_last_error()) != self.ERROR_ACCESS_DENIED:
                return False
            hq = self.kernel32.OpenProcess(self.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not hq:
                return int(self.ctypes.get_last_error()) == self.ERROR_ACCESS_DENIED
            try:
                code = self.wintypes.DWORD(0)
                return (
                    (int(code.value) == self.STILL_ACTIVE)
                    if self.kernel32.GetExitCodeProcess(hq, self.ctypes.byref(code))
                    else True
                )
            finally:
                self.kernel32.CloseHandle(hq)

        try:
            wait_rc = self.kernel32.WaitForSingleObject(h, 0)
            if wait_rc == self.WAIT_OBJECT_0:
                return False
            if wait_rc == self.WAIT_FAILED:
                code = self.wintypes.DWORD(0)
                if self.kernel32.GetExitCodeProcess(h, self.ctypes.byref(code)) and int(code.value) != self.STILL_ACTIVE:
                    return False
            if (
                expected_ctime is not None
                and (cur_ctime := self._read_ctime_handle(h)) is not None
                and cur_ctime != expected_ctime
            ):
                return False
            return True
        finally:
            self.kernel32.CloseHandle(h)


WIN32 = Win32Helper()


class PeerNodeCoordinator:
    """Maintains <PLUGIN_DATA>/nodes/<lsInstanceId>.json with dir_mtime_ns gating and parallel peer aggregation."""

    HEARTBEAT_INTERVAL_SEC = 15.0
    SINGLE_WINDOW_HEARTBEAT_INTERVAL_SEC = 35.0
    NODE_ALIVE_TTL_SEC = 45.0
    STALE_CLEANUP_TTL_SEC = 50.0
    HARD_STALE_UNLINK_TTL_SEC = 180.0

    _BUCKET_MERGE_RANK: dict[str, int] = {
        "IDLE": 0,
        "RECENT": 1,
        "RUNNING": 2,
        "ALERT": 2,
    }

    def __init__(self, engine: Any, bound_port: int) -> None:
        self.engine = engine
        self.sidecar_addr = f"127.0.0.1:{bound_port}"
        self.ls_instance_id = engine.ls_instance_id
        self.pid, self.ppid = os.getpid(), os.getppid()
        self.ctime = WIN32.get_process_creation_time(self.pid)
        self.peer_token = secrets.token_hex(24)
        self.node_file = engine.nodes_dir / f"{self.ls_instance_id}.json"

        self._lock = threading.Lock()
        self._owns_hud = False
        self._stop_event = threading.Event()
        self._self_node: dict[str, Any] = self._make_self_payload(False, time.time())
        self._remote_peers: list[dict[str, Any]] = []
        self._nodes_dir_mtime_ns = -1
        self._last_scandir_at = self._peers_verified_at = 0.0
        self._cluster_rev = 0
        self._last_cluster_calm_fp: Any = None
        self._thread: Optional[threading.Thread] = None

    def _make_self_payload(self, owns_hud: bool, now: float) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "lsInstanceId": self.ls_instance_id,
            "pid": self.pid,
            "ppid": self.ppid,
            "sidecarAddr": self.sidecar_addr,
            "lsAddr": self.engine.ls_address,
            "ownsHud": owns_hud,
            "peerToken": self.peer_token,
            "updatedAt": round(now, 3),
        }
        if self.ctime is not None:
            payload["ctime"] = int(self.ctime)
        return payload

    def start(self) -> None:
        self.write_heartbeat(owns_hud=False, cleanup_stale=True, force_scan=True)
        self._thread = threading.Thread(target=self._heartbeat_loop, name="flow-pilot-node-reg", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        try:
            self.node_file.unlink(missing_ok=True)
        except OSError:
            pass

    def set_owns_hud(self, owns: bool) -> None:
        with self._lock:
            if self._owns_hud == owns:
                return
            self._owns_hud = owns
        self.write_heartbeat(owns_hud=owns)

    def write_heartbeat(
        self, owns_hud: Optional[bool] = None, cleanup_stale: bool = False, force_scan: bool = False
    ) -> None:
        now = time.time()
        dir_str = str(self.engine.nodes_dir)
        pre_dir_ns = stat_mtime_ns(dir_str)
        with self._lock:
            if owns_hud is not None:
                self._owns_hud = owns_hud
            payload = self._make_self_payload(self._owns_hud, now)
            self._self_node = payload
            can_skip_scan = (
                not force_scan
                and not cleanup_stale
                and not self._remote_peers
                and pre_dir_ns > 0
                and pre_dir_ns == self._nodes_dir_mtime_ns
            )
        write_json_atomic(self.node_file, payload)
        if can_skip_scan:
            post_dir_ns = stat_mtime_ns(dir_str)
            with self._lock:
                self._nodes_dir_mtime_ns = post_dir_ns
                self._last_scandir_at = self._peers_verified_at = now
            return
        self._scan_remote_nodes_if_needed(
            force=bool(force_scan or (pre_dir_ns != self._nodes_dir_mtime_ns)),
            now=now,
            cleanup_stale=cleanup_stale,
        )

    def _heartbeat_loop(self) -> None:
        while True:
            with self._lock:
                interval = (
                    self.HEARTBEAT_INTERVAL_SEC if self._remote_peers else self.SINGLE_WINDOW_HEARTBEAT_INTERVAL_SEC
                )
            if self._stop_event.wait(interval):
                break
            try:
                self.write_heartbeat(cleanup_stale=True)
            except Exception:
                pass

    def _scan_remote_nodes_if_needed(
        self, force: bool = False, now: Optional[float] = None, cleanup_stale: bool = False
    ) -> list[dict[str, Any]]:
        t_now = time.time() if now is None else now
        dir_str = str(self.engine.nodes_dir)
        dir_ns = stat_mtime_ns(dir_str)
        if dir_ns <= 0:
            with self._lock:
                self._remote_peers = []
                self._nodes_dir_mtime_ns = 0
                self._last_scandir_at = self._peers_verified_at = t_now
            return []

        with self._lock:
            if (
                not force
                and not cleanup_stale
                and dir_ns == self._nodes_dir_mtime_ns
                and (t_now - self._last_scandir_at) >= 0.05
            ):
                if not self._remote_peers:
                    return []
                if (t_now - self._peers_verified_at) < 2.0:
                    return list(self._remote_peers)

        self_name = self.node_file.name
        peer_entries: list[str] = []
        try:
            with os.scandir(dir_str) as it:
                for e in it:
                    if e.name != self_name and e.name.endswith(".json") and not e.name.startswith("."):
                        peer_entries.append(e.path)
        except OSError:
            peer_entries = []

        remotes: list[dict[str, Any]] = []
        seen_ids: set[str] = {self.ls_instance_id}
        for fpath in peer_entries:
            p_obj = Path(fpath)
            try:
                raw = json.loads(p_obj.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    if cleanup_stale and (t_now - p_obj.stat().st_mtime) > self.HARD_STALE_UNLINK_TTL_SEC:
                        p_obj.unlink(missing_ok=True)
                    continue
                nid = str(raw.get("lsInstanceId") or "").strip()
                p_pid = int(raw.get("pid") or 0)
                raw_ctime = raw.get("ctime")
                p_ctime = (
                    int(raw_ctime)
                    if isinstance(raw_ctime, int) and not isinstance(raw_ctime, bool) and raw_ctime > 0
                    else None
                )
                addr = str(raw.get("sidecarAddr") or "").strip()
                upd = float(raw.get("updatedAt") or 0.0)
                age = t_now - upd
                pid_alive = WIN32.is_pid_alive(p_pid, expected_ctime=p_ctime)
                if cleanup_stale and (
                    (age > self.STALE_CLEANUP_TTL_SEC and not pid_alive) or age > self.HARD_STALE_UNLINK_TTL_SEC
                ):
                    p_obj.unlink(missing_ok=True)
                    continue
                if not nid or not addr or nid in seen_ids or addr == self.sidecar_addr:
                    continue
                if age <= self.NODE_ALIVE_TTL_SEC and pid_alive:
                    seen_ids.add(nid)
                    remotes.append(raw)
            except Exception:
                if cleanup_stale:
                    try:
                        if (t_now - p_obj.stat().st_mtime) > self.HARD_STALE_UNLINK_TTL_SEC:
                            p_obj.unlink(missing_ok=True)
                    except OSError:
                        pass
                continue

        post_ns = stat_mtime_ns(dir_str)
        with self._lock:
            prev_had = bool(self._remote_peers)
            if post_ns != self._nodes_dir_mtime_ns:
                self._nodes_dir_mtime_ns = post_ns
                self._last_scandir_at = t_now
            self._remote_peers = remotes
            self._peers_verified_at = t_now
        if bool(remotes) != prev_had:
            self.engine.bump_rev()
        return list(remotes)

    def has_remote_peers(self) -> bool:
        return bool(self._scan_remote_nodes_if_needed(force=False))

    def list_alive_nodes(self, include_self: bool = False, force: bool = False) -> list[dict[str, Any]]:
        remotes = self._scan_remote_nodes_if_needed(force=force)
        if not include_self:
            return remotes
        with self._lock:
            return [dict(self._self_node), *remotes]

    def is_election_leader(self) -> bool:
        nodes = self.list_alive_nodes(include_self=True, force=True)
        if len(nodes) <= 1:
            return True
        nodes.sort(key=lambda n: (int(n.get("pid") or 999999999), str(n.get("lsInstanceId") or "")))
        return (int(nodes[0].get("pid") or 0), str(nodes[0].get("lsInstanceId") or "")) == (
            self.pid,
            self.ls_instance_id,
        )

    def request_peer(
        self,
        peer: dict[str, Any],
        method: str,
        path: str,
        body: Optional[dict[str, Any]] = None,
        timeout: float = 0.65,
    ) -> Optional[dict[str, Any]]:
        addr, tok = str(peer.get("sidecarAddr") or "").strip(), str(peer.get("peerToken") or "").strip()
        if not addr or addr == self.sidecar_addr:
            return None
        if ":" in addr:
            host, port_s = addr.rsplit(":", 1)
            try:
                port = int(port_s)
            except ValueError:
                return None
        else:
            host, port = addr, 80
        host = host.strip("[]")
        data = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8") if body is not None else None
        headers = {"Accept": "application/json", "X-Peer-Token": tok, "Connection": "close"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        conn: Optional[http.client.HTTPConnection] = None
        try:
            conn = http.client.HTTPConnection(host, port, timeout=timeout)
            conn.request(method.upper(), path, body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            if resp.status >= 400:
                return None
            parsed = json.loads(raw.decode("utf-8", errors="replace")) if raw else {}
            return parsed if isinstance(parsed, dict) else None
        except Exception:
            return None
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    def _fetch_peers_parallel(
        self, peers: list[dict[str, Any]], path: str, timeout: float = 1.2
    ) -> list[Optional[dict[str, Any]]]:
        results: list[Optional[dict[str, Any]]] = [None] * len(peers)
        threads: list[threading.Thread] = []

        def _worker(idx: int, peer_obj: dict[str, Any]) -> None:
            try:
                results[idx] = self.request_peer(peer_obj, "GET", path, None, timeout=timeout)
            except Exception:
                results[idx] = None

        for idx, peer_obj in enumerate(peers):
            t = threading.Thread(target=_worker, args=(idx, peer_obj), name="pilot-peer-req", daemon=True)
            threads.append(t)
            t.start()

        deadline = time.monotonic() + timeout + 0.15
        for t in threads:
            rem = deadline - time.monotonic()
            if rem > 0.0:
                t.join(timeout=rem)
        return results

    @classmethod
    def _task_merge_priority(cls, task: dict[str, Any]) -> tuple[int, int, int, float]:
        bucket_rank = cls._BUCKET_MERGE_RANK.get(str(task.get("bucket") or "").upper(), 0)
        hb = task.get("heartbeat")
        try:
            hb_step = int(hb.get("stepIndex") or 0) if isinstance(hb, dict) else 0
        except (ValueError, TypeError):
            hb_step = 0
        raw_step = task.get("stepCount")
        try:
            step_cnt = int(raw_step) if raw_step is not None else hb_step
        except (ValueError, TypeError):
            step_cnt = hb_step
        step_cnt = max(step_cnt, hb_step)
        stream_connected = 1 if task.get("streamConnected") else 0
        try:
            last_mod = float(task.get("lastModifiedAt") or 0.0)
        except (ValueError, TypeError):
            last_mod = 0.0
        return (bucket_rank, step_cnt, stream_connected, last_mod)

    def aggregate_all_tasks(self, hint_conversation_id: str = "") -> dict[str, Any]:
        local_payload = self.engine.get_local_tasks_payload(hint_conversation_id=hint_conversation_id)
        remote_peers = self.list_alive_nodes(include_self=False, force=False)
        if not remote_peers:
            return local_payload

        peer_results = self._fetch_peers_parallel(remote_peers, "/api/node-tasks", timeout=1.2)
        by_cid: dict[str, dict[str, Any]] = {
            str(t["conversationId"]): t
            for t in (local_payload.get("tasks") or [])
            if isinstance(t, dict) and t.get("conversationId")
        }
        peer_revs: list[int] = [int(local_payload.get("rev") or 0)]
        local_sh = local_payload.get("schemaHealth") if isinstance(local_payload.get("schemaHealth"), dict) else {}
        merged_warnings: list[str] = list(local_sh.get("warnings") or [])
        merged_warn_set: set[str] = set(merged_warnings)
        merged_degraded = bool(local_sh.get("degraded"))

        for peer_res in peer_results:
            if not isinstance(peer_res, dict) or not peer_res.get("ok"):
                continue
            peer_revs.append(int(peer_res.get("rev") or 0))
            if isinstance(psh := peer_res.get("schemaHealth"), dict):
                if psh.get("degraded"):
                    merged_degraded = True
                for pw in psh.get("warnings") or []:
                    if isinstance(pw, str) and pw and pw not in merged_warn_set and len(merged_warnings) < 32:
                        merged_warn_set.add(pw)
                        merged_warnings.append(pw)
            for pt in peer_res.get("tasks") or []:
                if (
                    not isinstance(pt, dict)
                    or not (cid := str(pt.get("conversationId") or ""))
                    or self.engine.is_cid_known_removed(cid)
                ):
                    continue
                if (existing := by_cid.get(cid)) is None:
                    by_cid[cid] = pt
                elif self._task_merge_priority(pt) > self._task_merge_priority(existing):
                    by_cid[cid] = pt

        merged_tasks = list(by_cid.values())
        local_hud = (local_payload.get("config") or {}).get("hud") or {}
        pinned_set = set(local_hud.get("pinnedIds") or [])
        hidden_set = set(local_hud.get("hiddenIds") or []) - pinned_set
        clear_before = float(local_hud.get("clearIdleBeforeTs") or 0.0)
        now_merge = float(local_payload.get("timestamp") or time.time())
        extra_hidden = 0
        filtered_tasks: list[dict[str, Any]] = []
        for mt in merged_tasks:
            mcid = str(mt.get("conversationId") or "")
            mbucket = str(mt.get("bucket") or "").upper()
            if mbucket in ("RUNNING", "ALERT") or bool(mt.get("isPinned")) or mcid in pinned_set:
                filtered_tasks.append(mt)
                continue
            if mbucket == "IDLE":
                m_mod = float(mt.get("lastModifiedAt") or 0.0)
                if m_mod > 0.0 and (now_merge - m_mod) > TUNABLES.IDLE_RECENT_WINDOW_SEC:
                    continue
                if mcid in hidden_set or (clear_before > 0.0 and (m_mod <= 0.0 or m_mod <= clear_before)):
                    extra_hidden += 1
                    continue
            elif mcid in hidden_set:
                extra_hidden += 1
                continue
            filtered_tasks.append(mt)
        merged_tasks = filtered_tasks
        summary_block = finalize_tasks_and_summary(merged_tasks)
        local_hidden_cnt = int((local_payload.get("summary") or {}).get("hiddenCount") or 0)
        peer_hidden_cnt = max(
            [local_hidden_cnt + extra_hidden]
            + [
                int((p.get("summary") or {}).get("hiddenCount") or 0)
                for p in peer_results
                if isinstance(p, dict) and p.get("ok")
            ]
        )
        summary_block["hiddenCount"] = peer_hidden_cnt
        local_payload["tasks"] = merged_tasks
        local_payload["summary"] = summary_block
        local_payload["schemaHealth"] = {
            "degraded": merged_degraded,
            "warnings": merged_warnings,
            "jetboxActive": bool(local_sh.get("jetboxActive")),
        }

        cluster_fp = (
            tuple(peer_revs),
            summary_block["runningCount"],
            summary_block["alertCount"],
            summary_block["waitingApprovalCount"],
            summary_block["totalLiveTps"],
            bool(summary_block["anyWaitingTtft"]),
            bool(summary_block.get("anyGenerating")),
            tuple(
                (
                    t.get("taskKey"),
                    t.get("bucket"),
                    t.get("status"),
                    t.get("effectiveLiveTps", 0.0),
                    (t.get("heartbeat") or {}).get("state"),
                    bool((t.get("heartbeat") or {}).get("isStalled")),
                    bool((t.get("heartbeat") or {}).get("isWaitingApproval")),
                    bool((t.get("heartbeat") or {}).get("nativeRetry")),
                    (t.get("heartbeat") or {}).get("runningStepIndex"),
                )
                for t in merged_tasks
            ),
        )
        with self._lock:
            base_rev = max(self._cluster_rev, int(local_payload.get("rev") or 1))
            if cluster_fp != self._last_cluster_calm_fp or self._cluster_rev <= 0:
                self._last_cluster_calm_fp, self._cluster_rev = cluster_fp, base_rev + 1
            local_payload["rev"] = self._cluster_rev
        return local_payload

    def route_post_to_owner(
        self, target_ls_id: str, cid: str, route: str, body: dict[str, Any]
    ) -> Optional[dict[str, Any]]:
        if not (remote_peers := self.list_alive_nodes(include_self=False, force=False)):
            return None
        if target_ls_id and target_ls_id != self.ls_instance_id:
            for p in remote_peers:
                if (
                    str(p.get("lsInstanceId") or "") == target_ls_id
                    and (res := self.request_peer(p, "POST", f"{route}?localOnly=1", body, timeout=4.5)) is not None
                ):
                    return res
        if cid and not self.engine.owns_conversation(cid):
            for p in remote_peers:
                if isinstance(
                    res := self.request_peer(p, "POST", f"{route}?localOnly=1", body, timeout=4.5), dict
                ) and (res.get("ok") or res.get("error") == "already_running"):
                    return res
        return None
