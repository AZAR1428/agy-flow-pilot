#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Ultra-lightweight HTTP Sidecar Gateway, JSON Patch SSE & Command Bus for Flow Pilot v4.1.2."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import hmac
import json
import os
import queue
import signal
import socket
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Optional

THIS_DIR = Path(__file__).resolve().parent
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from backend import read_app_version  # noqa: E402
from backend.hud_manager import DesktopHudManager  # noqa: E402
from backend.peer_bus import HUD_MUTEX_NAME, WIN32, PeerNodeCoordinator  # noqa: E402
from backend.proto_utils import stat_mtime_ns  # noqa: E402
from backend.sse_publisher import CommandBus, JsonPatchPublisher  # noqa: E402
from backend.tunables import TUNABLES  # noqa: E402
from backend.views import build_compact_tasks_payload  # noqa: E402
from engine import FlowPilotEngine  # noqa: E402

APP_VERSION = "4.1.2"
_FALLBACK_HTML = (
    b"<!doctype html><html><head><meta charset='utf-8'><title>Flow Pilot</title></head>"
    b"<body><p>Flow Pilot UI initializing...</p></body></html>"
)
_STATIC_WEB_MIME: dict[str, str] = {
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".json": "application/json; charset=utf-8",
}


class _ReusableThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    MAX_SSE_CLIENTS = 24

    def __init__(
        self,
        server_address: tuple[str, int],
        RequestHandlerClass: Any,
        engine: Optional[FlowPilotEngine] = None,
        cmd_bus: Optional[CommandBus] = None,
    ) -> None:
        self._sse_lock = threading.Lock()
        self._sse_conns: dict[socket.socket, float] = {}
        self._sse_closing = False
        self._engine = engine
        self._cmd_bus = cmd_bus
        super().__init__(server_address, RequestHandlerClass)

    def register_sse_conn(self, sock: socket.socket) -> bool:
        evicted: list[socket.socket] = []
        with self._sse_lock:
            if self._sse_closing:
                return False
            while len(self._sse_conns) >= self.MAX_SSE_CLIENTS:
                oldest = min(self._sse_conns.items(), key=lambda kv: kv[1])[0]
                self._sse_conns.pop(oldest, None)
                evicted.append(oldest)
            self._sse_conns[sock] = time.monotonic()
        for old_s in evicted:
            try:
                old_s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                old_s.close()
            except OSError:
                pass
        return True

    def unregister_sse_conn(self, sock: socket.socket) -> None:
        with self._sse_lock:
            self._sse_conns.pop(sock, None)

    def close_sse_clients(self) -> None:
        with self._sse_lock:
            self._sse_closing = True
            conns = list(self._sse_conns.keys())
            self._sse_conns.clear()
        if self._engine is not None:
            self._engine.wake_sse_waiters()
        if self._cmd_bus is not None:
            self._cmd_bus.close_all()
        for s in conns:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                s.close()
            except OSError:
                pass

    def stop(self) -> None:
        self.close_sse_clients()
        self.shutdown()
        self.server_close()


def make_handler(
    engine: FlowPilotEngine,
    ui_token: str,
    peer_coord_ref: list[Optional[PeerNodeCoordinator]],
    hud_mgr_ref: list[Optional[DesktopHudManager]],
    patch_publisher: Optional[JsonPatchPublisher] = None,
    cmd_bus: Optional[CommandBus] = None,
):
    ui_html_path = THIS_DIR / "ui.html"
    web_root = (THIS_DIR / "web").resolve()
    ui_cache_lock = threading.Lock()
    ui_cache: list[Any] = [0, b""]
    static_cache_lock = threading.Lock()
    static_cache: dict[str, tuple[int, bytes, str]] = {}
    publisher = patch_publisher if patch_publisher is not None else JsonPatchPublisher()
    bus = cmd_bus if cmd_bus is not None else CommandBus()

    def _get_ui_html_bytes() -> bytes:
        if (mtime_ns := stat_mtime_ns(str(ui_html_path))) <= 0:
            return _FALLBACK_HTML
        with ui_cache_lock:
            if mtime_ns == ui_cache[0] and ui_cache[1]:
                return ui_cache[1]
        try:
            raw = ui_html_path.read_bytes()
        except OSError:
            return _FALLBACK_HTML
        with ui_cache_lock:
            ui_cache[0], ui_cache[1] = mtime_ns, raw
        return raw

    def _get_web_static_asset(rel_subpath: str) -> Optional[tuple[bytes, str]]:
        decoded = urllib.parse.unquote(rel_subpath or "")
        if not decoded or "\x00" in decoded or "\\" in decoded or decoded.startswith("/"):
            return None
        parts = [p for p in decoded.split("/") if p]
        if not parts or any(p in (".", "..") for p in parts):
            return None
        try:
            candidate = (web_root.joinpath(*parts)).resolve()
            candidate.relative_to(web_root)
        except Exception:
            return None
        mime = _STATIC_WEB_MIME.get(candidate.suffix.lower())
        if not mime or not candidate.is_file():
            return None
        cache_key = str(candidate)
        mtime_ns = stat_mtime_ns(cache_key)
        if mtime_ns <= 0:
            return None
        with static_cache_lock:
            cached = static_cache.get(cache_key)
            if cached is not None and cached[0] == mtime_ns:
                return cached[1], cached[2]
        try:
            raw = candidate.read_bytes()
        except OSError:
            return None
        with static_cache_lock:
            if len(static_cache) > 64:
                static_cache.clear()
            static_cache[cache_key] = (mtime_ns, raw, mime)
        return raw, mime

    def _inject_head_script(html_bytes: bytes, script_bytes: bytes) -> bytes:
        idx = html_bytes.find(b"<head>")
        if idx >= 0:
            pos = idx + len(b"<head>")
            return html_bytes[:pos] + script_bytes + html_bytes[pos:]
        return script_bytes + html_bytes

    def _is_allowed_origin(origin: str) -> bool:
        if not origin:
            return True
        low = origin.strip().lower()
        return (
            low.startswith("http://127.0.0.1")
            or low.startswith("http://localhost")
            or low.startswith("http://[::1]")
            or low.startswith("sidecar://")
            or low.startswith("plugin:")
        )

    def _build_tasks_payload(compact: bool, hint_cid: str) -> dict[str, Any]:
        peer_coord, hud_mgr = peer_coord_ref[0], hud_mgr_ref[0]
        payload = (
            peer_coord.aggregate_all_tasks(hint_conversation_id=hint_cid)
            if peer_coord is not None
            else engine.get_local_tasks_payload(hint_conversation_id=hint_cid)
        )
        payload["hudWindow"] = hud_mgr.get_status() if hud_mgr is not None else {"running": False, "visible": False}
        if compact:
            payload = build_compact_tasks_payload(payload)
        return payload

    class FlowPilotHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 15

        def setup(self) -> None:
            super().setup()
            try:
                self.connection.settimeout(float(self.timeout))
                self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass

        def handle(self) -> None:
            try:
                super().handle()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError, socket.timeout):
                pass

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_unchanged(self, rev: int) -> None:
            body = f'{{"ok":true,"unchanged":true,"rev":{rev}}}'.encode("ascii")
            pkt = (
                b"HTTP/1.1 200 OK\r\nContent-Type: application/json; charset=utf-8\r\nCache-Control: no-store\r\n"
                b"Content-Length: " + str(len(body)).encode("ascii") + b"\r\n\r\n" + body
            )
            try:
                self.wfile.write(pkt)
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                self.close_connection = True

        def _send_bytes(self, status: int, body: bytes, content_type: str) -> None:
            try:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                self.close_connection = True

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            self._send_bytes(
                status,
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
                "application/json; charset=utf-8",
            )

        def _check_token(self, query_params: dict[str, list[str]]) -> bool:
            peer_coord, hud_mgr = peer_coord_ref[0], hud_mgr_ref[0]
            if peer_hdr := (self.headers.get("X-Peer-Token") or "").strip():
                return bool(peer_coord and hmac.compare_digest(peer_hdr, peer_coord.peer_token))
            hud_token = hud_mgr.hud_token if hud_mgr is not None else ""
            provided_candidates: list[str] = []
            for hdr_name in ("X-Flow-Pilot-Token", "X-Sidecar-Token"):
                if val := (self.headers.get(hdr_name) or "").strip():
                    provided_candidates.append(val)
            if not provided_candidates and (tok_list := query_params.get("token")):
                if val := (tok_list[0] or "").strip():
                    provided_candidates.append(val)
            if provided_candidates:
                for provided in provided_candidates:
                    if ui_token and hmac.compare_digest(provided, ui_token):
                        return True
                    if hud_token and hmac.compare_digest(provided, hud_token):
                        return True
                return False
            return not (bool(ui_token) or bool(hud_token))

        def _read_json_body(self) -> dict[str, Any]:
            try:
                length = int((self.headers.get("Content-Length") or "0").strip())
            except ValueError:
                length = 0
            if length <= 0:
                return {}
            if length > 2 * 1024 * 1024:
                raise ValueError("Request payload too large")
            if not (raw := self.rfile.read(length)):
                return {}
            parsed = json.loads(raw.decode("utf-8", errors="replace"))
            if not isinstance(parsed, dict):
                raise ValueError("JSON body must be an object")
            return parsed

        def _begin_sse(self, sock_timeout: float = 30.0) -> bool:
            srv = self.server
            if getattr(srv, "_engine", None) is None:
                try:
                    srv._engine = engine  # type: ignore[attr-defined]
                except Exception:
                    pass
            if hasattr(srv, "register_sse_conn") and not srv.register_sse_conn(self.connection):
                self._send_json(503, {"ok": False, "error": "server_shutting_down"})
                return False
            self.close_connection = True
            try:
                self.connection.settimeout(sock_timeout)
            except OSError:
                pass
            header_bytes = (
                b"HTTP/1.1 200 OK\r\n"
                b"Content-Type: text/event-stream; charset=utf-8\r\n"
                b"Cache-Control: no-store, no-cache, must-revalidate\r\n"
                b"Connection: close\r\n"
                b"X-Accel-Buffering: no\r\n"
                b"\r\n"
            )
            self.wfile.write(header_bytes)
            return True

        def do_GET(self) -> None:
            raw_path = self.path
            q_idx = raw_path.find("?")
            route = (raw_path[:q_idx] if q_idx >= 0 else raw_path) or "/"
            query_str = raw_path[q_idx + 1 :] if q_idx >= 0 else ""

            if route == "/api/tasks":
                qs = urllib.parse.parse_qs(query_str, keep_blank_values=True) if query_str else {}
                if not self._check_token(qs):
                    self._send_json(401, {"ok": False, "error": "unauthorized"})
                    return
                hint_cid = (qs["hintConversationId"][0] or "").strip() if "hintConversationId" in qs else ""
                compact_mode = (qs.get("compact", ["0"])[0] or "0").strip().lower() in ("1", "true", "yes")
                since_rev = 0
                if "sinceRev" in qs:
                    try:
                        since_rev = int(qs["sinceRev"][0])
                    except (ValueError, TypeError, IndexError):
                        since_rev = 0

                peer_coord, hud_mgr = peer_coord_ref[0], hud_mgr_ref[0]
                if since_rev > 0:
                    if hud_mgr is not None:
                        hud_mgr.sync_running_rev()
                    if (peer_coord is None or not peer_coord.has_remote_peers()) and engine.can_short_circuit_tasks(
                        since_rev, hint_cid
                    ):
                        self._send_unchanged(since_rev)
                        return

                try:
                    payload = _build_tasks_payload(compact_mode, hint_cid)
                    mode_key = f"{'compact' if compact_mode else 'full'}:{hint_cid}" if hint_cid else ("compact" if compact_mode else "full")
                    publisher.record(mode_key, int(payload.get("rev") or 0), payload)
                    self._send_json(200, payload)
                except Exception as exc:
                    self._send_json(500, {"ok": False, "error": str(exc)})
                return

            if route == "/api/events":
                qs = urllib.parse.parse_qs(query_str, keep_blank_values=True) if query_str else {}
                if not self._check_token(qs):
                    self._send_json(401, {"ok": False, "error": "unauthorized"})
                    return
                compact_mode = (qs.get("compact", ["0"])[0] or "0").strip().lower() in ("1", "true", "yes")
                hint_cid = (qs["hintConversationId"][0] or "").strip() if "hintConversationId" in qs else ""
                mode_key = f"{'compact' if compact_mode else 'full'}:{hint_cid}" if hint_cid else ("compact" if compact_mode else "full")

                last_event_id_hdr = (self.headers.get("Last-Event-ID") or "").strip()
                client_rev_init: Optional[int] = None
                if last_event_id_hdr:
                    try:
                        client_rev_init = int(last_event_id_hdr)
                    except (ValueError, TypeError):
                        client_rev_init = None
                elif "sinceRev" in qs:
                    try:
                        sr_val = int((qs["sinceRev"][0] or "").strip())
                        if sr_val > 0 and publisher.has_rev(mode_key, sr_val):
                            client_rev_init = sr_val
                    except (ValueError, TypeError):
                        client_rev_init = None

                srv = self.server
                try:
                    if not self._begin_sse(sock_timeout=25.0):
                        return
                    payload0 = _build_tasks_payload(compact_mode, hint_cid)
                    cur_payload_rev = int(payload0.get("rev") or engine.get_rev())
                    last_engine_rev = engine.get_rev()
                    # Emit full snapshot on fresh connect; emit patch on reconnect when Last-Event-ID or validated ?sinceRev= is in ring buffer
                    ev0 = publisher.publish(
                        mode_key,
                        cur_payload_rev,
                        payload0,
                        client_rev=(client_rev_init if (client_rev_init is not None and client_rev_init != cur_payload_rev) else None),
                    )
                    self.wfile.write(publisher.format_sse_event(ev0))
                    self.wfile.flush()
                    last_sent_rev = cur_payload_rev
                    last_write_mono = time.monotonic()

                    while not getattr(srv, "_sse_closing", False) and not engine._stop_event.is_set():
                        peer_coord = peer_coord_ref[0]
                        has_peers = bool(peer_coord is not None and peer_coord.has_remote_peers())
                        wait_timeout = 2.0 if has_peers else 15.0
                        new_engine_rev, stopped = engine.wait_for_rev_change(
                            last_engine_rev,
                            timeout=wait_timeout,
                            stop_check=lambda: bool(getattr(srv, "_sse_closing", False)),
                        )
                        if stopped or getattr(srv, "_sse_closing", False):
                            break
                        hud_mgr = hud_mgr_ref[0]
                        if hud_mgr is not None:
                            hud_mgr.sync_running_rev()
                            new_engine_rev = engine.get_rev()
                        wrote_data = False
                        if new_engine_rev != last_engine_rev or has_peers:
                            last_engine_rev = new_engine_rev
                            payload = _build_tasks_payload(compact_mode, hint_cid)
                            cur_rev = int(payload.get("rev") or new_engine_rev)
                            if cur_rev != last_sent_rev:
                                ev = publisher.publish(mode_key, cur_rev, payload, client_rev=last_sent_rev)
                                self.wfile.write(publisher.format_sse_event(ev))
                                self.wfile.flush()
                                last_sent_rev = cur_rev
                                last_write_mono = time.monotonic()
                                wrote_data = True
                        if not wrote_data and (not has_peers or (time.monotonic() - last_write_mono) >= 12.0):
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                            last_write_mono = time.monotonic()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    pass
                finally:
                    if hasattr(srv, "unregister_sse_conn"):
                        srv.unregister_sse_conn(self.connection)
                return

            if route == "/api/cmd":
                qs = urllib.parse.parse_qs(query_str, keep_blank_values=True) if query_str else {}
                if not self._check_token(qs):
                    self._send_json(401, {"ok": False, "error": "unauthorized"})
                    return
                srv = self.server
                sub_q = bus.subscribe()
                if sub_q is None:
                    self._send_json(503, {"ok": False, "error": "server_shutting_down"})
                    return
                try:
                    if not self._begin_sse(sock_timeout=35.0):
                        return
                    self.wfile.write(b": connected\n\n")
                    self.wfile.flush()
                    while not getattr(srv, "_sse_closing", False) and not engine._stop_event.is_set():
                        try:
                            item = sub_q.get(timeout=TUNABLES.SSE_CMD_KEEPALIVE_SEC)
                        except queue.Empty:
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                            continue
                        if item is None:
                            break
                        self.wfile.write(bus.format_focus_sse(item))
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    pass
                finally:
                    bus.unsubscribe(sub_q)
                    if hasattr(srv, "unregister_sse_conn"):
                        srv.unregister_sse_conn(self.connection)
                return

            if route.startswith("/web/"):
                asset = _get_web_static_asset(route[5:])
                if asset is None:
                    self._send_json(404, {"ok": False, "error": f"Not found: {route}"})
                    return
                self._send_bytes(200, asset[0], asset[1])
                return

            if route in ("/", "/ui.html"):
                html_bytes = _get_ui_html_bytes()
                qs = urllib.parse.parse_qs(query_str, keep_blank_values=True) if query_str else {}
                hud_mgr = hud_mgr_ref[0]
                sec_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
                origin = (self.headers.get("Origin") or "").strip()
                is_cross_site = (sec_site == "cross-site") or (not _is_allowed_origin(origin))
                embed_tok = ""
                if not is_cross_site:
                    if ui_token:
                        if self._check_token(qs):
                            embed_tok = ui_token
                    elif hud_mgr is not None:
                        embed_tok = hud_mgr.hud_token
                if embed_tok:
                    tok_js = json.dumps(embed_tok)
                    inject = f"<script>window.__FP_HUD_TOKEN__=window.__FP_HUD_TOKEN__||{tok_js};</script>".encode("utf-8")
                    html_bytes = _inject_head_script(html_bytes, inject)
                self._send_bytes(200, html_bytes, "text/html; charset=utf-8")
                return

            if route == "/healthz":
                self._send_json(200, {"ok": True, "service": "agy-flow-pilot", "version": APP_VERSION})
                return

            qs = urllib.parse.parse_qs(query_str, keep_blank_values=True) if query_str else {}
            if route == "/api/node-tasks":
                if not self._check_token(qs):
                    self._send_json(401, {"ok": False, "error": "unauthorized"})
                    return
                try:
                    self._send_json(200, engine.get_local_tasks_payload())
                except Exception as exc:
                    self._send_json(500, {"ok": False, "error": str(exc)})
                return

            self._send_json(404, {"ok": False, "error": f"Not found: {route}"})

        def do_POST(self) -> None:
            parsed = urllib.parse.urlsplit(self.path)
            route = parsed.path or "/"
            qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            local_only = (qs.get("localOnly", ["0"])[0] or "0").strip() == "1"

            if not self._check_token(qs):
                self._send_json(401, {"ok": False, "error": "unauthorized"})
                return
            try:
                body = self._read_json_body()
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": f"Invalid JSON body: {exc}"})
                return

            peer_coord, hud_mgr = peer_coord_ref[0], hud_mgr_ref[0]
            try:
                if route == "/api/focus":
                    cid = str(body.get("conversationId") or "").strip()
                    target_type = str(body.get("targetType") or "conversation").strip()
                    target_ls = str(body.get("lsInstanceId") or "").strip()
                    if (
                        not local_only
                        and peer_coord is not None
                        and target_ls
                        and target_ls != peer_coord.ls_instance_id
                    ):
                        if (forwarded := peer_coord.route_post_to_owner(target_ls, cid, "/api/focus", body)) is not None:
                            self._send_json(200, forwarded)
                            return
                    res = bus.broadcast_focus(cid, target_type=target_type)
                    if not local_only and res["deliveredListeners"] == 0 and peer_coord is not None:
                        extra = 0
                        for p in peer_coord.list_alive_nodes(include_self=False, force=False):
                            p_res = peer_coord.request_peer(p, "POST", "/api/focus?localOnly=1", body, timeout=1.0)
                            if isinstance(p_res, dict) and p_res.get("ok"):
                                extra += int(p_res.get("deliveredListeners") or 0)
                        if extra > 0:
                            res["deliveredListeners"] += extra
                    self._send_json(200, res)
                    return

                if route == "/api/heal":
                    target_ls = str(body.get("lsInstanceId") or "").strip()
                    cid = str(body.get("conversationId") or qs.get("conversationId", [""])[0] or "").strip()
                    if (
                        not local_only
                        and peer_coord is not None
                        and (forwarded := peer_coord.route_post_to_owner(target_ls, cid, "/api/heal", body)) is not None
                    ):
                        self._send_json(200, forwarded)
                        return
                    raw_idx = body.get("stepIndex")
                    step_idx = (
                        int(raw_idx)
                        if isinstance(raw_idx, (int, float)) and not isinstance(raw_idx, bool) and int(raw_idx) >= 0
                        else None
                    )
                    heal_res = engine.heal(
                        conversation_id=cid,
                        mode=str(body.get("mode") or "wake").strip(),
                        step_index=step_idx,
                        text=str(body.get("text") or "").strip(),
                        kill_background_tasks=bool(body.get("killBackgroundTasks", False)),
                    )
                    if not isinstance(heal_res, dict):
                        heal_res = {"ok": False, "error": "invalid_heal_response"}
                    self._send_json(200, heal_res)
                    return

                if route == "/api/config":
                    cfg_out = engine.update_config(body)
                    if hud_mgr is not None:
                        hud_mgr.notify_config_changed()
                    self._send_json(200, cfg_out)
                    return

                if route == "/api/hud":
                    if hud_mgr is None:
                        self._send_json(503, {"ok": False, "error": "HUD manager not initialized"})
                        return
                    self._send_json(200, hud_mgr.handle_action(body, local_only=local_only))
                    return

                self._send_json(404, {"ok": False, "error": f"Unknown API endpoint: {route}"})
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            except Exception as exc:
                sys.stderr.write(f"[flow-pilot] POST {route} error: {exc}\n")
                sys.stderr.flush()
                self._send_json(500, {"ok": False, "error": str(exc)})

    return FlowPilotHandler


def _parse_ls_port(raw_addr: str) -> int | None:
    if not (addr := (raw_addr or "").strip()):
        return None
    if addr.isdigit():
        port = int(addr)
        return port if 1 <= port <= 65535 else None
    try:
        port = urllib.parse.urlsplit(addr if "://" in addr else f"http://{addr}").port
        if port is not None and 1 <= port <= 65535:
            return int(port)
    except ValueError:
        pass
    if ":" in addr and (tail := addr.rsplit(":", 1)[1].rstrip("/")).isdigit():
        port = int(tail)
        if 1 <= port <= 65535:
            return port
    return None


def _start_parent_watchdog(shutdown_fn: Callable[[], None], stop_event: threading.Event | None = None) -> threading.Thread:
    ppid = os.getppid()
    ls_port = _parse_ls_port(os.environ.get("ANTIGRAVITY_LS_ADDRESS", ""))
    ev = stop_event if stop_event is not None else threading.Event()
    initial_parent_ctime = WIN32.get_process_creation_time(ppid) if ppid > 0 else None
    parent_dead_at_init = ppid > 0 and WIN32.available and not WIN32.is_pid_alive(ppid)

    def _is_parent_alive() -> bool:
        if ppid <= 0:
            return True
        if WIN32.available:
            return WIN32.is_pid_alive(ppid, expected_ctime=initial_parent_ctime)
        cur_ppid = os.getppid()
        return cur_ppid == ppid and cur_ppid != 1

    def _trigger_exit(reason: str) -> None:
        threading.Thread(target=lambda: (time.sleep(2.0), os._exit(0)), name="flow-pilot-force-exit", daemon=True).start()
        try:
            print(f"[agy-flow-pilot] parent watchdog shutting down ({reason})", flush=True)
        except Exception:
            pass
        try:
            shutdown_fn()
        except Exception:
            os._exit(0)

    def _watchdog_loop() -> None:
        if parent_dead_at_init:
            _trigger_exit(f"ppid_exited:{ppid}")
            return
        ls_fail_count = 0
        while not ev.wait(3.0):
            if not _is_parent_alive():
                _trigger_exit(f"ppid_exited:{ppid}")
                return
            if ls_port is not None:
                try:
                    with socket.create_connection(("127.0.0.1", ls_port), timeout=0.25):
                        pass
                    ls_fail_count = 0
                except OSError:
                    ls_fail_count += 1
                    if ls_fail_count >= 4:
                        _trigger_exit(f"ls_port_unreachable:127.0.0.1:{ls_port}")
                        return

    t = threading.Thread(target=_watchdog_loop, name="flow-pilot-parent-watchdog", daemon=True)
    t.start()
    return t


def main() -> None:
    port_raw = os.environ.get("ANTIGRAVITY_SIDECAR_WEB_PORT", "").strip()
    port = int(port_raw) if port_raw else 0
    ui_token = os.environ.get("ANTIGRAVITY_SIDECAR_UI_TOKEN", "").strip()
    runtime_version = read_app_version()

    peer_coord_ref: list[Optional[PeerNodeCoordinator]] = [None]
    hud_mgr_ref: list[Optional[DesktopHudManager]] = [None]
    patch_publisher = JsonPatchPublisher()
    cmd_bus = CommandBus()

    engine = FlowPilotEngine()
    httpd = _ReusableThreadingHTTPServer(
        ("127.0.0.1", port),
        make_handler(
            engine,
            ui_token,
            peer_coord_ref,
            hud_mgr_ref,
            patch_publisher=patch_publisher,
            cmd_bus=cmd_bus,
        ),
        engine=engine,
        cmd_bus=cmd_bus,
    )
    bound_port = int(httpd.server_address[1])

    peer_coord = PeerNodeCoordinator(engine, bound_port)
    hud_mgr = DesktopHudManager(engine, peer_coord, bound_port, pilot_dir=THIS_DIR)
    peer_coord_ref[0], hud_mgr_ref[0] = peer_coord, hud_mgr
    engine.set_config_change_callback(hud_mgr.notify_config_changed)

    engine.start()
    peer_coord.start()
    hud_mgr.start()
    print(
        f"[agy-flow-pilot] sidecar v{runtime_version} listening on 127.0.0.1:{bound_port} "
        f"app_data_dir={engine.app_data_dir} plugin_data_dir={engine.plugin_data_dir}",
        flush=True,
    )

    stop_watchdog = threading.Event()
    shutdown_lock = threading.Lock()
    shutting_down = False

    def _shutdown(*_args: Any) -> None:
        nonlocal shutting_down
        with shutdown_lock:
            if shutting_down:
                return
            shutting_down = True
        stop_watchdog.set()
        httpd.close_sse_clients()
        hud_mgr.stop()
        peer_coord.stop()
        engine.stop()
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _shutdown)
        except Exception:
            pass

    _start_parent_watchdog(_shutdown, stop_event=stop_watchdog)
    try:
        httpd.serve_forever(poll_interval=0.2)
    finally:
        stop_watchdog.set()
        httpd.close_sse_clients()
        hud_mgr.stop()
        peer_coord.stop()
        engine.stop()
        httpd.server_close()


if __name__ == "__main__":
    main()
