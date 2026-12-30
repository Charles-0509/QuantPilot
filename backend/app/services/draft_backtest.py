from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import uuid4

from app.models import utcnow

DEFAULT_TTL_SECONDS = 30 * 60
DEFAULT_MAX_ENTRIES_PER_USER = 10
DEFAULT_MAX_CONCURRENT_PER_USER = 2


class DraftBacktestConcurrencyError(RuntimeError):
    """Raised when a user exceeds the concurrent ephemeral draft backtest cap."""


@dataclass
class DraftBacktestEntry:
    id: str
    user_id: int
    status: str
    parameters: dict[str, Any]
    created_at: datetime
    updated_monotonic: float
    metrics: dict[str, Any] = field(default_factory=dict)
    equity_curve: list[dict[str, Any]] = field(default_factory=list)
    benchmark_curve: list[dict[str, Any]] = field(default_factory=list)
    trade_count: int = 0
    warnings: list[str] = field(default_factory=list)
    error: str | None = None
    completed_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "status": self.status,
            "parameters": self.parameters,
            "metrics": self.metrics,
            "equity_curve": self.equity_curve,
            "benchmark_curve": self.benchmark_curve,
            "trade_count": self.trade_count,
            "warnings": self.warnings,
            "error": self.error,
            "created_at": self.created_at,
            "completed_at": self.completed_at,
        }


class DraftBacktestStore:
    """Short-lived per-user bounded memory store for ephemeral draft backtests."""

    def __init__(
        self,
        *,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
        max_entries_per_user: int = DEFAULT_MAX_ENTRIES_PER_USER,
        max_concurrent_per_user: int = DEFAULT_MAX_CONCURRENT_PER_USER,
    ) -> None:
        self.ttl_seconds = ttl_seconds
        self.max_entries_per_user = max_entries_per_user
        self.max_concurrent_per_user = max_concurrent_per_user
        self._lock = threading.Lock()
        self._by_user: dict[int, dict[str, DraftBacktestEntry]] = {}

    def _prune_locked(self, user_id: int, now_mono: float) -> dict[str, DraftBacktestEntry]:
        entries = self._by_user.get(user_id)
        if not entries:
            return {}
        expired = [
            draft_id
            for draft_id, entry in entries.items()
            if entry.status in ("completed", "failed")
            and (now_mono - entry.updated_monotonic) >= self.ttl_seconds
        ]
        for draft_id in expired:
            entries.pop(draft_id, None)
        if not entries:
            self._by_user.pop(user_id, None)
            return {}
        return entries

    def create_job(self, user_id: int, parameters: dict[str, Any]) -> dict[str, Any]:
        now_mono = time.monotonic()
        with self._lock:
            entries = self._prune_locked(user_id, now_mono)
            active_count = sum(
                1 for entry in entries.values() if entry.status in ("queued", "running")
            )
            if active_count >= self.max_concurrent_per_user:
                raise DraftBacktestConcurrencyError(
                    f"同时最多运行 {self.max_concurrent_per_user} 个草稿回测，请等待当前任务完成"
                )
            if user_id not in self._by_user:
                self._by_user[user_id] = {}
            user_entries = self._by_user[user_id]
            if len(user_entries) >= self.max_entries_per_user:
                removable = sorted(
                    (
                        entry
                        for entry in user_entries.values()
                        if entry.status in ("completed", "failed")
                    ),
                    key=lambda item: item.updated_monotonic,
                )
                while len(user_entries) >= self.max_entries_per_user and removable:
                    oldest = removable.pop(0)
                    user_entries.pop(oldest.id, None)
            draft_id = str(uuid4())
            entry = DraftBacktestEntry(
                id=draft_id,
                user_id=user_id,
                status="queued",
                parameters=parameters,
                created_at=utcnow(),
                updated_monotonic=now_mono,
            )
            user_entries[draft_id] = entry
            return entry.to_dict()

    def mark_running(self, user_id: int, draft_id: str) -> bool:
        with self._lock:
            entry = self._by_user.get(user_id, {}).get(draft_id)
            if entry is None:
                return False
            entry.status = "running"
            entry.updated_monotonic = time.monotonic()
            return True

    def mark_completed(
        self,
        user_id: int,
        draft_id: str,
        *,
        metrics: dict[str, Any],
        equity_curve: list[dict[str, Any]],
        benchmark_curve: list[dict[str, Any]],
        trade_count: int,
        warnings: list[str],
    ) -> bool:
        with self._lock:
            entry = self._by_user.get(user_id, {}).get(draft_id)
            if entry is None:
                return False
            entry.status = "completed"
            entry.metrics = metrics
            entry.equity_curve = equity_curve
            entry.benchmark_curve = benchmark_curve
            entry.trade_count = trade_count
            entry.warnings = warnings
            entry.error = None
            entry.completed_at = utcnow()
            entry.updated_monotonic = time.monotonic()
            return True

    def mark_failed(self, user_id: int, draft_id: str, error: str) -> bool:
        with self._lock:
            entry = self._by_user.get(user_id, {}).get(draft_id)
            if entry is None:
                return False
            entry.status = "failed"
            entry.error = error
            entry.completed_at = utcnow()
            entry.updated_monotonic = time.monotonic()
            return True

    def get_job(self, user_id: int, draft_id: str) -> dict[str, Any] | None:
        now_mono = time.monotonic()
        with self._lock:
            entries = self._prune_locked(user_id, now_mono)
            entry = entries.get(draft_id)
            return entry.to_dict() if entry is not None else None

    def clear(self) -> None:
        with self._lock:
            self._by_user.clear()


draft_backtest_store = DraftBacktestStore()
