from __future__ import annotations

from typing import Any

from PySide6.QtCore import QAbstractListModel, QModelIndex, Qt


class TargetListModel(QAbstractListModel):
    """Atomic QML model for pending targets and embedded capsule cards."""

    _ROLE_NAMES = (
        "itemIndex",
        "itemId",
        "sourceKind",
        "name",
        "detail",
        "kind",
        "typeLabel",
        "thumbnail",
        "encrypted",
        "unlocked",
        "revealed",
        "passwordAssigned",
        "status",
        "selected",
        "partiallySelected",
        "revealToken",
        "revealEffect",
    )
    _ROLES = {
        Qt.UserRole + offset: name.encode("utf-8")
        for offset, name in enumerate(_ROLE_NAMES, start=1)
    }
    _ROLE_BY_NUMBER = {
        number: name.decode("utf-8") for number, name in _ROLES.items()
    }

    def __init__(self) -> None:
        super().__init__()
        self._rows: list[dict[str, Any]] = []
        self.order_epoch = 0

    def roleNames(self) -> dict[int, bytes]:  # noqa: N802 - Qt API
        return self._ROLES

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: B008, N802
        return 0 if parent.isValid() else len(self._rows)

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole) -> Any:
        if not index.isValid() or not 0 <= index.row() < len(self._rows):
            return None
        name = self._ROLE_BY_NUMBER.get(role)
        return self._rows[index.row()].get(name) if name else None

    def row_snapshot(self, row: int) -> dict[str, Any]:
        return dict(self._rows[row]) if 0 <= row < len(self._rows) else {}

    def row_for_token(self, token: str) -> int:
        return next((i for i, row in enumerate(self._rows) if row.get("itemId") == token), -1)

    def reset_rows(self, rows: list[dict[str, Any]]) -> None:
        self.order_epoch += 1
        self.beginResetModel()
        self._rows = [dict(row) for row in rows]
        self.endResetModel()

    def update_rows(self, rows: list[dict[str, Any]]) -> None:
        """Update stable cards without resetting GridView's scroll position."""

        incoming = [dict(row) for row in rows]
        old_ids = [row.get("itemId") for row in self._rows]
        new_ids = [row.get("itemId") for row in incoming]
        if len(incoming) != len(self._rows) or old_ids != new_ids:
            self.reset_rows(incoming)
            return
        role_number = {
            name.decode("utf-8"): number for number, name in self._ROLES.items()
        }
        for row_number, (old, new) in enumerate(zip(self._rows, incoming, strict=True)):
            changed = [
                role_number[name]
                for name in self._ROLE_NAMES
                if old.get(name) != new.get(name)
            ]
            if not changed:
                continue
            self._rows[row_number] = new
            model_index = self.index(row_number, 0)
            self.dataChanged.emit(model_index, model_index, changed)
