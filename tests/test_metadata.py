from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from twisted_mirror.capsule import inspect_capsules
from twisted_mirror.metadata import MetadataDocument
from twisted_mirror.models import BuildOptions
from twisted_mirror.operations import embed_image
from twisted_mirror.png_chunks import scan_png


def test_metadata_editor_adds_and_edits_text_without_reencoding_pixels(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.png"
    output = tmp_path / "edited.png"
    Image.new("RGBA", (35, 29), (20, 70, 110, 230)).save(source)
    original = scan_png(source)
    original_idat = [
        source.read_bytes()[item.start : item.end]
        for item in original.chunks
        if item.type_code == b"IDAT"
    ]

    document = MetadataDocument(source)
    document.add_text("iTXt", "Description", "Mirror metadata ✓")
    row_index = len(document.chunks) - 2
    document.edit_text(row_index, "Description", "Updated metadata ✓")
    document.save(output)

    edited = scan_png(output)
    edited_bytes = output.read_bytes()
    edited_idat = [
        edited_bytes[item.start : item.end]
        for item in edited.chunks
        if item.type_code == b"IDAT"
    ]
    assert edited_idat == original_idat
    reopened = MetadataDocument(output)
    text_rows = [row for row in reopened.rows() if row["keyword"] == "Description"]
    assert len(text_rows) == 1
    assert reopened.text_value(text_rows[0]["index"])["text"] == "Updated metadata ✓"


def test_metadata_editor_protects_capsule_chunks_and_reserved_names(
    tmp_path: Path,
) -> None:
    host = tmp_path / "host.png"
    target = tmp_path / "target.png"
    embedded = tmp_path / "host-twm.png"
    Image.new("RGB", (30, 30), "navy").save(host)
    Image.new("RGB", (12, 14), "gold").save(target)
    embed_image(
        host,
        target,
        embedded,
        BuildOptions(profile="private_text", chunk_text_bytes=64 * 1024),
    )
    document = MetadataDocument(embedded)
    protected = [row for row in document.rows() if row["protected"]]
    assert any(row["type"] == "tmDc" for row in protected)
    capsule_row = next(row for row in protected if row["type"] == "tmDc")
    with pytest.raises(Exception, match="protected|read-only|cannot"):
        document.delete(capsule_row["index"])
    with pytest.raises(Exception, match="reserved"):
        document.add_text("iTXt", "Twisted Mirror Manifest", "not allowed")
    ordinary = MetadataDocument(host)
    ordinary.add_text("iTXt", "Description", "safe")
    ordinary_index = len(ordinary.chunks) - 2
    reserved_raw = (
        b"Twisted Mirror Data\x00\x00\x00\x00\x00replacement"
    ).hex()
    with pytest.raises(Exception, match="reserved"):
        ordinary.edit_raw(ordinary_index, reserved_raw)
    assert len(inspect_capsules(embedded, max_payload_bytes=16 * 1024 * 1024)) == 1
