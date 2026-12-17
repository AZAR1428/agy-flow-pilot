#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""RFC 6902 JSON Patch engine, ring-buffered SSE snapshot/patch publisher, and lightweight CommandBus."""

from __future__ import annotations

import copy
import json
import queue
import threading
import time
from collections import OrderedDict
from typing import Any, Optional

from .tunables import TUNABLES


def _escape_ptr(token: str) -> str:
    return token.replace("~", "~0").replace("/", "~1")


def _unescape_ptr(token: str) -> str:
    return token.replace("~1", "/").replace("~0", "~")


def _split_pointer(path: str) -> list[str]:
    if not path:
        return []
    if not path.startswith("/"):
        raise ValueError(f"Invalid JSON Pointer (must start with '/'): {path!r}")
    return [_unescape_ptr(seg) for seg in path[1:].split("/")]


def _same_value(a: Any, b: Any) -> bool:
    if type(a) is not type(b):
        # Distinguish bool from int in Python where True == 1
        if isinstance(a, bool) or isinstance(b, bool):
            return False
    return a == b


def _diff_node(old: Any, new: Any, path: str, ops: list[dict[str, Any]]) -> None:
    if _same_value(old, new):
        return

    if isinstance(old, dict) and isinstance(new, dict):
        for k in old:
            if k not in new:
                ops.append({"op": "remove", "path": f"{path}/{_escape_ptr(str(k))}"})
        for k, v in new.items():
            child_path = f"{path}/{_escape_ptr(str(k))}"
            if k not in old:
                ops.append({"op": "add", "path": child_path, "value": copy.deepcopy(v)})
            else:
                _diff_node(old[k], v, child_path, ops)
        return

    if isinstance(old, list) and isinstance(new, list):
        common = min(len(old), len(new))
        for idx in range(common):
            _diff_node(old[idx], new[idx], f"{path}/{idx}", ops)
        if len(new) > len(old):
            for idx in range(common, len(new)):
                ops.append({"op": "add", "path": f"{path}/-", "value": copy.deepcopy(new[idx])})
        elif len(old) > len(new):
            for idx in range(len(old) - 1, len(new) - 1, -1):
                ops.append({"op": "remove", "path": f"{path}/{idx}"})
        return

    ops.append({"op": "replace", "path": path, "value": copy.deepcopy(new)})


def compute_json_patch(old: Any, new: Any) -> list[dict[str, Any]]:
    """Compute a minimal deterministic RFC 6902 JSON Patch transforming old into new."""
    ops: list[dict[str, Any]] = []
    _diff_node(old, new, "", ops)
    return ops


def _resolve_parent(root: Any, tokens: list[str]) -> tuple[Any, str]:
    cur = root
    for seg in tokens[:-1]:
        if isinstance(cur, dict):
            cur = cur[seg]
        elif isinstance(cur, list):
            cur = cur[int(seg)]
        else:
            raise ValueError(f"Cannot traverse non-container at token {seg!r}")
    return cur, tokens[-1]


def apply_json_patch(doc: Any, ops: list[dict[str, Any]]) -> Any:
    """Apply RFC 6902 JSON Patch operations to a deep copy of doc and return the updated document."""
    result = copy.deepcopy(doc)
    for op_obj in ops:
        op = str(op_obj.get("op") or "").strip().lower()
        path = str(op_obj.get("path") or "")
        tokens = _split_pointer(path)

        if op == "replace":
            val = copy.deepcopy(op_obj.get("value"))
            if not tokens:
                result = val
                continue
            parent, key = _resolve_parent(result, tokens)
            if isinstance(parent, dict):
                parent[key] = val
            elif isinstance(parent, list):
                parent[int(key)] = val
            else:
                raise ValueError(f"Cannot replace on non-container for path {path!r}")

        elif op == "add":
            val = copy.deepcopy(op_obj.get("value"))
            if not tokens:
                result = val
                continue
            parent, key = _resolve_parent(result, tokens)
            if isinstance(parent, dict):
                parent[key] = val
            elif isinstance(parent, list):
                if key == "-":
                    parent.append(val)
                else:
                    idx = int(key)
                    if idx == len(parent):
                        parent.append(val)
                    else:
                        parent.insert(idx, val)
            else:
                raise ValueError(f"Cannot add on non-container for path {path!r}")

        elif op == "remove":
            if not tokens:
                result = None
                continue
            parent, key = _resolve_parent(result, tokens)
            if isinstance(parent, dict):
                parent.pop(key, None)
            elif isinstance(parent, list):
                parent.pop(int(key))
            else:
                raise ValueError(f"Cannot remove on non-container for path {path!r}")

        elif op == "test":
            expected = op_obj.get("value")
            if not tokens:
                actual = result
            else:
                parent, key = _resolve_parent(result, tokens)
                actual = parent[key] if isinstance(parent, dict) else parent[int(key)]
            if not _same_value(actual, expected):
                raise ValueError(f"JSON Patch test failed at {path!r}")

        else:
            raise ValueError(f"Unsupported JSON Patch op: {op!r}")

    return result


class JsonPatchPublisher:
    """Maintains per-mode snapshot ring buffers and decides between incremental patch vs full snapshot."""

    def __init__(
        self,
        ring_size: int = TUNABLES.SSE_RING_BUFFER_SIZE,
        max_patch_ratio: float = TUNABLES.SSE_PATCH_MAX_RATIO,
        max_modes: int = 16,
    ) -> None:
        self._lock = threading.Lock()
        self._ring_size = max(2, int(ring_size))
        self._max_patch_ratio = float(max_patch_ratio)
        self._max_modes = max(4, int(max_modes))
        self._buffers: OrderedDict[str, OrderedDict[int, tuple[dict[str, Any], int]]] = OrderedDict()

    def record(self, mode: str, rev: int, doc: dict[str, Any]) -> int:
        raw_len = len(json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        snap = copy.deepcopy(doc)
        with self._lock:
            ring = self._buffers.get(mode)
            if ring is None:
                ring = OrderedDict()
                self._buffers[mode] = ring
            else:
                self._buffers.move_to_end(mode)
            ring[int(rev)] = (snap, raw_len)
            ring.move_to_end(int(rev))
            while len(ring) > self._ring_size:
                ring.popitem(last=False)
            while len(self._buffers) > self._max_modes:
                self._buffers.popitem(last=False)
        return raw_len

    def has_rev(self, mode: str, rev: int) -> bool:
        with self._lock:
            ring = self._buffers.get(mode)
            return bool(ring is not None and int(rev) in ring)

    def publish(
        self,
        mode: str,
        rev: int,
        doc: dict[str, Any],
        client_rev: Optional[int] = None,
    ) -> dict[str, Any]:
        """Produce either an SSE 'snapshot' or 'patch' event dict for a client at client_rev."""
        rev_int = int(rev)
        full_bytes = self.record(mode, rev_int, doc)

        if client_rev is None or int(client_rev) <= 0 or int(client_rev) == rev_int:
            return {"event": "snapshot", "id": rev_int, "rev": rev_int, "data": doc}

        base_rev = int(client_rev)
        with self._lock:
            ring = self._buffers.get(mode)
            entry = ring.get(base_rev) if ring is not None else None
            base_doc = entry[0] if entry is not None else None

        if base_doc is None:
            return {"event": "snapshot", "id": rev_int, "rev": rev_int, "data": doc}

        ops = compute_json_patch(base_doc, doc)
        patch_data = {"baseRev": base_rev, "rev": rev_int, "ops": ops}
        patch_bytes = len(json.dumps(patch_data, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        if full_bytes > 0 and patch_bytes >= (full_bytes * self._max_patch_ratio):
            return {"event": "snapshot", "id": rev_int, "rev": rev_int, "data": doc}
        return {"event": "patch", "id": rev_int, "rev": rev_int, "data": patch_data}

    @staticmethod
    def format_sse_event(ev: dict[str, Any]) -> bytes:
        data_json = json.dumps(ev["data"], ensure_ascii=False, separators=(",", ":"))
        return f"id: {int(ev['id'])}\nevent: {ev['event']}\ndata: {data_json}\n\n".encode("utf-8")


class CommandBus:
    """Zero-polling SSE command channel (/api/cmd <-> POST /api/focus) for sidebar bridge navigation."""

    def __init__(self, max_queue_size: int = 32) -> None:
        self._lock = threading.Lock()
        self._seq = 0
        self._closing = False
        self._max_queue_size = max(4, int(max_queue_size))
        self._subscribers: set[queue.Queue[Optional[dict[str, Any]]]] = set()

    def subscribe(self) -> Optional[queue.Queue[Optional[dict[str, Any]]]]:
        with self._lock:
            if self._closing:
                return None
            q: queue.Queue[Optional[dict[str, Any]]] = queue.Queue(maxsize=self._max_queue_size)
            self._subscribers.add(q)
            return q

    def unsubscribe(self, q: queue.Queue[Optional[dict[str, Any]]]) -> None:
        with self._lock:
            self._subscribers.discard(q)

    def broadcast_focus(self, conversation_id: str, target_type: str = "conversation") -> dict[str, Any]:
        cid = (conversation_id or "").strip()
        if not cid:
            raise ValueError("conversationId is required")
        t_type = "swarm" if str(target_type or "").strip().lower() == "swarm" else "conversation"
        with self._lock:
            self._seq += 1
            seq = self._seq
            event: dict[str, Any] = {
                "seq": seq,
                "targetType": t_type,
                "conversationId": cid,
                "ts": round(time.time(), 3),
            }
            subs = list(self._subscribers)
        delivered = 0
        for q in subs:
            try:
                if q.full():
                    try:
                        q.get_nowait()
                    except queue.Empty:
                        pass
                q.put_nowait(event)
                delivered += 1
            except Exception:
                pass
        return {"ok": True, "deliveredListeners": delivered, "seq": seq}

    def close_all(self) -> None:
        with self._lock:
            self._closing = True
            subs = list(self._subscribers)
            self._subscribers.clear()
        for q in subs:
            try:
                while q.full():
                    q.get_nowait()
                q.put_nowait(None)
            except Exception:
                pass

    @staticmethod
    def format_focus_sse(event: dict[str, Any]) -> bytes:
        data_json = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
        return f"id: {int(event['seq'])}\nevent: focus\ndata: {data_json}\n\n".encode("utf-8")
