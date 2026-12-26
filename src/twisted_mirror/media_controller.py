from __future__ import annotations

import os
import tempfile
from pathlib import Path

from PySide6.QtCore import Property, QObject, QUrl, Signal, Slot

from .errors import TwistedMirrorError
from .media_files import (
    read_epub_document,
    read_fb2_document,
    read_rtf_document,
    read_text_document,
    target_extension,
)

_MAX_INTERNAL_TEXT_BYTES = 64 * 1024 * 1024


def _local_path(value: QUrl | str) -> Path:
    url = value if isinstance(value, QUrl) else QUrl(str(value))
    path = url.toLocalFile() if url.isLocalFile() else str(value)
    return Path(path).expanduser().resolve()


class MediaController(QObject):
    """Document loading, safe text saving, and desktop-app handoff."""

    documentChanged = Signal()
    messageRequested = Signal(str, str)
    documentSaved = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self._source_path: Path | None = None
        self._title = ""
        self._content = ""
        self._encoding = ""
        self._newline_style = ""
        self._editable = False
        self._kind = ""
        self._chapters: list[tuple[str, str]] = []
        self._chapter_index = 0

    @Property(str, notify=documentChanged)
    def title(self) -> str:
        return self._title

    @Property(str, notify=documentChanged)
    def content(self) -> str:
        return self._content

    @Property(str, notify=documentChanged)
    def encoding(self) -> str:
        return self._encoding

    @Property(str, notify=documentChanged)
    def newlineStyle(self) -> str:
        return self._newline_style

    @Property(bool, notify=documentChanged)
    def editable(self) -> bool:
        return self._editable

    @Property(str, notify=documentChanged)
    def kind(self) -> str:
        return self._kind

    @Property("QVariantList", notify=documentChanged)
    def chapterTitles(self) -> list[str]:
        return [item[0] for item in self._chapters]

    @Property(int, notify=documentChanged)
    def chapterIndex(self) -> int:
        return self._chapter_index

    @Property(str, notify=documentChanged)
    def sourceUrl(self) -> str:
        return self._source_path.as_uri() if self._source_path else ""

    @Slot()
    def clearDocument(self) -> None:
        self._source_path = None
        self._title = self._content = self._encoding = self._newline_style = self._kind = ""
        self._editable = False
        self._chapters = []
        self._chapter_index = 0
        self.documentChanged.emit()

    @Slot(QUrl, result=bool)
    def openDocument(self, url: QUrl) -> bool:
        try:
            path = _local_path(url)
            if not path.is_file():
                raise TwistedMirrorError("The revealed document is no longer available.")
            suffix = target_extension(path)
            if suffix in {".epub", ".fb2", ".fb2.zip"}:
                document = (
                    read_epub_document(path)
                    if suffix == ".epub"
                    else read_fb2_document(path)
                )
                chapters = [(chapter.title, chapter.text) for chapter in document.chapters]
                self._title = document.title or path.name
                self._encoding = "EPUB" if suffix == ".epub" else "FB2"
                self._newline_style = "Reflowed"
                self._editable = False
                self._kind = "ebook"
                self._chapters = chapters
                self._chapter_index = 0
                self._content = chapters[0][1]
            elif suffix == ".rtf":
                document = read_rtf_document(path)
                self._title = path.name
                self._content = document.text
                self._encoding = document.encoding
                self._newline_style = document.newline_style
                self._editable = False
                self._kind = "rtf"
                self._chapters = []
                self._chapter_index = 0
            else:
                document = read_text_document(path, _MAX_INTERNAL_TEXT_BYTES)
                self._title = path.name
                self._content = document.text
                self._encoding = document.encoding
                self._newline_style = document.newline_style
                self._editable = True
                self._kind = "text"
                self._chapters = []
                self._chapter_index = 0
            self._source_path = path
            self.documentChanged.emit()
            return True
        except (OSError, UnicodeError, TwistedMirrorError) as exc:
            self.messageRequested.emit("Open document", str(exc))
            return False

    @Slot(int)
    def selectChapter(self, index: int) -> None:
        if not 0 <= index < len(self._chapters):
            return
        self._chapter_index = index
        self._content = self._chapters[index][1]
        self.documentChanged.emit()

    @Slot(QUrl, str, result=bool)
    def saveDocumentCopy(self, url: QUrl, text: str) -> bool:
        if not self._editable or self._source_path is None:
            self.messageRequested.emit(
                "Save document", "This document is read-only inside Twisted Mirror."
            )
            return False
        try:
            output = _local_path(url)
            if not output.parent.is_dir():
                raise TwistedMirrorError("The selected destination folder does not exist.")
            value = text
            if self._newline_style == "CRLF":
                value = text.replace("\r\n", "\n").replace("\n", "\r\n")
            elif self._newline_style == "CR":
                value = text.replace("\r\n", "\n").replace("\n", "\r")
            data = value.encode(self._encoding or "utf-8")
            descriptor, temporary_name = tempfile.mkstemp(
                prefix=f".{output.name}.", suffix=".tmp", dir=output.parent
            )
            temporary = Path(temporary_name)
            try:
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, output)
            finally:
                temporary.unlink(missing_ok=True)
            self.documentSaved.emit(str(output))
            return True
        except (LookupError, OSError, UnicodeError, TwistedMirrorError) as exc:
            self.messageRequested.emit("Save document", str(exc))
            return False

    @Slot(QUrl, result=bool)
    def openExternal(self, url: QUrl) -> bool:
        path = _local_path(url)
        if not path.is_file():
            self.messageRequested.emit("Open externally", "The target file is unavailable.")
            return False
        try:
            from PySide6.QtGui import QDesktopServices

            accepted = bool(QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))))
        except (ImportError, RuntimeError) as exc:
            self.messageRequested.emit("Open externally", str(exc))
            return False
        if not accepted:
            self.messageRequested.emit(
                "Open externally",
                "The operating system did not accept the request. Check the file association.",
            )
        return accepted
