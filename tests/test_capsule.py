from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest
from PIL import Image

import twisted_mirror.capsule as capsule_module

from twisted_mirror.capsule import (
    build_capsule_index,
    decode_capsule,
    encode_itxt,
    inspect_capsules,
    password_slot_id,
    unlock_password_slot,
)
from twisted_mirror.constants import PRIVATE_CHUNK_TYPE
from twisted_mirror.errors import DecryptionError, InvalidPngError, TwistedMirrorError
from twisted_mirror.models import BuildOptions
from twisted_mirror.operations import (
    change_capsule_protection,
    embed_image,
    embed_images,
    original_host_filename,
    remove_capsules,
    remove_selected_capsules,
    suggested_clean_output,
    suggested_embed_output,
)
from twisted_mirror.png_chunks import scan_png, write_png_with_chunks


def _host(path: Path) -> Path:
    image = Image.new("RGBA", (80, 60), (27, 34, 48, 255))
    image.save(path, pnginfo=None)
    return path


def _target(path: Path, *, noisy: bool = False) -> Path:
    if noisy:
        image = Image.frombytes("RGB", (300, 300), os.urandom(300 * 300 * 3))
        image.save(path, format="PNG", compress_level=1)
    else:
        image = Image.new("RGB", (42, 31), (180, 73, 96))
        image.save(path, format="JPEG", quality=91)
    return path


@pytest.mark.parametrize("profile", ["standard_text", "private_text"])
def test_exact_round_trip_and_host_restoration(tmp_path: Path, profile: str) -> None:
    host = _host(tmp_path / "host.png")
    target = _target(tmp_path / "target.jpg")
    output = tmp_path / f"embedded_{profile}.png"
    original_host = host.read_bytes()
    original_target = target.read_bytes()

    result = embed_image(
        host,
        target,
        output,
        BuildOptions(profile=profile, chunk_text_bytes=64 * 1024),
    )
    assert result.details["host_restores_exactly"] is True
    assert result.details["target_sha256"] == hashlib.sha256(original_target).hexdigest()

    inspection = inspect_capsules(output, max_payload_bytes=32 * 1024 * 1024)
    assert len(inspection) == 1
    assert inspection[0].status == "valid"
    assert inspection[0].profile == profile

    decoded = decode_capsule(output, max_target_bytes=32 * 1024 * 1024)
    assert decoded.data == original_target

    cleaned = tmp_path / f"cleaned_{profile}.png"
    remove_capsules(output, cleaned)
    assert cleaned.read_bytes() == original_host


def test_private_profile_uses_private_parts(tmp_path: Path) -> None:
    host = _host(tmp_path / "host.png")
    target = _target(tmp_path / "target.png", noisy=True)
    output = tmp_path / "private.png"
    embed_image(
        host,
        target,
        output,
        BuildOptions(
            profile="private_text",
            chunk_text_bytes=64 * 1024,
            compression="never",
        ),
    )
    info = scan_png(output)
    private_parts = [chunk for chunk in info.chunks if chunk.type_code == PRIVATE_CHUNK_TYPE]
    assert len(private_parts) >= 2


@pytest.mark.parametrize("profile", ["standard_text", "private_text"])
def test_password_protection_and_hidden_details(tmp_path: Path, profile: str) -> None:
    host = _host(tmp_path / "host.png")
    target = _target(tmp_path / "secret.jpg")
    output = tmp_path / f"encrypted_{profile}.png"
    password = "mirror-room-12"
    embed_image(
        host,
        target,
        output,
        BuildOptions(
            profile=profile,
            chunk_text_bytes=64 * 1024,
            password=password,
            hide_encrypted_details=True,
        ),
    )

    inspection = inspect_capsules(output, max_payload_bytes=32 * 1024 * 1024)
    assert inspection[0].status == "locked"
    assert inspection[0].manifest["target"]["name"] == "Encrypted target"
    assert "sha256" not in inspection[0].manifest["target"]
    assert decode_capsule(
        output, password=password, max_target_bytes=32 * 1024 * 1024
    ).data == target.read_bytes()
    with pytest.raises(DecryptionError):
        decode_capsule(
            output, password="incorrect", max_target_bytes=32 * 1024 * 1024
        )


def test_crc_corruption_is_rejected(tmp_path: Path) -> None:
    host = _host(tmp_path / "host.png")
    target = _target(tmp_path / "target.jpg")
    output = tmp_path / "embedded.png"
    embed_image(
        host,
        target,
        output,
        BuildOptions(profile="private_text", chunk_text_bytes=64 * 1024),
    )
    info = scan_png(output)
    part = next(chunk for chunk in info.chunks if chunk.type_code == PRIVATE_CHUNK_TYPE)
    data = bytearray(output.read_bytes())
    data[part.data_offset + part.length - 1] ^= 0x01
    output.write_bytes(data)
    with pytest.raises(InvalidPngError, match="CRC mismatch"):
        scan_png(output)


def test_existing_capsule_is_replaced(tmp_path: Path) -> None:
    host = _host(tmp_path / "host.png")
    first = _target(tmp_path / "first.jpg")
    second = _target(tmp_path / "second.png", noisy=True)
    once = tmp_path / "once.png"
    twice = tmp_path / "twice.png"
    embed_image(
        host,
        first,
        once,
        BuildOptions(profile="standard_text", chunk_text_bytes=64 * 1024),
    )
    result = embed_image(
        once,
        second,
        twice,
        BuildOptions(
            profile="private_text", chunk_text_bytes=64 * 1024, compression="never"
        ),
    )
    assert result.details["replaced_chunks"] > 0
    inspections = inspect_capsules(twice, max_payload_bytes=32 * 1024 * 1024)
    assert len(inspections) == 1
    assert decode_capsule(twice, max_target_bytes=32 * 1024 * 1024).data == second.read_bytes()


def test_malformed_manifest_is_reported_as_corrupt(tmp_path: Path) -> None:
    host = _host(tmp_path / "host.png")
    malformed = tmp_path / "malformed.png"
    manifest = (
        '{"schema":"twisted-mirror-capsule","version":1,'
        '"capsule_id":"invalid","profile":"standard_text","payload":"bad"}'
    )
    write_png_with_chunks(
        host,
        malformed,
        [encode_itxt("Twisted Mirror Manifest", manifest, compressed=False)],
    )
    inspections = inspect_capsules(
        malformed, max_payload_bytes=32 * 1024 * 1024
    )
    assert inspections[0].status == "corrupt"
    assert any("payload" in error.lower() for error in inspections[0].errors)


def test_multi_image_collection_and_selective_removal(tmp_path: Path) -> None:
    host = _host(tmp_path / "gallery.png")
    first = _target(tmp_path / "first.jpg")
    second = _target(tmp_path / "second.png", noisy=True)
    embedded = tmp_path / "gallery-twm-2.png"
    original_host = host.read_bytes()

    result = embed_images(
        host,
        [first, second],
        embedded,
        BuildOptions(profile="private_text", chunk_text_bytes=64 * 1024),
    )
    assert result.details["capsule_count"] == 2
    inspections = inspect_capsules(embedded, max_payload_bytes=32 * 1024 * 1024)
    assert len(inspections) == 2
    assert decode_capsule(
        embedded,
        capsule_id=inspections[0].capsule_id,
        max_target_bytes=32 * 1024 * 1024,
    ).data == first.read_bytes()
    assert decode_capsule(
        embedded,
        capsule_id=inspections[1].capsule_id,
        max_target_bytes=32 * 1024 * 1024,
    ).data == second.read_bytes()

    one_left = tmp_path / "gallery-twm.png"
    remove_selected_capsules(
        embedded,
        one_left,
        [inspections[0].capsule_id],
        max_target_bytes=32 * 1024 * 1024,
    )
    remaining = inspect_capsules(one_left, max_payload_bytes=32 * 1024 * 1024)
    assert [item.capsule_id for item in remaining] == [inspections[1].capsule_id]

    cleaned = tmp_path / "gallery-copy.png"
    remove_capsules(one_left, cleaned)
    assert cleaned.read_bytes() == original_host


def test_in_place_removal_is_explicit_atomic_and_preserves_other_capsules(
    tmp_path: Path,
) -> None:
    host = _host(tmp_path / "host.png")
    first = _target(tmp_path / "first.jpg")
    second = _target(tmp_path / "second.png", noisy=True)
    embedded = tmp_path / "host-twm-2.png"
    original_host = host.read_bytes()
    embed_images(
        host,
        [first, second],
        embedded,
        BuildOptions(profile="private_text", chunk_text_bytes=64 * 1024),
    )
    inspections = inspect_capsules(embedded, max_payload_bytes=32 * 1024 * 1024)

    with pytest.raises(TwistedMirrorError, match="in place is disabled"):
        remove_selected_capsules(
            embedded,
            embedded,
            [inspections[0].capsule_id],
            max_target_bytes=32 * 1024 * 1024,
        )

    remove_selected_capsules(
        embedded,
        embedded,
        [inspections[0].capsule_id],
        max_target_bytes=32 * 1024 * 1024,
        in_place=True,
    )
    remaining = inspect_capsules(embedded, max_payload_bytes=32 * 1024 * 1024)
    assert [item.capsule_id for item in remaining] == [inspections[1].capsule_id]
    assert decode_capsule(
        embedded,
        capsule_id=remaining[0].capsule_id,
        max_target_bytes=32 * 1024 * 1024,
    ).data == second.read_bytes()

    remove_capsules(embedded, embedded, in_place=True)
    assert embedded.read_bytes() == original_host


def test_multi_image_collection_supports_individual_passwords(tmp_path: Path) -> None:
    host = _host(tmp_path / "gallery.png")
    first = _target(tmp_path / "first.jpg")
    second = _target(tmp_path / "second.png", noisy=True)
    third = _target(tmp_path / "third.jpg")
    embedded = tmp_path / "gallery-twm-3.png"
    passwords = ["shared-mirror", "shared-mirror", "separate-room"]

    embed_images(
        host,
        [first, second, third],
        embedded,
        BuildOptions(
            profile="private_text",
            chunk_text_bytes=64 * 1024,
            password=None,
        ),
        target_passwords=passwords,
    )
    inspections = inspect_capsules(embedded, max_payload_bytes=32 * 1024 * 1024)
    assert len(inspections) == 3
    for inspection, target, password in zip(
        inspections, [first, second, third], passwords, strict=True
    ):
        decoded = decode_capsule(
            embedded,
            capsule_id=inspection.capsule_id,
            password=password,
            max_target_bytes=32 * 1024 * 1024,
        )
        assert decoded.data == target.read_bytes()

    with pytest.raises(DecryptionError):
        decode_capsule(
            embedded,
            capsule_id=inspections[2].capsule_id,
            password="shared-mirror",
            max_target_bytes=32 * 1024 * 1024,
        )


def test_equal_passwords_share_one_v3_slot_and_cached_key(tmp_path: Path) -> None:
    host = _host(tmp_path / "gallery.png")
    first = _target(tmp_path / "first.jpg")
    second = _target(tmp_path / "second.png", noisy=True)
    third = _target(tmp_path / "third.jpg")
    embedded = tmp_path / "gallery-twm-3.png"
    embed_images(
        host,
        [first, second, third],
        embedded,
        BuildOptions(profile="private_text", chunk_text_bytes=64 * 1024),
        target_passwords=["shared", "shared", "different"],
    )
    inspections = inspect_capsules(embedded, max_payload_bytes=32 * 1024 * 1024)
    slot_ids = [password_slot_id(item.manifest) for item in inspections]
    assert slot_ids[0] == slot_ids[1]
    assert slot_ids[0] != slot_ids[2]
    assert all(item.manifest["version"] == 3 for item in inspections)

    slot_key = unlock_password_slot(inspections[0].manifest, "shared")
    decoded = decode_capsule(
        embedded,
        capsule_id=inspections[1].capsule_id,
        unlocked_slot_key=slot_key,
        max_target_bytes=32 * 1024 * 1024,
    )
    assert decoded.data == second.read_bytes()
    with pytest.raises(DecryptionError):
        unlock_password_slot(inspections[0].manifest, "wrong")


def test_one_pass_index_and_atomic_protection_rewrite(tmp_path: Path) -> None:
    host = _host(tmp_path / "library.png")
    first = _target(tmp_path / "first.jpg")
    second = _target(tmp_path / "second.jpg")
    embedded = tmp_path / "library-twm-2.png"
    embed_images(
        host,
        [first, second],
        embedded,
        BuildOptions(profile="private_text", chunk_text_bytes=64 * 1024),
        target_passwords=[None, None],
    )

    index = build_capsule_index(
        embedded, max_payload_bytes=32 * 1024 * 1024
    )
    assert len(index.inspections) == 2
    assert all(item.capsule_id in index.parts_by_capsule for item in index.inspections)
    assert all(item.capsule_id in index.manifest_chunks for item in index.inspections)

    selected = index.inspections[0].capsule_id
    untouched = index.inspections[1].capsule_id
    untouched_before = decode_capsule(
        embedded, capsule_id=untouched, max_target_bytes=32 * 1024 * 1024
    ).data
    change_capsule_protection(
        embedded,
        {selected: first},
        {selected},
        password="new protection",
        hide_encrypted_details=True,
        max_target_bytes=32 * 1024 * 1024,
    )
    after = inspect_capsules(embedded, max_payload_bytes=32 * 1024 * 1024)
    assert [item.capsule_id for item in after] == [untouched, selected]
    assert {item.capsule_id: item.encrypted for item in after} == {
        selected: True,
        untouched: False,
    }
    assert decode_capsule(
        embedded,
        capsule_id=selected,
        password="new protection",
        max_target_bytes=32 * 1024 * 1024,
    ).data == first.read_bytes()
    assert decode_capsule(
        embedded, capsule_id=untouched, max_target_bytes=32 * 1024 * 1024
    ).data == untouched_before
    with pytest.raises(DecryptionError):
        decode_capsule(
            embedded,
            capsule_id=selected,
            password="wrong",
            max_target_bytes=32 * 1024 * 1024,
        )

    change_capsule_protection(
        embedded,
        {selected: first},
        {selected},
        password=None,
        hide_encrypted_details=True,
        max_target_bytes=32 * 1024 * 1024,
    )
    assert decode_capsule(
        embedded, capsule_id=selected, max_target_bytes=32 * 1024 * 1024
    ).data == first.read_bytes()


def test_embedding_runs_argon2_once_per_distinct_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = _host(tmp_path / "host.png")
    targets = [
        _target(tmp_path / "one.jpg"),
        _target(tmp_path / "two.jpg"),
        _target(tmp_path / "three.jpg"),
    ]
    original = capsule_module._derive_key
    calls = 0

    def counted(password: str, crypto: dict[str, object]) -> bytes:
        nonlocal calls
        calls += 1
        return original(password, crypto)

    monkeypatch.setattr(capsule_module, "_derive_key", counted)
    embed_images(
        host,
        targets,
        tmp_path / "host-twm-3.png",
        BuildOptions(profile="private_text", chunk_text_bytes=64 * 1024),
        target_passwords=["shared", "shared", "different"],
    )
    assert calls == 2


def test_append_keeps_existing_capsules_and_provenance(tmp_path: Path) -> None:
    host = _host(tmp_path / "original.png")
    first = _target(tmp_path / "first.jpg")
    second = _target(tmp_path / "second.png", noisy=True)
    once = tmp_path / "original-twm.png"
    twice = tmp_path / "original-twm-2.png"
    embed_images(
        host,
        [first],
        once,
        BuildOptions(profile="standard_text", chunk_text_bytes=64 * 1024),
    )
    embed_images(
        once,
        [second],
        twice,
        BuildOptions(profile="private_text", chunk_text_bytes=64 * 1024),
        append_existing=True,
    )
    inspections = inspect_capsules(twice, max_payload_bytes=32 * 1024 * 1024)
    assert len(inspections) == 2
    assert original_host_filename(twice, inspections) == "original.png"
    assert suggested_clean_output(twice).name == "original.png"


def test_twm_naming_preserves_real_suffixes_with_manifest_provenance(
    tmp_path: Path,
) -> None:
    clean = _host(tmp_path / "art-twm.png")
    target = _target(tmp_path / "target.jpg")
    suggestion = suggested_embed_output(
        clean, count=1, original_name=clean.name
    )
    assert suggestion.name == "art-twm-twm.png"
    embed_images(
        clean,
        [target],
        suggestion,
        BuildOptions(profile="standard_text", chunk_text_bytes=64 * 1024),
    )
    assert suggested_clean_output(suggestion).name == "art-twm.png"
