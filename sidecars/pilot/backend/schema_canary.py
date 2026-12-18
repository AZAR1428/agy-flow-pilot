#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Runtime schema canary detecting unexpected LS status enums or structural drift."""

from __future__ import annotations

import threading
from typing import Any

from .proto_utils import short_run_status

KNOWN_RUN_STATUSES = frozenset(
    {
        "",
        "UNSPECIFIED",
        "IDLE",
        "RUNNING",
        "WAITING_FOR_USER",
        "QUEUED",
        "BUSY",
        "CANCELING",
        "CANCELLING",
        "CANCELED",
        "CANCELLED",
        "DONE",
        "COMPLETED",
        "ERROR",
        "FAILED",
        "ABORTED",
        "PAUSED",
    }
)

KNOWN_STEP_STATUSES = frozenset(
    {
        "",
        "UNSPECIFIED",
        "PENDING",
        "RUNNING",
        "GENERATING",
        "DONE",
        "WAITING",
        "WAITING_FOR_USER",
        "CANCELED",
        "CANCELLED",
        "ERROR",
        "FAILED",
        "SKIPPED",
        "QUEUED",
        "CLEARED",
        "INVALID",
        "INTERRUPTED",
    }
)

SUMMARY_CORE_FIELDS = (
    "status",
    "stepCount",
    "lastModifiedTime",
    "createdTime",
    "summary",
    "trajectoryMetadata",
    "annotations",
    "waitingSteps",
)

KNOWN_AGENT_UPDATE_FIELDS = frozenset(
    {
        "conversationId",
        "trajectoryId",
        "status",
        "executorLoopStatus",
        "executableStatus",
        "executionStatus",
        "executorMetadata",
        "fullyIdle",
        "contextWindowUsage",
        "compactionInfo",
        "backgroundTasksUpdate",
        "mainTrajectoryUpdate",
        "artifactSnapshotsUpdate",
        "accumulatedSectionsUpdate",
        "turnsUpdate",
        "waitingSteps",
    }
)

KNOWN_MAIN_TRAJECTORY_UPDATE_FIELDS = frozenset(
    {
        "stepsUpdate",
        "generatorMetadatasUpdate",
        "generatorMetadataUpdate",
        "generatorMetadata",
        "executorMetadatasUpdate",
        "trajectoryType",
        "metadata",
        "lastStepType",
        "lastStepError",
        "status",
        "waitingSteps",
        "fullyIdle",
        "killed",
        "parentReferences",
        "accumulatedSectionsUpdate",
        "turnsUpdate",
    }
)


class SchemaCanary:
    """Thread-safe passive observer that surfaces schema drift without disrupting telemetry."""

    MAX_WARNINGS = 32

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._warnings: list[str] = []
        self._warning_set: set[str] = set()

    def _record(self, warning: str) -> None:
        w = (warning or "").strip()
        if not w:
            return
        with self._lock:
            if w in self._warning_set:
                return
            if len(self._warnings) >= self.MAX_WARNINGS:
                dropped = self._warnings.pop(0)
                self._warning_set.discard(dropped)
            self._warnings.append(w)
            self._warning_set.add(w)

    def observe_agent_update(self, upd: Any) -> None:
        if not isinstance(upd, dict):
            self._record("agent_update_non_dict")
            return
        for field in ("status", "executorLoopStatus", "executableStatus"):
            raw = upd.get(field)
            if isinstance(raw, str) and raw.strip():
                short = short_run_status(raw)
                if short not in KNOWN_RUN_STATUSES:
                    self._record(f"unknown_{field}:{raw.strip()[:64]}")
        for opt_top_dict in ("executionStatus", "accumulatedSectionsUpdate", "turnsUpdate", "artifactSnapshotsUpdate"):
            if opt_top_dict in upd and upd[opt_top_dict] is not None and not isinstance(upd[opt_top_dict], dict):
                self._record(f"unexpected_{opt_top_dict}_type")
        if "mainTrajectoryUpdate" in upd and upd["mainTrajectoryUpdate"] is not None:
            mtu = upd["mainTrajectoryUpdate"]
            if not isinstance(mtu, dict):
                self._record("unexpected_mainTrajectoryUpdate_type")
                return
            for opt_dict_field in ("executorMetadatasUpdate", "accumulatedSectionsUpdate", "turnsUpdate"):
                if opt_dict_field in mtu and mtu[opt_dict_field] is not None and not isinstance(mtu[opt_dict_field], dict):
                    self._record(f"unexpected_{opt_dict_field}_type")
            su = mtu.get("stepsUpdate")
            if isinstance(su, dict) and isinstance(steps := su.get("steps"), list):
                # Inspect only the tail window so large snapshots stay O(1)
                for st in steps[-6:]:
                    if not isinstance(st, dict):
                        continue
                    raw_st = st.get("status")
                    if isinstance(raw_st, str) and raw_st.strip():
                        short_st = short_run_status(raw_st)
                        if short_st not in KNOWN_STEP_STATUSES:
                            self._record(f"unknown_step_status:{raw_st.strip()[:64]}")

    def observe_trajectory_summary(self, cid: str, summary: Any) -> None:
        if not isinstance(summary, dict):
            self._record(f"summary_non_dict:{cid[:16]}")
            return
        raw = summary.get("status")
        if isinstance(raw, str) and raw.strip():
            short = short_run_status(raw)
            if short not in KNOWN_RUN_STATUSES:
                self._record(f"unknown_summary_status:{raw.strip()[:64]}")
        if summary and not any(k in summary for k in SUMMARY_CORE_FIELDS):
            self._record("summary_missing_core_fields")

    def observe_jetbox_frame(self, frame: Any) -> None:
        if not isinstance(frame, dict):
            self._record("jetbox_frame_non_dict")
            return
        if frame and not any(k in frame for k in ("updates", "deletes", "error", "listingPermissionDenied")):
            self._record("jetbox_unexpected_frame_keys")

    def snapshot(self, jetbox_active: bool = False) -> dict[str, Any]:
        with self._lock:
            warnings_copy = list(self._warnings)
        return {
            "degraded": bool(warnings_copy),
            "warnings": warnings_copy,
            "jetboxActive": bool(jetbox_active),
        }

    def reset(self) -> None:
        with self._lock:
            self._warnings.clear()
            self._warning_set.clear()
