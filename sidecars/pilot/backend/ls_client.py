#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Language Server Connect HTTP RPC pool, StreamAgentStateUpdates, and JetboxSubscribeToSummaries transport."""

from __future__ import annotations

import http.client
import json
import socket
import struct
import threading
import time
from typing import Any, Callable, Optional

from .proto_utils import loads_json_buf, read_exact
from .tunables import TUNABLES


class StreamWorkerHandle:
    """Thread + socket handle for an active Connect streaming worker."""

    __slots__ = ("cid", "stop_event", "first_frame_event", "thread", "_conn_lock", "_conn")

    def __init__(self, cid: str) -> None:
        self.cid = cid
        self.stop_event = threading.Event()
        self.first_frame_event = threading.Event()
        self.thread: Optional[threading.Thread] = None
        self._conn_lock = threading.Lock()
        self._conn: Optional[http.client.HTTPConnection] = None

    def bind_conn(self, conn: Optional[http.client.HTTPConnection]) -> None:
        with self._conn_lock:
            self._conn = conn

    def stop(self) -> None:
        self.stop_event.set()
        with self._conn_lock:
            conn, self._conn = self._conn, None
        if conn is not None:
            _force_close_conn(conn)


def _force_close_conn(conn: http.client.HTTPConnection) -> None:
    try:
        sock = getattr(conn, "sock", None)
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        conn.close()
    except Exception:
        pass


class LSClient:
    """Pooled HTTP/1.1 keep-alive RPC & Connect JSON streaming client for LanguageServerService."""

    SERVICE_PREFIX = "/exa.language_server_pb.LanguageServerService"

    def __init__(self, ls_address: str, csrf_token: str, stop_event: threading.Event) -> None:
        self.ls_address = ls_address
        self.csrf_token = csrf_token
        self._stop_event = stop_event
        self._rpc_conns_lock = threading.Lock()
        self._rpc_pool: list[tuple[tuple[str, int], http.client.HTTPConnection, float]] = []
        self._rpc_conns: set[http.client.HTTPConnection] = set()

    def parse_host_port(self) -> tuple[str, int]:
        if ":" in self.ls_address:
            host, port_s = self.ls_address.rsplit(":", 1)
            return host.strip("[]"), int(port_s)
        return self.ls_address.strip("[]"), 80

    def build_headers(self, content_type: str = "application/json") -> dict[str, str]:
        headers = {"Content-Type": content_type, "Connect-Protocol-Version": "1"}
        if self.csrf_token:
            headers["x-antigravity-csrf-token"] = self.csrf_token
        return headers

    def _acquire_rpc_conn(
        self, host: str, port: int, timeout: float, force_new: bool = False
    ) -> http.client.HTTPConnection:
        key = (host, port)
        now_m = time.monotonic()
        stale_conns: list[http.client.HTTPConnection] = []
        reused: Optional[http.client.HTTPConnection] = None
        if not force_new:
            with self._rpc_conns_lock:
                kept: list[tuple[tuple[str, int], http.client.HTTPConnection, float]] = []
                for idx in range(len(self._rpc_pool) - 1, -1, -1):
                    c_key, c_obj, c_ts = self._rpc_pool[idx]
                    if (now_m - c_ts) > 30.0:
                        stale_conns.append(c_obj)
                    elif reused is None and c_key == key:
                        reused = c_obj
                    else:
                        kept.append((c_key, c_obj, c_ts))
                kept.reverse()
                self._rpc_pool = kept
                if reused is not None:
                    self._rpc_conns.add(reused)
        for sc in stale_conns:
            try:
                sc.close()
            except Exception:
                pass
        if reused is not None:
            reused.timeout = timeout
            sock = getattr(reused, "sock", None)
            if sock is not None:
                try:
                    sock.settimeout(timeout)
                    return reused
                except OSError:
                    self._discard_rpc_conn(reused)
            else:
                return reused
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
        with self._rpc_conns_lock:
            self._rpc_conns.add(conn)
        return conn

    def _release_rpc_conn(self, key: tuple[str, int], conn: http.client.HTTPConnection, reusable: bool) -> None:
        drop = not reusable
        evicted: Optional[http.client.HTTPConnection] = None
        with self._rpc_conns_lock:
            self._rpc_conns.discard(conn)
            if not drop and not self._stop_event.is_set():
                if len(self._rpc_pool) >= 8:
                    _, evicted, _ = self._rpc_pool.pop(0)
                self._rpc_pool.append((key, conn, time.monotonic()))
            else:
                drop = True
        if drop:
            try:
                conn.close()
            except Exception:
                pass
        if evicted is not None:
            try:
                evicted.close()
            except Exception:
                pass

    def _discard_rpc_conn(self, conn: http.client.HTTPConnection) -> None:
        with self._rpc_conns_lock:
            self._rpc_conns.discard(conn)
        try:
            conn.close()
        except Exception:
            pass

    def close_all(self) -> None:
        with self._rpc_conns_lock:
            rpc_conns = list(self._rpc_conns)
            rpc_conns.extend(c for _, c, _ in self._rpc_pool)
            self._rpc_conns.clear()
            self._rpc_pool.clear()
        for conn in rpc_conns:
            try:
                conn.close()
            except Exception:
                pass

    def rpc_call(
        self,
        method: str,
        payload: Optional[dict[str, Any]] = None,
        timeout: float = 4.0,
        allow_retry: bool = True,
    ) -> dict[str, Any]:
        if not self.ls_address:
            raise RuntimeError("ANTIGRAVITY_LS_ADDRESS is not configured")
        host, port = self.parse_host_port()
        key = (host, port)
        path = f"{self.SERVICE_PREFIX}/{method}"
        data = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
        headers = self.build_headers("application/json")
        headers["Connection"] = "keep-alive"
        max_attempts = 2 if allow_retry else 1
        for attempt in range(max_attempts):
            conn = self._acquire_rpc_conn(host, port, timeout, force_new=(attempt > 0 or not allow_retry))
            try:
                conn.request("POST", path, body=data, headers=headers)
                resp = conn.getresponse()
                raw = resp.read()
                status, reason, will_close = resp.status, resp.reason, resp.will_close
                self._release_rpc_conn(key, conn, reusable=(not will_close))
                if status >= 400:
                    err_body = raw.decode("utf-8", errors="replace") if raw else ""
                    raise RuntimeError(f"RPC {method} HTTP {status}: {err_body or reason}")
                return loads_json_buf(raw) if raw else {}
            except TimeoutError:
                self._discard_rpc_conn(conn)
                raise
            except (
                http.client.RemoteDisconnected,
                http.client.BadStatusLine,
                http.client.CannotSendRequest,
                http.client.ResponseNotReady,
                http.client.IncompleteRead,
                BrokenPipeError,
                ConnectionResetError,
                ConnectionAbortedError,
                OSError,
            ):
                self._discard_rpc_conn(conn)
                if allow_retry and attempt == 0:
                    continue
                raise
        return {}

    def open_connect_stream(
        self,
        method: str,
        payload: dict[str, Any],
        timeout: float,
    ) -> tuple[http.client.HTTPConnection, http.client.HTTPResponse]:
        host, port = self.parse_host_port()
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
        try:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            envelope = b"\x00" + struct.pack(">I", len(body)) + body
            headers = self.build_headers("application/connect+json")
            conn.request("POST", f"{self.SERVICE_PREFIX}/{method}", body=envelope, headers=headers)
            resp = conn.getresponse()
            return conn, resp
        except Exception:
            _force_close_conn(conn)
            raise

    def open_agent_stream_frame0(
        self, cid: str, timeout: float
    ) -> tuple[http.client.HTTPConnection, Any, Optional[bytes | bytearray]]:
        conn, resp = self.open_connect_stream("StreamAgentStateUpdates", {"conversationId": cid}, timeout=timeout)
        try:
            hdr = read_exact(resp, 5) if resp.status == 200 else None
            return conn, resp, hdr
        except Exception:
            _force_close_conn(conn)
            raise


class JetboxSummaryStream:
    """Dedicated Connect streaming subscriber for JetboxSubscribeToSummaries push deltas."""

    METHOD = "JetboxSubscribeToSummaries"

    def __init__(
        self,
        ls_client: LSClient,
        stop_event: threading.Event,
        on_frame: Callable[[dict[str, Any], list[str], dict[str, Any]], None],
        on_state_change: Callable[[bool], None],
    ) -> None:
        self._ls_client = ls_client
        self._stop_event = stop_event
        self._on_frame = on_frame
        self._on_state_change = on_state_change
        self._conn_lock = threading.Lock()
        self._conn: Optional[http.client.HTTPConnection] = None
        self._thread: Optional[threading.Thread] = None
        self._connected = False

    @property
    def connected(self) -> bool:
        return self._connected

    def start(self) -> None:
        if not self._ls_client.ls_address:
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._run_loop, name="flow-pilot-jetbox-summaries", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        with self._conn_lock:
            conn, self._conn = self._conn, None
        if conn is not None:
            _force_close_conn(conn)
        self._set_connected(False)

    def _set_connected(self, state: bool) -> None:
        if self._connected != state:
            self._connected = state
            try:
                self._on_state_change(state)
            except Exception:
                pass

    def _bind_conn(self, conn: Optional[http.client.HTTPConnection]) -> None:
        with self._conn_lock:
            self._conn = conn

    def _run_loop(self) -> None:
        steps = TUNABLES.JETBOX_RECONNECT_STEPS
        fail_idx = 0
        while not self._stop_event.is_set():
            conn: Optional[http.client.HTTPConnection] = None
            unimplemented = False
            got_data_frame = False
            try:
                conn, resp = self._ls_client.open_connect_stream(
                    self.METHOD, {}, timeout=TUNABLES.STREAM_READ_TIMEOUT_SEC
                )
                self._bind_conn(conn)
                if resp.status != 200:
                    raw_err = resp.read()
                    err_low = raw_err.decode("utf-8", errors="ignore").lower() if raw_err else ""
                    if resp.status in (404, 501) or "unimplemented" in err_low:
                        unimplemented = True
                    raise RuntimeError(f"Jetbox HTTP {resp.status}")

                self._set_connected(True)
                while not self._stop_event.is_set():
                    hdr = read_exact(resp, 5)
                    if not hdr:
                        break
                    flags, frame_len = hdr[0], struct.unpack(">I", hdr[1:5])[0]
                    if flags & 0x02:
                        if 0 < frame_len <= 65536:
                            end_buf = read_exact(resp, frame_len)
                            if end_buf:
                                end_obj = loads_json_buf(end_buf)
                                if isinstance(end_obj, dict) and isinstance(end_err := end_obj.get("error"), dict):
                                    code = str(end_err.get("code") or "").lower()
                                    if code in ("unimplemented", "not_found"):
                                        unimplemented = True
                        break
                    payload_buf = read_exact(resp, frame_len) if frame_len > 0 else bytearray(b"{}")
                    if payload_buf is None:
                        break
                    msg = loads_json_buf(payload_buf)
                    payload_buf = None
                    if not isinstance(msg, dict):
                        continue
                    if "error" in msg and not any(
                        k in msg for k in ("updates", "deletes", "trajectorySummaries", "updatedSummaries")
                    ):
                        err_obj = msg.get("error")
                        if isinstance(err_obj, dict) and str(err_obj.get("code") or "").lower() in ("unimplemented", "not_found"):
                            unimplemented = True
                        break

                    got_data_frame = True
                    fail_idx = 0
                    raw_updates = (
                        msg.get("updates")
                        if isinstance(msg.get("updates"), dict)
                        else (
                            msg.get("updatedSummaries")
                            if isinstance(msg.get("updatedSummaries"), dict)
                            else (
                                msg.get("trajectorySummaries")
                                if isinstance(msg.get("trajectorySummaries"), dict)
                                else {}
                            )
                        )
                    )
                    raw_deletes = (
                        msg.get("deletes")
                        if isinstance(msg.get("deletes"), list)
                        else (
                            msg.get("deletedConversationIds")
                            if isinstance(msg.get("deletedConversationIds"), list)
                            else []
                        )
                    )
                    deletes = [str(x).strip() for x in raw_deletes if isinstance(x, str) and x.strip()]
                    self._on_frame(raw_updates, deletes, msg)
            except Exception:
                pass
            finally:
                self._set_connected(False)
                self._bind_conn(None)
                if conn is not None:
                    _force_close_conn(conn)

            if self._stop_event.is_set():
                break
            if unimplemented:
                wait_s = TUNABLES.JETBOX_FALLBACK_POLL_SEC
            elif got_data_frame:
                wait_s = steps[0]
            else:
                wait_s = steps[min(fail_idx, len(steps) - 1)]
                fail_idx += 1
            self._stop_event.wait(timeout=wait_s)
