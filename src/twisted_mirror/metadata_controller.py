from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Property, QObject, QUrl, Signal, Slot

from .metadata import MetadataDocument
from .host_formats import host_format
from .native_metadata import NativeMetadataDocument


def _path(value: QUrl | str) -> Path:
    url = value if isinstance(value, QUrl) else QUrl(str(value))
    return Path(url.toLocalFile() if url.isLocalFile() else str(value)).resolve()


class MetadataController(QObject):
    changed = Signal()
    messageRequested = Signal(str, str)
    saved = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self._document: MetadataDocument | NativeMetadataDocument | None = None
        self._selected = -1

    def _fail(self, title: str, exc: Exception) -> None:
        self.messageRequested.emit(title, str(exc))

    @Property(str, notify=changed)
    def sourcePath(self) -> str:
        return str(self._document.source_path) if self._document else ""

    @Property(str, notify=changed)
    def sourceUrl(self) -> str:
        return self._document.source_path.as_uri() if self._document else ""

    @Property(bool, notify=changed)
    def loaded(self) -> bool:
        return self._document is not None

    @Property(bool, notify=changed)
    def native(self) -> bool:
        return isinstance(self._document, NativeMetadataDocument)

    @Property(str, notify=changed)
    def formatLabel(self) -> str:
        return self._document.info.label if isinstance(self._document, NativeMetadataDocument) else "PNG/APNG"

    @Property(str, notify=changed)
    def readonlyReason(self) -> str:
        return self._document.read_only_reason if isinstance(self._document, NativeMetadataDocument) else ""

    @Property(str, notify=changed)
    def fileSuffix(self) -> str:
        return self._document.source_path.suffix.lstrip(".") if self._document else ""

    @Property("QVariantList", notify=changed)
    def fieldRows(self) -> list[dict[str, Any]]:
        return self._document.field_rows() if isinstance(self._document, NativeMetadataDocument) else []

    @Slot(str, str)
    def setField(self, key: str, value: str) -> None:
        try:
            if not isinstance(self._document, NativeMetadataDocument):
                raise ValueError("Choose a native host metadata field.")
            self._document.set_field(key, value)
            self.changed.emit()
        except Exception as exc:
            self._fail("Edit metadata", exc)

    @staticmethod
    def _open_document(path: Path):
        return MetadataDocument(path) if host_format(path) == "png" else NativeMetadataDocument(path)

    @Property(bool, notify=changed)
    def dirty(self) -> bool:
        return bool(self._document and self._document.dirty)

    @Property("QVariantList", notify=changed)
    def chunkRows(self) -> list[dict[str, Any]]:
        return self._document.rows() if self._document else []

    @Property(int, notify=changed)
    def selectedIndex(self) -> int:
        return self._selected

    @Property("QVariantMap", notify=changed)
    def selectedRow(self) -> dict[str, Any]:
        if not self._document or not 0 <= self._selected < len(self._document.chunks):
            return {}
        return self._document.row(self._selected)

    @Property("QVariantMap", notify=changed)
    def selectedText(self) -> dict[str, str]:
        if not self._document or self._selected < 0:
            return {}
        try:
            return self._document.text_value(self._selected)
        except Exception:  # noqa: BLE001 - QML boundary reports domain and I/O errors
            return {}

    @Slot(result=str)
    def selectedRawHex(self) -> str:
        if not self._document or self._selected < 0:
            return ""
        try:
            return self._document.raw_hex(self._selected)
        except Exception as exc:  # noqa: BLE001 - QML boundary reports errors
            self._fail("Open raw chunk", exc)
            return ""

    @Slot(QUrl)
    def openFile(self, url: QUrl) -> None:
        try:
            self._document = self._open_document(_path(url))
            self._selected = 0 if self._document.chunks else -1
            self.changed.emit()
        except Exception as exc:  # noqa: BLE001 - QML boundary reports errors
            self._document = None
            self._selected = -1
            self.changed.emit()
            self._fail("Metadata editor", exc)

    @Slot(int)
    def select(self, index: int) -> None:
        if self._document and 0 <= index < len(self._document.chunks):
            self._selected = index
            self.changed.emit()

    @Slot(str, str, str)
    def addText(self, type_name: str, keyword: str, text: str) -> None:
        try:
            if not self._document:
                raise ValueError("Open a PNG first.")
            self._document.add_text(type_name, keyword, text)
            self._selected = max(0, len(self._document.chunks) - 2)
            self.changed.emit()
        except Exception as exc:  # noqa: BLE001 - QML boundary reports errors
            self._fail("Add metadata", exc)

    @Slot(str, str)
    def updateSelectedText(self, keyword: str, text: str) -> None:
        try:
            if not self._document:
                raise ValueError("Open a PNG first.")
            self._document.edit_text(self._selected, keyword, text)
            self.changed.emit()
        except Exception as exc:  # noqa: BLE001 - QML boundary reports errors
            self._fail("Edit metadata", exc)

    @Slot(str)
    def updateSelectedRaw(self, hexadecimal: str) -> None:
        try:
            if not self._document:
                raise ValueError("Open a PNG first.")
            self._document.edit_raw(self._selected, hexadecimal)
            self.changed.emit()
        except Exception as exc:  # noqa: BLE001 - QML boundary reports errors
            self._fail("Edit chunk", exc)

    @Slot()
    def deleteSelected(self) -> None:
        try:
            if not self._document:
                raise ValueError("Open a PNG first.")
            self._document.delete(self._selected)
            self._selected = min(self._selected, len(self._document.chunks) - 1)
            self.changed.emit()
        except Exception as exc:  # noqa: BLE001 - QML boundary reports errors
            self._fail("Delete chunk", exc)

    @Slot(int)
    def moveSelected(self, delta: int) -> None:
        try:
            if not self._document:
                raise ValueError("Open a PNG first.")
            self._selected = self._document.move(self._selected, delta)
            self.changed.emit()
        except Exception as exc:  # noqa: BLE001 - QML boundary reports errors
            self._fail("Move chunk", exc)

    @Slot(QUrl)
    def exportSelected(self, url: QUrl) -> None:
        try:
            if not self._document:
                raise ValueError("Open a PNG first.")
            output = self._document.export_chunk(self._selected, _path(url))
            self.messageRequested.emit("Chunk exported", str(output))
        except Exception as exc:  # noqa: BLE001 - QML boundary reports errors
            self._fail("Export chunk", exc)

    @Slot(QUrl)
    def importChunk(self, url: QUrl) -> None:
        try:
            if not self._document:
                raise ValueError("Open a PNG first.")
            self._document.import_chunk(_path(url))
            self._selected = max(0, len(self._document.chunks) - 2)
            self.changed.emit()
        except Exception as exc:  # noqa: BLE001 - QML boundary reports errors
            self._fail("Import chunk", exc)

    @Slot(QUrl)
    def saveAs(self, url: QUrl) -> None:
        try:
            if not self._document:
                raise ValueError("Open a PNG first.")
            path = _path(url)
            if path == self._document.source_path:
                raise ValueError("Save As requires a distinct output file.")
            if isinstance(self._document, MetadataDocument) and path.suffix.lower() not in {".png", ".apng"}:
                raise ValueError("Use a .png or .apng output for this host.")
            output = self._document.save(path)
            self._document = self._open_document(output)
            self._selected = min(self._selected, len(self._document.chunks) - 1)
            self.changed.emit()
            self.saved.emit(str(output))
        except Exception as exc:  # noqa: BLE001 - QML boundary reports errors
            self._fail("Save metadata", exc)
