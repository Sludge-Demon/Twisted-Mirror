from __future__ import annotations

from twisted_mirror.target_model import TargetListModel


def _row(item_id: str, *, selected: bool = False) -> dict[str, object]:
    return {
        "itemIndex": 0,
        "itemId": item_id,
        "sourceKind": "target",
        "name": item_id,
        "detail": "",
        "kind": "image",
        "typeLabel": "Image",
        "thumbnail": "",
        "encrypted": False,
        "unlocked": True,
        "passwordAssigned": False,
        "status": "ready",
        "selected": selected,
    }


def test_stable_card_updates_do_not_reset_the_grid_model() -> None:
    model = TargetListModel()
    model.reset_rows([_row("one"), _row("two")])
    resets: list[bool] = []
    changes: list[bool] = []
    model.modelReset.connect(lambda: resets.append(True))
    model.dataChanged.connect(lambda *_args: changes.append(True))

    model.update_rows([_row("one", selected=True), _row("two")])
    assert not resets
    assert len(changes) == 1

    model.update_rows([_row("one"), _row("three")])
    assert len(resets) == 1
