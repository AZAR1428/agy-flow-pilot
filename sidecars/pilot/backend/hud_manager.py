#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Desktop WebView2 HUD supervisor with singleton mutex election and clean lifecycle logging."""

from __future__ import annotations

import datetime
import json
import os
import secrets
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional

from .peer_bus import HUD_MUTEX_NAME, WIN32, PeerNodeCoordinator
from .tunables import DEFAULT_HUD_CONFIG

CREATE_NO_WINDOW = 0x08000000


class DesktopHudManager:
    """Supervises FlowPilotHost.exe with singleton mutex election, clean pipe release & rev notifications."""

    HUD_LOG_MAX_BYTES = 256 * 1024
    HUD_LOG_TRIM_BYTES = 128 * 1024

    def __init__(
        self,
        engine: Any,
        peer_coord: PeerNodeCoordinator,
        bound_port: int,
        pilot_dir: Path,
    ) -> None:
        self.engine = engine
        self.peer_coord = peer_coord
        self.bound_port = bound_port
        self.pilot_dir = pilot_dir
        self.hud_token = secrets.token_hex(24)
        self.disable_spawn = os.environ.get("FLOW_PILOT_DISABLE_HUD_SPAWN", "").strip() == "1"

        self._lock = threading.RLock()
        self._log_lock = threading.Lock()
        self._hud_log_path = self.engine.plugin_data_dir / "hud_lifecycle.log"
        self._wake_event = threading.Event()
        self._stop_event = threading.Event()
        self._proc: Optional[subprocess.Popen[bytes]] = None
        self._host_kind = "none"
        self._last_spawn_at = self._next_retry_at = 0.0
        self._last_exit_code: Optional[int] = None
        self._crash_count = 0
        self._last_reported_running: Optional[bool] = None
        self._last_enabled: Optional[bool] = None
        self._logged_disable_spawn = False
        self._unexpected_exit_block_pending = False
        self._thread: Optional[threading.Thread] = None

    @staticmethod
    def _format_log_value(val: Any) -> str:
        if val is None:
            return "none"
        if isinstance(val, bool):
            return "true" if val else "false"
        if isinstance(val, float):
            return f"{val:.3f}".rstrip("0").rstrip(".") or "0"
        s = str(val).replace("\r", " ").replace("\n", " ").strip()
        if len(s) > 240:
            s = s[:237] + "..."
        if not s:
            return '""'
        if any(ch.isspace() for ch in s):
            return '"' + s.replace('"', "'") + '"'
        return s

    def _log_hud_event(self, event: str, **fields: Any) -> None:
        try:
            now_dt = datetime.datetime.now()
            ts = now_dt.strftime("%Y-%m-%d %H:%M:%S") + f".{now_dt.microsecond // 1000:03d}"
            kv = " ".join(f"{k}={self._format_log_value(v)}" for k, v in fields.items())
            suffix = f" {kv}" if kv else ""
            file_line = f"[{ts}] [server pid={os.getpid()}] {event}{suffix}\n"
            stderr_line = f"[agy-flow-pilot] hud {event}{suffix}\n"
        except Exception:
            return

        try:
            sys.stderr.write(stderr_line)
            sys.stderr.flush()
        except Exception:
            pass

        try:
            line_bytes = file_line.encode("utf-8", errors="replace")
            with self._log_lock:
                self._hud_log_path.parent.mkdir(parents=True, exist_ok=True)
                try:
                    cur_size = self._hud_log_path.stat().st_size if self._hud_log_path.exists() else 0
                except OSError:
                    cur_size = 0
                if cur_size + len(line_bytes) > self.HUD_LOG_MAX_BYTES:
                    trimmed = False
                    try:
                        with open(self._hud_log_path, "rb") as rf:
                            seek_pos = max(0, cur_size - self.HUD_LOG_TRIM_BYTES)
                            rf.seek(seek_pos)
                            tail = rf.read()
                        if seek_pos > 0:
                            nl_idx = tail.find(b"\n")
                            if nl_idx >= 0 and nl_idx + 1 < len(tail):
                                tail = tail[nl_idx + 1 :]
                        with open(self._hud_log_path, "wb") as wf:
                            wf.write(tail)
                            wf.write(line_bytes)
                        trimmed = True
                    except Exception:
                        trimmed = False
                    if not trimmed:
                        with open(self._hud_log_path, "ab") as af:
                            af.write(line_bytes)
                else:
                    with open(self._hud_log_path, "ab") as af:
                        af.write(line_bytes)
        except Exception:
            pass

    def start(self) -> None:
        self._thread = threading.Thread(target=self._supervisor_loop, name="flow-pilot-hud-mgr", daemon=True)
        self._thread.start()
        self._wake_event.set()

    def notify_config_changed(self) -> None:
        self._wake_event.set()

    def stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()
        self._terminate_local_child(reason="sidecar_stop")
        self.peer_coord.set_owns_hud(False)

    @staticmethod
    def _close_proc_stdin(proc: Optional[subprocess.Popen[bytes]]) -> None:
        if proc is not None and proc.stdin is not None:
            try:
                proc.stdin.close()
            except Exception:
                pass

    def _send_stdin_cmd(self, payload: dict[str, Any]) -> bool:
        with self._lock:
            proc = self._proc
            if proc is None or proc.poll() is not None or proc.stdin is None:
                return False
            try:
                proc.stdin.write((json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))
                proc.stdin.flush()
                return True
            except Exception:
                return False

    def _terminate_local_child(self, reason: str = "unspecified") -> None:
        with self._lock:
            proc, self._proc, self._host_kind = self._proc, None, "none"
        if proc is None:
            return
        pid = int(proc.pid)
        waited_rc: Optional[int] = proc.poll()
        forced = False
        if waited_rc is None:
            try:
                if proc.stdin is not None:
                    proc.stdin.write(b'{"cmd":"close"}\n')
                    proc.stdin.flush()
            except Exception:
                pass
            try:
                waited_rc = proc.wait(timeout=1.0)
            except Exception:
                forced = True
                try:
                    proc.terminate()
                except Exception:
                    pass
                try:
                    waited_rc = proc.wait(timeout=1.5)
                except Exception:
                    try:
                        proc.kill()
                        waited_rc = proc.wait(timeout=0.5)
                    except Exception:
                        waited_rc = proc.poll()
        self._close_proc_stdin(proc)
        if waited_rc is not None:
            with self._lock:
                self._last_exit_code = int(waited_rc)
        self._log_hud_event("terminate_child", reason=reason, pid=pid, waited_rc=waited_rc, forced=forced)

    def _spawn_hud_child_once(self) -> bool:
        if self._stop_event.is_set():
            return False
        if self.disable_spawn:
            if not self._logged_disable_spawn:
                self._logged_disable_spawn = True
                self._log_hud_event("spawn_blocked", reason="disable_spawn")
            return False
        if WIN32.is_mutex_held(HUD_MUTEX_NAME):
            if self._unexpected_exit_block_pending:
                self._unexpected_exit_block_pending = False
                self._log_hud_event(
                    "spawn_blocked",
                    reason="mutex_held_after_unexpected_exit",
                    last_exit_code=self._last_exit_code,
                )
            return False

        host_exe = self.pilot_dir / "host" / "FlowPilotHost.exe"
        if not host_exe.is_file():
            self._log_hud_event("spawn_failed", error="host_exe_not_found")
            return False

        env = {
            **os.environ,
            "FLOW_PILOT_HUD_TOKEN": self.hud_token,
            "PLUGIN_DATA": str(self.engine.plugin_data_dir),
            "WEBVIEW2_DEFAULT_BACKGROUND_COLOR": "00000000",
        }
        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "env": env,
            "cwd": str(host_exe.parent),
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = CREATE_NO_WINDOW

        hud_cfg = self.engine.get_config_snapshot().get("hud") or {}
        saved_vm = str(hud_cfg.get("viewMode") or "").strip().lower()
        init_vm = (
            saved_vm
            if saved_vm in ("icon", "pill", "stack")
            else ("icon" if bool(hud_cfg.get("idleAutoIcon", True)) else "pill")
        )
        cmd = [
            str(host_exe),
            "--parent-pid",
            str(os.getpid()),
            "--port",
            str(self.bound_port),
            "--view-mode",
            init_vm,
        ]
        kind = "webview2_native"

        try:
            proc = subprocess.Popen(cmd, **popen_kwargs)
            with self._lock:
                self._proc, self._host_kind, self._last_spawn_at, self._last_reported_running = (
                    proc,
                    kind,
                    time.time(),
                    True,
                )
                self._logged_disable_spawn = False
                self._unexpected_exit_block_pending = False
            self.peer_coord.set_owns_hud(True)
            self.engine.bump_rev()
            self._log_hud_event("spawn_ok", pid=proc.pid, hostKind=kind, port=self.bound_port)

            def _watch_child_exit(p: subprocess.Popen[bytes]) -> None:
                try:
                    p.wait()
                except Exception:
                    pass
                self._wake_event.set()

            threading.Thread(target=_watch_child_exit, args=(proc,), name="flow-pilot-hud-wait", daemon=True).start()
            return True
        except Exception as exc:
            self._log_hud_event("spawn_failed", error=f"{type(exc).__name__}:{exc}", hostKind=kind)
            return False

    def _supervisor_loop(self) -> None:
        while not self._stop_event.is_set():
            self._wake_event.clear()
            wait_timeout: Optional[float] = 10.0
            try:
                enabled = bool(
                    (self.engine.get_config_snapshot().get("hud") or {}).get("enabled", DEFAULT_HUD_CONFIG["enabled"])
                )
                now = time.time()
                exited_proc: Optional[subprocess.Popen[bytes]] = None
                exited_pid = 0
                exited_rc: Optional[int] = None
                uptime_sec = 0.0
                exit_crash_count = 0
                retry_delay_sec = 0.0
                alive_pid = 0
                prev_enabled = self._last_enabled
                self._last_enabled = enabled

                with self._lock:
                    proc = self._proc
                    rc = proc.poll() if proc is not None else None
                    local_alive = proc is not None and rc is None
                    if local_alive and proc is not None:
                        alive_pid = int(proc.pid)
                    if proc is not None and not local_alive:
                        exited_proc, self._proc, self._host_kind = proc, None, "none"
                        exited_pid = int(proc.pid)
                        exited_rc = int(rc) if rc is not None else None
                        uptime_sec = round(max(0.0, now - self._last_spawn_at), 3) if self._last_spawn_at > 0 else 0.0
                        self._last_exit_code = exited_rc
                        if enabled:
                            if (now - self._last_spawn_at) >= 15.0:
                                self._crash_count = 0
                            self._crash_count += 1
                            retry_delay_sec = min(10.0, 1.5 * (2 ** min(3, self._crash_count - 1)))
                            self._next_retry_at = now + retry_delay_sec
                            self._unexpected_exit_block_pending = True
                        exit_crash_count = self._crash_count

                if exited_proc is not None:
                    self._close_proc_stdin(exited_proc)
                    self._log_hud_event(
                        "child_exited",
                        pid=exited_pid,
                        returncode=exited_rc,
                        uptime_sec=uptime_sec,
                        enabled=enabled,
                        crash_count=exit_crash_count,
                        retry_delay_sec=retry_delay_sec,
                    )
                    self.engine.bump_rev()

                if not enabled:
                    self._unexpected_exit_block_pending = False
                    self._logged_disable_spawn = False
                    if local_alive:
                        if prev_enabled is not False:
                            self._log_hud_event("config_disabled", pid=alive_pid)
                        self._terminate_local_child(reason="config_disabled")
                        self.engine.bump_rev()
                    self.peer_coord.set_owns_hud(False)
                    wait_timeout = None
                elif local_alive:
                    self._unexpected_exit_block_pending = False
                    self.peer_coord.set_owns_hud(True)
                    wait_timeout = 10.0
                else:
                    self.peer_coord.set_owns_hud(False)
                    mutex_held = WIN32.is_mutex_held(HUD_MUTEX_NAME)
                    if self.disable_spawn:
                        if not self._logged_disable_spawn:
                            self._logged_disable_spawn = True
                            self._log_hud_event("spawn_blocked", reason="disable_spawn", mutex_held=mutex_held)
                        wait_timeout = None
                    elif mutex_held:
                        if self._unexpected_exit_block_pending:
                            self._unexpected_exit_block_pending = False
                            self._log_hud_event(
                                "spawn_blocked",
                                reason="mutex_held_after_unexpected_exit",
                                last_exit_code=self._last_exit_code,
                            )
                        wait_timeout = 5.0
                    elif now >= self._next_retry_at:
                        if not self.peer_coord.is_election_leader():
                            if self._stop_event.wait(0.6):
                                break
                            mutex_held = WIN32.is_mutex_held(HUD_MUTEX_NAME)
                        if not mutex_held and bool(
                            (self.engine.get_config_snapshot().get("hud") or {}).get(
                                "enabled", DEFAULT_HUD_CONFIG["enabled"]
                            )
                        ):
                            spawned = self._spawn_hud_child_once()
                            wait_timeout = 10.0 if spawned else 2.0
                        elif mutex_held and self._unexpected_exit_block_pending:
                            self._unexpected_exit_block_pending = False
                            self._log_hud_event(
                                "spawn_blocked",
                                reason="mutex_held_after_unexpected_exit",
                                last_exit_code=self._last_exit_code,
                            )
                            wait_timeout = 5.0
                        else:
                            wait_timeout = 5.0
                    else:
                        wait_timeout = max(0.2, min(10.0, self._next_retry_at - now))
            except Exception:
                wait_timeout = 2.0
            if self._stop_event.is_set():
                break
            self._wake_event.wait(timeout=wait_timeout)

    def _compute_running_fast(self) -> tuple[bool, bool, int, str]:
        with self._lock:
            proc = self._proc
            local_alive = proc is not None and proc.poll() is None
            pid = int(proc.pid) if (local_alive and proc is not None) else 0
            kind = self._host_kind if local_alive else "none"
        mutex_held = False if local_alive else WIN32.is_mutex_held(HUD_MUTEX_NAME)
        peer_owns = bool(
            not local_alive
            and not mutex_held
            and self.peer_coord.has_remote_peers()
            and any(bool(p.get("ownsHud")) for p in self.peer_coord.list_alive_nodes(include_self=False))
        )
        is_running = bool(local_alive or mutex_held or peer_owns)
        return (
            is_running,
            local_alive,
            pid,
            ("remote_peer_hud" if (not local_alive and is_running and kind == "none") else kind),
        )

    def sync_running_rev(self) -> None:
        is_running, _, _, _ = self._compute_running_fast()
        with self._lock:
            changed = self._last_reported_running is not None and self._last_reported_running != is_running
            self._last_reported_running = is_running
        if changed:
            self.engine.bump_rev()

    def get_status(self) -> dict[str, Any]:
        hud_cfg = self.engine.get_config_snapshot().get("hud") or {}
        is_running, local_alive, pid, kind = self._compute_running_fast()
        with self._lock:
            last_exit_code = self._last_exit_code
            self._last_reported_running = is_running
        return {
            **hud_cfg,
            "running": is_running,
            "visible": is_running,
            "ownsHud": local_alive,
            "pid": pid,
            "hostKind": kind,
            "lastExitCode": last_exit_code,
        }

    def _forward_to_hud_owner(self, body: dict[str, Any]) -> None:
        for p in self.peer_coord.list_alive_nodes(include_self=False, force=True):
            if bool(p.get("ownsHud")):
                self.peer_coord.request_peer(p, "POST", "/api/hud?localOnly=1", body, timeout=1.2)
                return

    def _wake_remote_hud_peer_for_open(self, source: str) -> None:
        nodes = self.peer_coord.list_alive_nodes(include_self=True, force=True)
        if len(nodes) <= 1:
            return
        target: Optional[dict[str, Any]] = None
        for n in nodes:
            if str(n.get("lsInstanceId") or "") != self.peer_coord.ls_instance_id and bool(n.get("ownsHud")):
                target = n
                break
        if target is None:
            nodes.sort(key=lambda n: (int(n.get("pid") or 999999999), str(n.get("lsInstanceId") or "")))
            if str(nodes[0].get("lsInstanceId") or "") != self.peer_coord.ls_instance_id:
                target = nodes[0]
        if target is not None:
            try:
                threading.Thread(
                    target=self.peer_coord.request_peer,
                    args=(
                        target,
                        "POST",
                        "/api/hud?localOnly=1",
                        {"action": "open", "enabled": True, "source": f"peer:{source}"},
                        1.0,
                    ),
                    name="pilot-peer-hud-open",
                    daemon=True,
                ).start()
            except Exception:
                pass

    def _cfg_resp(self, action: str, cfg_res: dict[str, Any]) -> dict[str, Any]:
        return {
            "ok": True,
            "action": action,
            "config": cfg_res["config"],
            "hudWindow": self.get_status(),
        }

    def handle_action(self, body: dict[str, Any], local_only: bool = False) -> dict[str, Any]:
        action = str(body.get("action") or "update_prefs").strip().lower()
        source = str(body.get("source") or "api").strip() or "api"
        enabled_before = bool(
            (self.engine.get_config_snapshot().get("hud") or {}).get("enabled", DEFAULT_HUD_CONFIG["enabled"])
        )
        if action == "dismiss_recent":
            self.engine.dismiss_recent(str(body.get("conversationId") or "").strip())
            return {"ok": True, "action": action, "hudWindow": self.get_status()}

        if action == "open":
            patch = {**body, "enabled": True}
            if isinstance(patch.get("prefs"), dict):
                patch["prefs"] = {**patch["prefs"], "enabled": True}
            cfg_res = self.engine.update_config(patch)
            enabled_after = bool((cfg_res.get("config", {}).get("hud") or {}).get("enabled", True))
            self._log_hud_event(
                "action_open",
                source=source,
                local_only=local_only,
                enabled_before=enabled_before,
                enabled_after=enabled_after,
            )
            with self._lock:
                self._crash_count, self._next_retry_at = 0, 0.0
                self._unexpected_exit_block_pending = False
            self._wake_event.set()
            if not local_only and self.peer_coord.has_remote_peers():
                self._wake_remote_hud_peer_for_open(source)
            resp = self._cfg_resp("open", cfg_res)
            already_running = bool((resp.get("hudWindow") or {}).get("running"))
            resp["launching"] = bool(not self.disable_spawn and not already_running)
            return resp

        if action == "close":
            patch = {**body, "enabled": False}
            if isinstance(patch.get("prefs"), dict):
                patch["prefs"] = {**patch["prefs"], "enabled": False}
            cfg_res = self.engine.update_config(patch)
            enabled_after = bool((cfg_res.get("config", {}).get("hud") or {}).get("enabled", False))
            self._log_hud_event(
                "action_close",
                source=source,
                local_only=local_only,
                enabled_before=enabled_before,
                enabled_after=enabled_after,
            )
            self._terminate_local_child(reason=f"action_close:{source}")
            self.peer_coord.set_owns_hud(False)
            self._wake_event.set()
            if not local_only and self.peer_coord.has_remote_peers():
                self._forward_to_hud_owner({"action": "close", "enabled": False, "source": f"peer:{source}"})
            return self._cfg_resp("close", cfg_res)

        if action == "flash":
            self._log_hud_event(
                "action_flash",
                source=source,
                local_only=local_only,
                enabled_before=enabled_before,
                enabled_after=enabled_before,
            )
            self.engine.bump_rev()
            if not self._send_stdin_cmd({"cmd": "flashLocate"}) and not local_only and self.peer_coord.has_remote_peers():
                self._forward_to_hud_owner({"action": "flash", "source": f"peer:{source}"})
            return {"ok": True, "action": "flash", "hudWindow": self.get_status()}

        if action == "reset_position":
            reset_patch: dict[str, Any] = {
                "x": None,
                "y": None,
                "physX": None,
                "physY": None,
                "anchorCorner": "top-right",
                "width": 388,
                "customHeight": None,
                "edgeDock": "none",
            }
            topo_key = str(body.get("topologyKey") or "").strip()
            reset_patch["positionsByTopology"] = {topo_key: None} if topo_key else {}
            cfg_res = self.engine.update_config(reset_patch)
            enabled_after = bool((cfg_res.get("config", {}).get("hud") or {}).get("enabled", False))
            self._log_hud_event(
                "action_reset_position",
                source=source,
                local_only=local_only,
                enabled_before=enabled_before,
                enabled_after=enabled_after,
            )
            if not self._send_stdin_cmd({"cmd": "resetPosition"}) and not local_only and self.peer_coord.has_remote_peers():
                self._forward_to_hud_owner({"action": "reset_position", "source": f"peer:{source}"})
            return self._cfg_resp("reset_position", cfg_res)

        if action == "reset_auto_height":
            cfg_res = self.engine.update_config({"customHeight": None})
            if not self._send_stdin_cmd({"cmd": "resetAutoHeight"}) and not local_only and self.peer_coord.has_remote_peers():
                self._forward_to_hud_owner({"action": "reset_auto_height"})
            return self._cfg_resp("reset_auto_height", cfg_res)

        cfg_res = self.engine.update_config(body)
        prefs_dict = body.get("prefs") if isinstance(body.get("prefs"), dict) else body
        if "alwaysOnTop" in prefs_dict or "alwaysOnTop" in body:
            top_val = bool(cfg_res["config"]["hud"].get("alwaysOnTop", True))
            if not self._send_stdin_cmd({"cmd": "setTopMost", "alwaysOnTop": top_val}) and not local_only and self.peer_coord.has_remote_peers():
                self._forward_to_hud_owner({"action": "update_prefs", "alwaysOnTop": top_val})
        if "edgeAutoHide" in prefs_dict or "edgeAutoHide" in body:
            edge_val = bool(cfg_res["config"]["hud"].get("edgeAutoHide", True))
            if not self._send_stdin_cmd({"cmd": "setEdgeAutoHide", "edgeAutoHide": edge_val}) and not local_only and self.peer_coord.has_remote_peers():
                self._forward_to_hud_owner({"action": "update_prefs", "edgeAutoHide": edge_val})
        if "enabled" in prefs_dict or "enabled" in body:
            self._wake_event.set()
        return self._cfg_resp(action, cfg_res)
