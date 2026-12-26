from __future__ import annotations

import hashlib
from collections import deque
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal, Slot


class VideoThumbnailController(QObject):
    """Decode one video frame at a time on Qt's GUI thread."""

    thumbnailReady = Signal(str, str)
    thumbnailFailed = Signal(str)

    def __init__(self, cache_root: Path, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._cache_root = cache_root
        self._queue: deque[tuple[str, Path]] = deque()
        self._queued_keys: set[str] = set()
        self._active: tuple[str, Path] | None = None
        self._seeked = False
        self._player = None
        self._sink = None
        self._media_player_type = None
        try:
            from PySide6.QtMultimedia import QMediaPlayer, QVideoSink

            self._media_player_type = QMediaPlayer
            self._player = QMediaPlayer(self)
            self._sink = QVideoSink(self)
        except (ImportError, OSError):
            return
        self._player.setVideoSink(self._sink)
        self._sink.videoFrameChanged.connect(self._frame_changed)
        self._player.mediaStatusChanged.connect(self._media_status_changed)
        self._player.errorOccurred.connect(self._player_error)
        self._timeout = QTimer(self)
        self._timeout.setSingleShot(True)
        self._timeout.setInterval(7000)
        self._timeout.timeout.connect(self._fail_active)

    @Slot(QUrl, str)
    def request(self, source: QUrl, key: str) -> None:
        if self._player is None:
            return
        path = Path(source.toLocalFile()).resolve() if source.isLocalFile() else None
        if not key or path is None or not path.is_file() or key in self._queued_keys:
            return
        self._queued_keys.add(key)
        self._queue.append((key, path))
        self._start_next()

    def cancel_source(self, path: Path) -> None:
        """Drop queued work and release handles for a retired preview."""
        removed = [key for key, source in self._queue if source == path]
        self._queue = deque((key, source) for key, source in self._queue if source != path)
        self._queued_keys.difference_update(removed)
        if self._active and self._active[1] == path:
            self._finish_active()

    def _start_next(self) -> None:
        if self._active is not None or not self._queue:
            return
        self._active = self._queue.popleft()
        self._seeked = False
        self._player.setSource(QUrl.fromLocalFile(str(self._active[1])))
        self._timeout.start()

    def _media_status_changed(self, status: object) -> None:
        if self._active is None or self._media_player_type is None:
            return
        media_status = self._media_player_type.MediaStatus
        if status in (media_status.InvalidMedia, media_status.NoMedia):
            self._fail_active()
            return
        if status in (
            media_status.LoadedMedia,
            media_status.BufferedMedia,
        ) and not self._seeked:
            self._seeked = True
            duration = max(0, self._player.duration())
            self._player.setPosition(max(0, min(5000, duration // 10)))
            self._player.play()

    def _frame_changed(self, frame: object) -> None:
        if self._active is None or not frame.isValid():
            return
        image = frame.toImage()
        if image.isNull():
            return
        rotation = frame.rotationAngle()
        degrees = int(getattr(rotation, "value", rotation))
        if degrees:
            from PySide6.QtGui import QTransform

            image = image.transformed(QTransform().rotate(degrees))
        if frame.mirrored():
            image = image.mirrored(True, False)
        key, _ = self._active
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
        output = self._cache_root / f"video-{digest}.png"
        scaled = image.scaled(
            640,
            360,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        if not scaled.save(str(output), "PNG"):
            self._fail_active()
            return
        self._finish_active()
        self.thumbnailReady.emit(key, output.as_uri())

    def _player_error(self, _error: object, _message: str) -> None:
        self._fail_active()

    def _fail_active(self) -> None:
        if self._active is None:
            return
        key = self._active[0]
        self._finish_active()
        self.thumbnailFailed.emit(key)

    def _finish_active(self) -> None:
        if self._active is None:
            return
        key = self._active[0]
        self._active = None
        self._timeout.stop()
        if self._player is not None:
            self._player.stop()
            self._player.setSource(QUrl())
        self._queued_keys.discard(key)
        QTimer.singleShot(0, self._start_next)
