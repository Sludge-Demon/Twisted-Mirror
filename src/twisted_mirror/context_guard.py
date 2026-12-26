"""Scoped protection against a viewer-return gesture reaching the TARGET grid."""
from __future__ import annotations

import os
import sys
import time

from PySide6.QtCore import QEvent, QObject, QPointF, Slot, Qt
from PySide6.QtGui import QContextMenuEvent
from PySide6.QtQuick import QQuickItem

from .settings import DEFAULT_RIGHT_CLICK_COOLDOWN_MS, normalize_right_click_cooldown_ms


class ContextGuard(QObject):
    """Start before deferring the return; hold for the configured interval."""

    def __init__(self, parent: QObject | None = None, *, cooldown_ms: int = DEFAULT_RIGHT_CLICK_COOLDOWN_MS):
        super().__init__(parent)
        self._pending = False
        self._deadline = 0.0
        self.set_cooldown_ms(cooldown_ms)

    def set_cooldown_ms(self, milliseconds: int) -> None:
        # A committed deadline belongs to the already-dispatched gesture.
        # Updating the setting affects only the next commit.
        self._cooldown_ms = normalize_right_click_cooldown_ms(milliseconds)

    @Slot()
    def begin(self) -> None:
        self._pending = True

    @Slot()
    def commit(self) -> None:
        self._deadline = time.monotonic() + self._cooldown_ms / 1000
        self._pending = False

    @Slot(result=bool)
    def isBlocked(self) -> bool:
        return self._pending or time.monotonic() < self._deadline


class TargetContextFilter(QObject):
    """Catch separately dispatched mouse context events before Qt Quick delivery.

    Manual Grid menus deliberately use the owned QML press/release pair. A
    Mouse-reason QContextMenuEvent (notably emitted by Windows on release even
    when the mouse event was accepted) is never an additional Grid gesture.
    Keyboard context events and all non-right mouse buttons are untouched.
    """

    def __init__(self, application, window, guard: ContextGuard):
        super().__init__(window)
        self._window = window
        self._guard = guard
        self._target = window.findChild(QQuickItem, "targetRightGesture")
        self._popouts = tuple(
            window.findChild(QObject, name) for name in ("focusWindow", "independentImage")
        )
        self._blocked_right_down = False
        self._trace = bool(os.environ.get("TWISTED_MIRROR_CONTEXT_TRACE"))
        application.installEventFilter(self)

    def _inside_target(self, position) -> bool:
        target = self._target
        if not target or not target.isVisible() or not target.isEnabled():
            return False
        if not self._window.property("contextInputScopeActive"):
            return False
        point = target.mapFromScene(QPointF(position))
        return 0 <= point.x() < target.width() and 0 <= point.y() < target.height()

    def _consume(self, event, reason: str) -> bool:
        if self._trace:
            print(f"[context-gesture] {time.monotonic():.6f} {event.type().name} "
                  f"{reason}", file=sys.stderr, flush=True)
        event.accept()
        return True

    def eventFilter(self, watched, event) -> bool:
        kind = event.type()
        main = watched is self._window
        popout = any(watched is popup for popup in self._popouts if popup is not None)
        if not main and not popout:
            return False

        if kind == QEvent.Type.ContextMenu:
            if event.reason() == QContextMenuEvent.Reason.Mouse and (
                popout or (main and self._inside_target(event.pos()))
            ):
                return self._consume(event, "mouse context event")
            return False

        if not main or kind not in (
            QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick,
            QEvent.Type.MouseButtonRelease,
        ) or event.button() != Qt.MouseButton.RightButton:
            return False

        blocked = (
            self._guard.isBlocked()
            and self._window.property("targetGridActive")
            and self._inside_target(event.position())
        )
        if kind == QEvent.Type.MouseButtonRelease:
            # A press swallowed at 450 ms must not become a valid release at
            # 550 ms, even if the pointer has since left the viewport.
            if self._blocked_right_down or blocked:
                self._blocked_right_down = False
                return self._consume(event, "blocked right release")
        elif blocked or (kind == QEvent.Type.MouseButtonDblClick and self._blocked_right_down):
            self._blocked_right_down = True
            return self._consume(event, "blocked right press")
        else:
            # A genuinely new press supersedes an orphaned swallowed press.
            self._blocked_right_down = False
        return False


def install_target_context_filter(application, window, guard: ContextGuard) -> TargetContextFilter:
    # Parent ownership plus the caller's reference covers the full app lifetime.
    return TargetContextFilter(application, window, guard)
