from __future__ import annotations

import os
import errno
import re
import shutil
import tempfile
import uuid
from collections.abc import Iterable, Sequence
from itertools import chain
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

from .capsule import (
    append_capsule_chunks,
    build_capsule_index,
    create_password_slot,
    decode_capsule_to_path,
    inspect_capsules,
    iter_spooled_chunks,
)
from .constants import DEFAULT_MAX_TARGET_BYTES, TWISTED_SUFFIX_PATTERN, LAYOUT_OWNER
from .errors import OutputExistsError, TwistedMirrorError
from .host_formats import HOST_SUFFIXES, NATIVE_LIMITS, check_writable, host_format, host_suffix, scan_host, write_native
from .models import (
    BuildOptions,
    CapsuleInspection,
    DecodedCapsuleFile,
    OperationResult,
)
from .png_chunks import (
    sha256_file,
    strip_twisted_mirror_chunks,
    write_png_with_chunks,
)


def _ensure_output_available(output: Path, *, overwrite: bool) -> None:
    if output.exists() and not overwrite:
        raise OutputExistsError(f"Output already exists: {output}")
    if not output.parent.exists():
        raise TwistedMirrorError(f"Output directory does not exist: {output.parent}")


def _temporary_sibling(output: Path) -> Path:
    descriptor, name = tempfile.mkstemp(
        prefix=f".{output.name}.", suffix=".tmp", dir=output.parent
    )
    os.close(descriptor)
    return Path(name)


def _files_equal(first: Path, second: Path) -> bool:
    if first.stat().st_size != second.stat().st_size:
        return False
    with first.open("rb") as left, second.open("rb") as right:
        while True:
            left_block = left.read(1024 * 1024)
            right_block = right.read(1024 * 1024)
            if left_block != right_block:
                return False
            if not left_block:
                return True


def _atomic_write_bytes(output: Path, data: bytes, *, overwrite: bool) -> None:
    _ensure_output_available(output, overwrite=overwrite)
    temporary = _temporary_sibling(output)
    try:
        with temporary.open("wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, output)
    finally:
        temporary.unlink(missing_ok=True)


def _atomic_copy_file(source: Path, output: Path, *, overwrite: bool) -> None:
    _ensure_output_available(output, overwrite=overwrite)
    temporary = _temporary_sibling(output)
    try:
        with source.open("rb") as input_stream, temporary.open("wb") as output_stream:
            while block := input_stream.read(1024 * 1024):
                output_stream.write(block)
            output_stream.flush()
            os.fsync(output_stream.fileno())
        if overwrite:
            os.replace(temporary, output)
        else:
            # Atomically publish without overwriting even if another extraction
            # reserved this name while our verified bytes were being copied.
            try:
                os.link(temporary, output)
            except FileExistsError as exc:
                raise OutputExistsError(f"Output already exists: {output}") from exc
            except OSError as exc:
                if exc.errno not in {errno.EPERM, errno.EACCES, errno.EXDEV, errno.ENOSYS,
                                    errno.EINVAL, errno.EOPNOTSUPP, errno.ENOTSUP} and getattr(exc,"winerror",None) not in {1,50,1314}:
                    raise
                # FAT/exFAT or a filesystem without hard links: exclusive create
                # still guarantees an existing destination is never replaced.
                try:
                    descriptor = os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                except FileExistsError as conflict:
                    raise OutputExistsError(f"Output already exists: {output}") from conflict
                try:
                    with os.fdopen(descriptor,"wb") as dest, temporary.open("rb") as src:
                        shutil.copyfileobj(src,dest,1024*1024)
                        dest.flush();os.fsync(dest.fileno())
                except BaseException:
                    output.unlink(missing_ok=True)
                    raise
    finally:
        temporary.unlink(missing_ok=True)


def _sync_file(path: Path) -> None:
    with path.open("rb+") as stream:
        stream.flush()
        os.fsync(stream.fileno())


def _validate_host_destination(host: Path, output: Path, kind: str) -> None:
    if output.suffix.lower() not in HOST_SUFFIXES[kind]:
        supported = ", ".join(sorted(HOST_SUFFIXES[kind]))
        raise TwistedMirrorError(f"The output must retain the host format ({supported}).")


def _write_host(host, output, additions, *, remove=frozenset(), info=None):
    info = info or scan_host(host)
    if info.format == "png":
        return write_png_with_chunks(
            host, output, additions, replace_existing=remove is None,
            remove_capsule_ids=remove if remove else None,
        )
    return write_native(info, output, additions, remove=remove)


def _strip_host(host, output, *, capsule_ids=None, info=None):
    info = info or scan_host(host)
    if info.format == "png":
        return strip_twisted_mirror_chunks(host, output, capsule_ids=capsule_ids)
    return write_native(info, output, remove=capsule_ids)


def _check_embed_space(host: Path, targets: list[Path], output: Path, verify: bool, native: bool) -> None:
    sizes = [item.stat().st_size for item in targets]
    largest = max(sizes)
    # Base64 wire records are compressed but can still grow with incompressible
    # input. Estimate conservatively before any large temporary file is made.
    staged_parts = 2 * sum(sizes) + 16384 * len(sizes)
    output_need = 4 * host.stat().st_size + (3 if native else 2) * staged_parts
    if verify:
        output_need += 4 * largest
    system_temp = Path(tempfile.gettempdir())
    temp_need = 4 * largest
    if system_temp.stat().st_dev == output.parent.stat().st_dev:
        output_need += temp_need
    elif shutil.disk_usage(system_temp).free < temp_need:
        raise TwistedMirrorError("Not enough temporary disk space for the largest target.")
    if shutil.disk_usage(output.parent).free < output_need:
        raise TwistedMirrorError(f"Not enough free space for host output and staging (estimated {output_need // (1024*1024)+1:,} MiB needed).")


def _reconciled_layout(host, info, previous_ids, next_ids, *, layout_snapshot=None,
                       fresh=False, strict=False):
    from .layout_storage import raw_layout, layout_chunks, MAX_LAYOUT_BYTES
    from .organization import Organization
    if strict and layout_snapshot is None:
        raise TwistedMirrorError("Staged TARGET layout transform returned no layout.")
    if layout_snapshot is None and (fresh or raw_layout(host,info) is None):
        return None
    if fresh:
        org=Organization.from_snapshot(next_ids,layout_snapshot)
    else:
        org=Organization(host,previous_ids,info=info)
        if org.error:
            raise TwistedMirrorError(org.error)
        if layout_snapshot is not None:
            try:
                if len(json.dumps(layout_snapshot,ensure_ascii=False,separators=(",",":")).encode("utf-8"))>MAX_LAYOUT_BYTES:
                    raise ValueError("TARGET layout exceeds the supported size.")
                org._restore(layout_snapshot)
            except (ValueError,TypeError,KeyError,RecursionError) as exc:
                raise TwistedMirrorError(f"Invalid staged TARGET layout: {exc}") from exc
    if strict:
        actual=[t for items in org.children.values() for t in items if t not in org.folders]
        if len(actual)!=len(next_ids) or set(actual)!=set(next_ids):
            raise TwistedMirrorError("Staged TARGET layout does not map every capsule exactly once.")
    org.ids=list(next_ids)
    org._reconcile()
    return layout_chunks(json.dumps(org.snapshot(),ensure_ascii=False,separators=(",",":")).encode("utf-8"))


def _verify_layout_records(path, info, intended):
    """Confirm intended layout before publishing an atomic capsule operation."""
    if intended is not None:
        from .layout_storage import raw_layout, decode_layout_wire
        if raw_layout(path,info)!=decode_layout_wire(intended):
            raise TwistedMirrorError("TARGET layout verification failed.")


def embed_images(
    host_path: str | os.PathLike[str],
    target_paths: Sequence[str | os.PathLike[str]],
    output_path: str | os.PathLike[str],
    options: BuildOptions,
    *,
    target_passwords: Sequence[str | None] | None = None,
    append_existing: bool = False,
    overwrite: bool = False,
    verify_after_write: bool = True,
    layout_snapshot: dict | None = None,
    layout_transform=None,
    expected_sources=None,
) -> OperationResult:
    """Embed one or more targets as independent, selectable capsules."""

    host = Path(host_path).resolve()
    if expected_sources is not None:
        from .pending_folders import lexical_path
        targets=[lexical_path(item) for item in target_paths]
        expected_sources=list(expected_sources)
        if len(expected_sources)!=len(targets):
            raise TwistedMirrorError("Pending target sources do not match the embedding job.")
        for path,(_,stamp) in zip(targets,expected_sources,strict=True):
            stamp.verify(path)
    else:
        targets = [Path(item).resolve() for item in target_paths]
    output = Path(output_path).resolve()
    if not targets:
        raise TwistedMirrorError("Choose at least one target file to embed.")
    passwords = (
        list(target_passwords)
        if target_passwords is not None
        else [options.password] * len(targets)
    )
    if len(passwords) != len(targets):
        raise TwistedMirrorError("Every target must have exactly one password assignment.")
    if expected_sources is not None:
        for target in targets:
            if os.path.samefile(host,target):
                raise TwistedMirrorError("The HOST cannot also be embedded as a pending target.")
        if output.exists() and (os.path.samefile(output,host) or any(os.path.samefile(output,target) for target in targets)):
            raise TwistedMirrorError("Output must not alias the HOST or a pending target.")
    if output == host or output in targets:
        raise TwistedMirrorError("Choose an output that is not the host or any target.")
    host_info = scan_host(host)
    check_writable(host_info)
    _validate_host_destination(host, output, host_info.format)
    limit = NATIVE_LIMITS.get(host_info.format)
    if limit is not None and sum(target.stat().st_size for target in targets) > limit:
        raise TwistedMirrorError(f"{host_info.label} uses a {limit//(1024*1024)} MiB capsule limit. Choose a smaller target set.")
    _ensure_output_available(output, overwrite=overwrite)
    _check_embed_space(host, targets, output, verify_after_write, host_info.format != "png")
    existing_index = build_capsule_index(
        host,
        max_payload_bytes=options.max_target_bytes,
        verify_payload=append_existing,
        png_info=host_info,
    )
    existing = list(existing_index.inspections)
    password_slots = {
        password: create_password_slot(password)
        for password in dict.fromkeys(value for value in passwords if value)
    }
    original_name = original_host_filename(host, existing)
    retained_count = len(existing) if append_existing else 0
    final_count = retained_count + len(targets)
    collection_id = str(uuid.uuid4())
    manifests: list[dict[str, Any]] = []
    target_metadata: list[Any] = []
    chunk_spool = _temporary_sibling(output)
    temporary = _temporary_sibling(output)
    stripped_input = _temporary_sibling(output)
    stripped_output = _temporary_sibling(output)
    verified_target = _temporary_sibling(output)
    try:
        with chunk_spool.open("wb") as spool:
            for offset, (target, password) in enumerate(
                zip(targets, passwords, strict=True)
            ):
                target_options = replace(
                    options, password=password or None,
                    profile=options.profile if host_info.format == "png" else "private_text",
                    chunk_text_bytes=64 * 1024 if host_info.format == "jpeg" else options.chunk_text_bytes,
                )
                manifest, metadata = append_capsule_chunks(
                    spool,
                    target,
                    target_options,
                    manifest_extras={
                        "collection": {
                            "id": collection_id,
                            "index": retained_count + offset,
                            "count": final_count,
                        },
                        "host": {"original_name": original_name},
                    },
                    password_slot=password_slots.get(password),
                    **({"expected_source":expected_sources[offset]} if expected_sources is not None else {}),
                )
                manifests.append(manifest)
                target_metadata.append(metadata)

        additions=iter_spooled_chunks(chunk_spool)
        remove=frozenset() if append_existing else None
        intended_layout=None
        if append_existing or layout_transform is not None:
            old_ids=[x.capsule_id for x in existing] if append_existing else []
            new_ids=[str(m["capsule_id"]) for m in manifests]
            next_ids=old_ids+new_ids
            snapshot=layout_transform(old_ids,new_ids) if layout_transform is not None else layout_snapshot
            layout=_reconciled_layout(host,host_info,old_ids,next_ids,layout_snapshot=snapshot,
                                      fresh=not append_existing,strict=layout_transform is not None)
            if layout is not None:
                intended_layout=list(layout)
                additions=chain(additions,intended_layout)
                # Replacing already removes ALL old capsule/layout records.
                if append_existing:
                    remove={LAYOUT_OWNER}
        replaced=_write_host(host,temporary,additions,remove=remove,info=host_info)
        output_png = scan_host(temporary)
        _verify_layout_records(temporary,output_png,intended_layout)
        output_index = build_capsule_index(
            temporary,
            max_payload_bytes=options.max_target_bytes,
            verify_payload=False,
            png_info=output_png,
        )
        inspections = list(output_index.inspections)
        if len(inspections) != final_count:
            raise TwistedMirrorError(
                f"Written host contains {len(inspections)} capsules; expected {final_count}."
            )
        by_id = {item.capsule_id: item for item in inspections}
        for manifest in manifests:
            inspection = by_id.get(str(manifest["capsule_id"]))
            if inspection is None or inspection.status not in {"valid", "locked"}:
                raise TwistedMirrorError("A written capsule failed structural verification.")

        if verify_after_write:
            for manifest, metadata, password in zip(
                manifests, target_metadata, passwords, strict=True
            ):
                decoded = decode_capsule_to_path(
                    temporary,
                    verified_target,
                    password=password or None,
                    unlocked_slot_key=(
                        password_slots[password].key if password else None
                    ),
                    capsule_id=str(manifest["capsule_id"]),
                    max_target_bytes=options.max_target_bytes,
                    capsule_index=output_index,
                )
                if decoded.target.sha256 != metadata.sha256:
                    raise TwistedMirrorError("Post-write target verification failed.")

        _strip_host(host, stripped_input, info=host_info)
        _strip_host(temporary, stripped_output, info=output_png)
        host_restores_exactly = _files_equal(stripped_input, stripped_output)
        if not host_restores_exactly and (verify_after_write or host_info.format != "png"):
            raise TwistedMirrorError("Host byte-preservation verification failed.")

        os.replace(temporary, output)
        names = [item.name for item in target_metadata]
        return OperationResult(
            output_path=output,
            message=(
                f"Embedded {len(names)} target{'s' if len(names) != 1 else ''} in "
                f"{output.name} using " + (options.profile if host_info.format == "png" else f"{host_info.label} native records") + "."
            ),
            details={
                "capsule_ids": [item["capsule_id"] for item in manifests],
                "profile": options.profile if host_info.format == "png" else "native",
                "targets": [item.as_dict() for item in target_metadata],
                "output_sha256": sha256_file(output),
                "replaced_chunks": replaced,
                "capsule_count": final_count,
                "host_restores_exactly": host_restores_exactly,
                "original_host_name": original_name,
            },
        )
    finally:
        chunk_spool.unlink(missing_ok=True)
        temporary.unlink(missing_ok=True)
        stripped_input.unlink(missing_ok=True)
        stripped_output.unlink(missing_ok=True)
        verified_target.unlink(missing_ok=True)


def embed_image(
    host_path: str | os.PathLike[str],
    target_path: str | os.PathLike[str],
    output_path: str | os.PathLike[str],
    options: BuildOptions,
    *,
    overwrite: bool = False,
    verify_after_write: bool = True,
) -> OperationResult:
    result = embed_images(
        host_path,
        [target_path],
        output_path,
        options,
        overwrite=overwrite,
        verify_after_write=verify_after_write,
    )
    target = result.details["targets"][0]
    details = dict(result.details)
    details.update(
        {
            "capsule_id": details["capsule_ids"][0],
            "target_sha256": target["sha256"],
            "parts": None,
        }
    )
    return OperationResult(
        output_path=result.output_path,
        message=(
            f"Embedded {target['name']} in {Path(output_path).name} using "
            f"{options.profile}."
        ),
        details=details,
    )


def extract_image(
    host_path: str | os.PathLike[str],
    output_path: str | os.PathLike[str],
    *,
    password: str | None,
    max_target_bytes: int,
    capsule_id: str | None = None,
    overwrite: bool = False,
) -> OperationResult:
    host = Path(host_path).resolve()
    output = Path(output_path).resolve()
    _ensure_output_available(output, overwrite=overwrite)
    temporary = _temporary_sibling(output)
    try:
        decoded = decode_capsule_to_path(
            host,
            temporary,
            password=password,
            capsule_id=capsule_id,
            max_target_bytes=max_target_bytes,
        )
        os.replace(temporary, output)
        return OperationResult(
            output_path=output,
            message=f"Restored {decoded.target.name} byte-for-byte.",
            details={
                "target_sha256": decoded.target.sha256,
                "size": decoded.target.size,
                "capsule_id": decoded.manifest["capsule_id"],
            },
        )
    finally:
        temporary.unlink(missing_ok=True)


def write_decoded_image(
    decoded: Any,
    output_path: str | os.PathLike[str],
    *,
    overwrite: bool = False,
) -> OperationResult:
    """Write an already verified decoded target without decrypting it again."""

    output = Path(output_path).resolve()
    _atomic_write_bytes(output, decoded.data, overwrite=overwrite)
    return OperationResult(
        output_path=output,
        message=f"Restored {decoded.target.name} byte-for-byte.",
        details={
            "target_sha256": decoded.target.sha256,
            "size": decoded.target.size,
            "capsule_id": decoded.manifest["capsule_id"],
        },
    )


def write_decoded_file(
    decoded: DecodedCapsuleFile,
    output_path: str | os.PathLike[str],
    *,
    overwrite: bool = False,
) -> OperationResult:
    """Copy an already verified file-backed target without loading it into RAM."""

    output = Path(output_path).resolve()
    _atomic_copy_file(decoded.path, output, overwrite=overwrite)
    return OperationResult(
        output_path=output,
        message=f"Restored {decoded.target.name} byte-for-byte.",
        details={
            "target_sha256": decoded.target.sha256,
            "size": decoded.target.size,
            "capsule_id": decoded.manifest["capsule_id"],
        },
    )


def verify_capsule(
    host_path: str | os.PathLike[str],
    *,
    password: str | None,
    unlocked_slot_key: bytes | None = None,
    max_target_bytes: int,
    capsule_id: str | None = None,
) -> OperationResult:
    host = Path(host_path).resolve()
    with tempfile.TemporaryDirectory(prefix="twisted-mirror-verify-") as directory:
        decoded = decode_capsule_to_path(
            host,
            Path(directory) / "verified-target.bin",
            password=password,
            unlocked_slot_key=unlocked_slot_key,
            capsule_id=capsule_id,
            max_target_bytes=max_target_bytes,
        )
        return OperationResult(
            output_path=None,
            message=(
                f"Verified {decoded.target.name}: {decoded.target.size:,} bytes, "
                f"SHA-256 {decoded.target.sha256}."
            ),
            details={
                "capsule_id": decoded.manifest["capsule_id"],
                "target": decoded.target.as_dict(),
            },
        )


def change_capsule_protection(
    host_path: str | os.PathLike[str],
    decoded_paths: dict[str, Path],
    capsule_ids: Iterable[str],
    *,
    password: str | None,
    hide_encrypted_details: bool,
    max_target_bytes: int,
    layout_snapshot: dict | None = None,
) -> OperationResult:
    """Atomically rebuild selected payloads with new protection in the same host."""

    host = Path(host_path).resolve()
    selected = {str(item) for item in capsule_ids}
    if not selected:
        raise TwistedMirrorError("Choose at least one capsule to edit.")
    info = scan_host(host)
    check_writable(info)
    inspections = list(build_capsule_index(
        host, max_payload_bytes=max_target_bytes, verify_payload=False, png_info=info
    ).inspections)
    by_id = {item.capsule_id: item for item in inspections}
    missing = selected - by_id.keys()
    if missing:
        raise TwistedMirrorError(f"Capsule was not found: {min(missing)}")
    unavailable = [item for item in selected if item not in decoded_paths]
    if unavailable:
        raise TwistedMirrorError("Unlock every selected capsule before editing protection.")

    slot = create_password_slot(password) if password else None
    spool = _temporary_sibling(host)
    temporary = _temporary_sibling(host)
    try:
        with spool.open("wb") as stream:
            for inspection in inspections:
                if inspection.capsule_id not in selected:
                    continue
                payload = inspection.manifest.get("payload", {})
                extras = {
                    key: inspection.manifest[key]
                    for key in ("collection", "host")
                    if isinstance(inspection.manifest.get(key), dict)
                }
                options = BuildOptions(
                    profile=inspection.profile,
                    chunk_text_bytes=int(
                        payload.get("chunk_text_bytes", 256 * 1024)
                    ),
                    compression=str(payload.get("compression", "auto")),
                    password=password or None,
                    hide_encrypted_details=hide_encrypted_details,
                    max_target_bytes=max_target_bytes,
                    allow_generic=True,
                )
                # A previous concrete result (none/zlib) is a safe rebuild
                # preference; "auto" is only used for malformed old manifests.
                options = replace(options, compression={"zlib": "always", "none": "never"}.get(options.compression, "auto"))
                append_capsule_chunks(
                    stream,
                    decoded_paths[inspection.capsule_id],
                    options,
                    manifest_extras=extras,
                    password_slot=slot,
                    capsule_id=inspection.capsule_id,
                )
        intended_layout=None
        additions=iter_spooled_chunks(spool)
        remove=selected
        if layout_snapshot is not None:
            ids=[item.capsule_id for item in inspections]
            intended_layout=list(_reconciled_layout(host,info,ids,ids,layout_snapshot=layout_snapshot))
            additions=chain(additions,intended_layout)
            remove=selected|{LAYOUT_OWNER}
        _write_host(host,temporary,additions,remove=remove,info=info)
        _verify_layout_records(temporary,scan_host(temporary),intended_layout)
        after = inspect_capsules(
            temporary, max_payload_bytes=max_target_bytes, verify_payload=False
        )
        if {item.capsule_id for item in after} != set(by_id):
            raise TwistedMirrorError("Protection rewrite changed the capsule set.")
        for capsule_id in selected:
            decoded = decode_capsule_to_path(
                temporary,
                temporary.with_name(f".{temporary.name}.{capsule_id}.verify"),
                password=password or None,
                unlocked_slot_key=slot.key if slot else None,
                capsule_id=capsule_id,
                max_target_bytes=max_target_bytes,
            )
            decoded.path.unlink(missing_ok=True)
        _sync_file(temporary)
        os.replace(temporary, host)
        action = "protected" if password else "made unencrypted"
        return OperationResult(
            output_path=host,
            message=(
                f"Updated {len(selected)} capsule"
                f"{'s' if len(selected) != 1 else ''}; selected data {action}."
            ),
            details={"capsule_ids": sorted(selected), "encrypted": bool(password)},
        )
    finally:
        spool.unlink(missing_ok=True)
        temporary.unlink(missing_ok=True)


def remove_selected_capsules(
    host_path: str | os.PathLike[str],
    output_path: str | os.PathLike[str],
    capsule_ids: Iterable[str],
    *,
    max_target_bytes: int = DEFAULT_MAX_TARGET_BYTES,
    overwrite: bool = False,
    in_place: bool = False,
    layout_snapshot: dict | None = None,
) -> OperationResult:
    host = Path(host_path).resolve()
    output = Path(output_path).resolve()
    selected = {str(item) for item in capsule_ids}
    if not selected:
        raise TwistedMirrorError("Choose at least one capsule to remove.")
    replacing_host = output == host
    if replacing_host and not in_place:
        raise TwistedMirrorError("Removing in place is disabled; choose a new output host.")
    info = scan_host(host)
    check_writable(info)
    _validate_host_destination(host, output, info.format)
    if not replacing_host:
        _ensure_output_available(output, overwrite=overwrite)
    before = inspect_capsules(
        host, max_payload_bytes=max_target_bytes, verify_payload=False
    )
    available = {item.capsule_id for item in before}
    missing = selected - available
    if missing:
        raise TwistedMirrorError(f"Capsule was not found: {min(missing)}")

    temporary = _temporary_sibling(output)
    try:
        intended_layout=None
        if selected==available:
            removed=_strip_host(host,temporary,info=info)
        else:
            old_ids=[x.capsule_id for x in before]
            layout=_reconciled_layout(host,info,old_ids,[x for x in old_ids if x not in selected],layout_snapshot=layout_snapshot)
            if layout is not None:
                intended_layout=list(layout)
                removed=_write_host(host,temporary,intended_layout,remove=selected|{LAYOUT_OWNER},info=info)
            else:
                removed=_strip_host(host,temporary,capsule_ids=selected,info=info)
        _verify_layout_records(temporary,scan_host(temporary),intended_layout)
        if removed == 0:
            raise TwistedMirrorError("No matching Twisted Mirror chunks were found.")
        after = inspect_capsules(
            temporary, max_payload_bytes=max_target_bytes, verify_payload=False
        )
        remaining_ids = {item.capsule_id for item in after}
        if remaining_ids != available - selected:
            raise TwistedMirrorError("Selective removal did not produce the expected capsule set.")
        _sync_file(temporary)
        os.replace(temporary, output)
        return OperationResult(
            output_path=output,
            message=(
                f"Removed {len(selected)} capsule{'s' if len(selected) != 1 else ''}; "
                f"{len(after)} remain."
            ),
            details={
                "removed_chunks": removed,
                "removed_capsules": sorted(selected),
                "remaining_capsules": len(after),
                "output_sha256": sha256_file(output),
            },
        )
    finally:
        temporary.unlink(missing_ok=True)


def remove_capsules(
    host_path: str | os.PathLike[str],
    output_path: str | os.PathLike[str],
    *,
    max_target_bytes: int = DEFAULT_MAX_TARGET_BYTES,
    overwrite: bool = False,
    in_place: bool = False,
) -> OperationResult:
    host = Path(host_path).resolve()
    output = Path(output_path).resolve()
    replacing_host = output == host
    if replacing_host and not in_place:
        raise TwistedMirrorError("Removing in place is disabled; choose a new output host.")
    info = scan_host(host)
    check_writable(info)
    _validate_host_destination(host, output, info.format)
    if not replacing_host:
        _ensure_output_available(output, overwrite=overwrite)
    before = inspect_capsules(
        host, max_payload_bytes=max_target_bytes, verify_payload=False
    )
    temporary = _temporary_sibling(output)
    try:
        removed = _strip_host(host, temporary, info=info)
        if removed == 0:
            raise TwistedMirrorError("No Twisted Mirror chunks were found to remove.")
        if inspect_capsules(
            temporary, max_payload_bytes=max_target_bytes, verify_payload=False
        ):
            raise TwistedMirrorError("Capsule removal left Twisted Mirror data behind.")
        _sync_file(temporary)
        os.replace(temporary, output)
        return OperationResult(
            output_path=output,
            message=(
                f"Removed {len(before)} capsule{'s' if len(before) != 1 else ''} "
                f"({removed} container records) from {output.name}."
            ),
            details={
                "removed_chunks": removed,
                "removed_capsules": len(before),
                "remaining_capsules": 0,
                "output_sha256": sha256_file(output),
            },
        )
    finally:
        temporary.unlink(missing_ok=True)


def sanitize_target_filename(name: str) -> str:
    value = Path(name).name.replace("\x00", "")
    value = re.sub(r"[<>:\"/\\|?*\x00-\x1f]", "_", value).strip(" .")
    if not value:
        value = "restored_target.bin"
    stem = Path(value).stem.upper()
    if stem in {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{index}" for index in range(1, 10)),
        *(f"LPT{index}" for index in range(1, 10)),
    }:
        value = f"_{value}"
    if len(value.encode("utf-8")) > 200:
        from .media_files import target_extension
        suffix = target_extension(value)
        if not suffix or len(suffix.encode("utf-8")) > 40:
            suffix = Path(value).suffix if len(Path(value).suffix) < 15 else ""
        stem = value[:-len(suffix)] if suffix else value
        value = stem.encode("utf-8")[:200-len(suffix.encode("utf-8"))].decode("utf-8", "ignore") + suffix
    return value


def _untwisted_stem(stem: str) -> str:
    value = re.sub(TWISTED_SUFFIX_PATTERN, "", stem, flags=re.IGNORECASE)
    return value or stem


def original_host_filename(
    host_path: str | os.PathLike[str],
    inspections: Sequence[CapsuleInspection] | None = None,
) -> str:
    host = Path(host_path)
    items = list(inspections or [])
    for inspection in items:
        host_data = inspection.manifest.get("host")
        if isinstance(host_data, dict):
            raw = str(host_data.get("original_name", ""))
            candidate = sanitize_target_filename(raw) if raw else ""
            if candidate and Path(candidate).suffix.lower() in HOST_SUFFIXES[host_format(host)]:
                return candidate
    if not items:
        return host.name
    return f"{_untwisted_stem(host.stem)}{host_suffix(host)}"


def suggested_embed_output(
    host_path: str | os.PathLike[str],
    *,
    count: int = 1,
    original_name: str | None = None,
) -> Path:
    host = Path(host_path)
    if original_name is not None:
        base = Path(sanitize_target_filename(original_name)).stem
    else:
        base = host.stem
    suffix = "-twm" if count == 1 else f"-twm-{count}"
    return host.with_name(f"{base}{suffix}{host_suffix(host)}")


def suggested_clean_output(
    host_path: str | os.PathLike[str],
    *,
    max_target_bytes: int = DEFAULT_MAX_TARGET_BYTES,
) -> Path:
    host = Path(host_path)
    inspections = inspect_capsules(
        host, max_payload_bytes=max_target_bytes, verify_payload=False
    )
    return host.with_name(original_host_filename(host, inspections))


def suggested_extract_output(
    host_path: str | os.PathLike[str],
    *,
    max_target_bytes: int,
    capsule_id: str | None = None,
) -> Path:
    host = Path(host_path)
    inspections = inspect_capsules(
        host, max_payload_bytes=max_target_bytes, verify_payload=False
    )
    selected = next(
        (
            item
            for item in inspections
            if capsule_id is None or item.capsule_id == capsule_id
        ),
        None,
    )
    if selected is None:
        return host.with_name("restored_target.bin")
    target = selected.manifest.get("target", {})
    name = sanitize_target_filename(str(target.get("name", "restored_target.bin")))
    return host.with_name(name)
