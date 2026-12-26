from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from threading import Event

from .errors import OperationCancelledError


@dataclass(frozen=True)
class ProgressUpdate:
    phase: str
    current: int = 0
    total: int = 0
    message: str = ""
    tone: str = "blue"


class OperationContext:
    """Small, thread-safe progress and cancellation channel for worker jobs."""

    def __init__(
        self, callback: Callable[[ProgressUpdate], None] | None = None
    ) -> None:
        self._cancelled = Event()
        self._callback = callback

    def cancel(self) -> None:
        self._cancelled.set()

    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    def check_cancelled(self) -> None:
        if self.cancelled:
            raise OperationCancelledError("Operation cancelled.")

    def report(
        self,
        phase: str,
        current: int = 0,
        total: int = 0,
        message: str = "",
        tone: str = "blue",
    ) -> None:
        self.check_cancelled()
        if self._callback is not None:
            self._callback(ProgressUpdate(phase, current, total, message, tone))
