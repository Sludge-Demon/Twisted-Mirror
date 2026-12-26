from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math
import os
import struct
import tempfile
import uuid
import zlib
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO, Iterator

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from .constants import (
    AES_GCM_NONCE_BYTES,
    APP_NAME,
    APP_VERSION,
    ARGON2_ITERATIONS,
    ARGON2_LANES,
    ARGON2_MEMORY_KIB,
    ARGON2_SALT_BYTES,
    DATA_KEYWORD,
    DEFAULT_CHUNK_TEXT_BYTES,
    ENCRYPTED_PACKAGE_MAGIC,
    FORMAT_VERSION,
    LEGACY_FORMAT_VERSION,
    PASSWORD_SLOT_FORMAT_VERSION,
    MANIFEST_KEYWORD,
    MANIFEST_SCHEMA,
    MAX_CHUNK_TEXT_BYTES,
    MAX_MANIFEST_TEXT_BYTES,
    MIN_CHUNK_TEXT_BYTES,
    PRIVATE_CHUNK_TYPE,
    PRIVATE_HEADER_VERSION,
    PRIVATE_MAGIC,
    PRIVATE_PROFILE,
    STANDARD_PROFILE,
    SUPPORTED_FORMAT_VERSIONS,
)
from .errors import (
    CapsuleNotFoundError,
    DecryptionError,
    IntegrityError,
    PasswordRequiredError,
    TargetValidationError,
    UnsupportedCapsuleError,
)
from .models import (
    BuildOptions,
    CapsuleInspection,
    DecodedCapsule,
    DecodedCapsuleFile,
    ChunkInfo,
    TargetMetadata,
    PngInfo,
)
from .operation_context import OperationContext
from .host_formats import HostInfo, scan_host
from .media_files import inspect_target
from .png_chunks import (
    make_chunk,
    read_chunk_data,
    text_chunk_keyword,
)

_PRIVATE_HEADER = struct.Struct(">4sBBH16sIII")
_PRIVATE_PREFIX_BYTES = _PRIVATE_HEADER.size
_STANDARD_PREFIX = "TM1"
_IO_BLOCK = 1024 * 1024
_SPOOL_LENGTH = struct.Struct(">Q")


@dataclass(frozen=True)
class _PartReference:
    chunk: ChunkInfo
    index: int
    count: int


@dataclass(frozen=True)
class CapsuleIndex:
    """Reusable structural index for every Twisted Mirror capsule in one PNG."""

    png_info: PngInfo | HostInfo
    inspections: tuple[CapsuleInspection, ...]
    parts_by_capsule: dict[str, dict[int, _PartReference]]
    manifest_chunks: dict[str, int]


@dataclass(frozen=True)
class PasswordSlot:
    """Wrapped collection key shared by capsules assigned the same password."""

    crypto: dict[str, Any]
    key: bytes


def _canonical_json(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def _pretty_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2)


def _bounded_decompress(data: bytes, max_output: int, label: str) -> bytes:
    if max_output < 0:
        raise IntegrityError(f"Invalid size limit while decoding {label}.")
    decoder = zlib.decompressobj()
    try:
        output = decoder.decompress(data, max_output + 1)
        if len(output) > max_output or decoder.unconsumed_tail:
            raise IntegrityError(f"{label} exceeds its declared safety limit.")
        remaining = max_output + 1 - len(output)
        if remaining > 0:
            output += decoder.flush(remaining)
        if len(output) > max_output:
            raise IntegrityError(f"{label} exceeds its declared safety limit.")
        if not decoder.eof:
            raise IntegrityError(f"{label} contains a truncated zlib stream.")
        if decoder.unused_data:
            raise IntegrityError(f"{label} contains trailing compressed data.")
        return output
    except zlib.error as exc:
        raise IntegrityError(f"Unable to decompress {label}: {exc}") from exc


def _read_target_bytes(path: Path, max_bytes: int) -> bytes:
    with path.open("rb") as stream:
        data = stream.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise TargetValidationError("Target exceeds the configured size limit.")
    return data


def encode_itxt(keyword: str, text: str, *, compressed: bool) -> bytes:
    keyword_bytes = keyword.encode("latin-1")
    if not 1 <= len(keyword_bytes) <= 79 or b"\x00" in keyword_bytes:
        raise ValueError("PNG text keywords must contain 1 to 79 non-null bytes.")
    text_bytes = text.encode("utf-8")
    payload = zlib.compress(text_bytes, 6) if compressed else text_bytes
    data = (
        keyword_bytes
        + b"\x00"
        + (b"\x01" if compressed else b"\x00")
        + b"\x00"
        + b"\x00"
        + b"\x00"
        + payload
    )
    return make_chunk(b"iTXt", data)


def decode_itxt(data: bytes, *, max_text_bytes: int) -> tuple[str, str, bool]:
    keyword_end = data.find(b"\x00")
    if keyword_end < 1 or keyword_end > 79:
        raise IntegrityError("Malformed iTXt keyword.")
    try:
        keyword = data[:keyword_end].decode("latin-1")
    except UnicodeDecodeError as exc:
        raise IntegrityError("Malformed iTXt keyword encoding.") from exc

    cursor = keyword_end + 1
    if cursor + 2 > len(data):
        raise IntegrityError("Truncated iTXt compression header.")
    compression_flag = data[cursor]
    compression_method = data[cursor + 1]
    cursor += 2
    if compression_flag not in (0, 1) or compression_method != 0:
        raise IntegrityError("Unsupported iTXt compression method.")

    language_end = data.find(b"\x00", cursor)
    if language_end < 0:
        raise IntegrityError("Malformed iTXt language tag.")
    cursor = language_end + 1
    translated_end = data.find(b"\x00", cursor)
    if translated_end < 0:
        raise IntegrityError("Malformed iTXt translated keyword.")
    cursor = translated_end + 1

    text_data = data[cursor:]
    if compression_flag:
        text_data = _bounded_decompress(text_data, max_text_bytes, "iTXt text")
    elif len(text_data) > max_text_bytes:
        raise IntegrityError("iTXt text exceeds its configured safety limit.")
    try:
        text = text_data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise IntegrityError("iTXt text is not valid UTF-8.") from exc
    return keyword, text, bool(compression_flag)


def _compress_target(data: bytes, mode: str) -> tuple[bytes, str]:
    if mode not in {"auto", "always", "never"}:
        raise ValueError(f"Unknown compression mode: {mode}")
    if mode == "never":
        return data, "none"
    compressed = zlib.compress(data, 9)
    if mode == "always" or len(compressed) <= math.floor(len(data) * 0.98):
        return compressed, "zlib"
    return data, "none"


def _derive_key(password: str, crypto: dict[str, Any]) -> bytes:
    try:
        salt = base64.b64decode(crypto["salt"], validate=True)
        memory_kib = int(crypto["memory_kib"])
        iterations = int(crypto["iterations"])
        lanes = int(crypto["lanes"])
    except (KeyError, TypeError, ValueError) as exc:
        raise IntegrityError("Malformed encryption parameters in manifest.") from exc

    if not 8 * 1024 <= memory_kib <= 1024 * 1024:
        raise IntegrityError("Argon2 memory setting is outside safe limits.")
    if not 1 <= iterations <= 10 or not 1 <= lanes <= 16:
        raise IntegrityError("Argon2 work setting is outside safe limits.")
    if len(salt) < 16 or len(salt) > 64:
        raise IntegrityError("Invalid Argon2 salt length.")

    kdf = Argon2id(
        salt=salt,
        length=32,
        iterations=iterations,
        lanes=lanes,
        memory_cost=memory_kib,
    )
    return kdf.derive(password.encode("utf-8"))


def _password_slot_aad(crypto: dict[str, Any]) -> bytes:
    try:
        value = {
            "domain": "Twisted Mirror Password Slot v1",
            "slot_id": str(crypto["slot_id"]),
            "kdf": str(crypto["kdf"]),
            "salt": str(crypto["salt"]),
            "memory_kib": int(crypto["memory_kib"]),
            "iterations": int(crypto["iterations"]),
            "lanes": int(crypto["lanes"]),
            "wrap_cipher": str(crypto["wrap_cipher"]),
        }
    except (KeyError, TypeError, ValueError) as exc:
        raise IntegrityError("Malformed password-slot parameters in manifest.") from exc
    return _canonical_json(value)


def create_password_slot(password: str) -> PasswordSlot:
    """Create one Argon2-unlocked random key for a distinct password group."""

    if not password:
        raise ValueError("A password slot cannot use an empty password.")
    salt = os.urandom(ARGON2_SALT_BYTES)
    wrap_nonce = os.urandom(AES_GCM_NONCE_BYTES)
    crypto: dict[str, Any] = {
        "key_mode": "password-slot-v1",
        "slot_id": str(uuid.uuid4()),
        "kdf": "Argon2id",
        "salt": base64.b64encode(salt).decode("ascii"),
        "memory_kib": ARGON2_MEMORY_KIB,
        "iterations": ARGON2_ITERATIONS,
        "lanes": ARGON2_LANES,
        "wrap_cipher": "AES-256-GCM",
        "wrap_nonce": base64.b64encode(wrap_nonce).decode("ascii"),
        "key_derivation": "HKDF-SHA256",
    }
    slot_key = os.urandom(32)
    kek = _derive_key(password, crypto)
    crypto["wrapped_key"] = base64.b64encode(
        AESGCM(kek).encrypt(wrap_nonce, slot_key, _password_slot_aad(crypto))
    ).decode("ascii")
    return PasswordSlot(crypto=crypto, key=slot_key)


def password_slot_id(manifest: dict[str, Any]) -> str | None:
    crypto = manifest.get("crypto")
    if not isinstance(crypto, dict) or crypto.get("key_mode") != "password-slot-v1":
        return None
    value = str(crypto.get("slot_id", ""))
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return None


def unlock_password_slot(manifest: dict[str, Any], password: str) -> bytes:
    """Unlock a v3 slot once; callers may cache the returned key in memory."""

    crypto = manifest.get("crypto")
    if not isinstance(crypto, dict) or crypto.get("key_mode") != "password-slot-v1":
        raise UnsupportedCapsuleError("This capsule does not use a password slot.")
    if (
        crypto.get("kdf") != "Argon2id"
        or crypto.get("wrap_cipher") != "AES-256-GCM"
        or crypto.get("key_derivation") != "HKDF-SHA256"
    ):
        raise UnsupportedCapsuleError("This password slot uses unsupported cryptography.")
    if password_slot_id(manifest) is None:
        raise IntegrityError("Password slot has an invalid identifier.")
    try:
        wrap_nonce = base64.b64decode(crypto["wrap_nonce"], validate=True)
        wrapped_key = base64.b64decode(crypto["wrapped_key"], validate=True)
    except (KeyError, TypeError, ValueError, binascii.Error) as exc:
        raise IntegrityError("Malformed wrapped password-slot key.") from exc
    if len(wrap_nonce) != AES_GCM_NONCE_BYTES or len(wrapped_key) != 48:
        raise IntegrityError("Password-slot key material has an invalid length.")
    kek = _derive_key(password, crypto)
    try:
        key = AESGCM(kek).decrypt(
            wrap_nonce, wrapped_key, _password_slot_aad(crypto)
        )
    except InvalidTag as exc:
        raise DecryptionError("Incorrect password for this password slot.") from exc
    if len(key) != 32:
        raise IntegrityError("Password slot produced an invalid key.")
    return key


def _capsule_key(slot_key: bytes, capsule_id: str) -> bytes:
    if len(slot_key) != 32:
        raise IntegrityError("Password slot key has an invalid length.")
    try:
        capsule_bytes = uuid.UUID(capsule_id).bytes
    except ValueError as exc:
        raise IntegrityError("Capsule identifier is invalid.") from exc
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=b"Twisted Mirror capsule key v1\x00" + capsule_bytes,
    ).derive(slot_key)


def _encryption_aad(manifest: dict[str, Any]) -> bytes:
    payload = manifest["payload"]
    crypto = manifest["crypto"]
    aad = {
        "schema": manifest["schema"],
        "version": manifest["version"],
        "capsule_id": manifest["capsule_id"],
        "profile": manifest["profile"],
        "payload_compression": payload["compression"],
        "details_encrypted": bool(manifest.get("details_encrypted", False)),
        "crypto": {
            "cipher": crypto["cipher"],
            "kdf": crypto["kdf"],
            "salt": crypto["salt"],
            "nonce": crypto["nonce"],
            "memory_kib": crypto["memory_kib"],
            "iterations": crypto["iterations"],
            "lanes": crypto["lanes"],
        },
    }
    return _canonical_json(aad)


def _slot_encryption_aad(manifest: dict[str, Any]) -> bytes:
    payload = manifest["payload"]
    crypto = manifest["crypto"]
    aad = {
        "schema": manifest["schema"],
        "version": manifest["version"],
        "capsule_id": manifest["capsule_id"],
        "profile": manifest["profile"],
        "payload_compression": payload["compression"],
        "details_encrypted": bool(manifest.get("details_encrypted", False)),
        "crypto": {
            key: crypto[key]
            for key in (
                "cipher",
                "nonce",
                "key_mode",
                "slot_id",
                "kdf",
                "salt",
                "memory_kib",
                "iterations",
                "lanes",
                "wrap_cipher",
                "wrap_nonce",
                "wrapped_key",
                "key_derivation",
            )
        },
    }
    return _canonical_json(aad)


def _private_part(
    capsule_id: str, index: int, count: int, text_part: str
) -> bytes:
    text_bytes = text_part.encode("ascii")
    compressed = zlib.compress(text_bytes, 6)
    header = _PRIVATE_HEADER.pack(
        PRIVATE_MAGIC,
        PRIVATE_HEADER_VERSION,
        1,
        0,
        uuid.UUID(capsule_id).bytes,
        index,
        count,
        len(text_bytes),
    )
    return make_chunk(PRIVATE_CHUNK_TYPE, header + compressed)


def _decode_private_part(
    data: bytes, *, max_text_bytes: int
) -> tuple[str, int, int, str]:
    if len(data) < _PRIVATE_PREFIX_BYTES:
        raise IntegrityError("Truncated tmDc part header.")
    magic, version, flags, reserved, capsule_bytes, index, count, text_length = (
        _PRIVATE_HEADER.unpack(data[:_PRIVATE_PREFIX_BYTES])
    )
    if magic != PRIVATE_MAGIC or version != PRIVATE_HEADER_VERSION:
        raise IntegrityError("Unsupported tmDc part header.")
    if reserved != 0 or flags & ~1:
        raise IntegrityError("Unsupported tmDc flags.")
    if count < 1 or index >= count:
        raise IntegrityError("Invalid tmDc part index.")
    if text_length > max_text_bytes:
        raise IntegrityError("tmDc text part exceeds the configured limit.")
    payload = data[_PRIVATE_PREFIX_BYTES:]
    if flags & 1:
        text_bytes = _bounded_decompress(payload, text_length, "tmDc text")
    else:
        text_bytes = payload
    if len(text_bytes) != text_length:
        raise IntegrityError("tmDc text length does not match its header.")
    try:
        text = text_bytes.decode("ascii")
    except UnicodeDecodeError as exc:
        raise IntegrityError("tmDc payload is not Base64 text.") from exc
    return str(uuid.UUID(bytes=capsule_bytes)), index, count, text


def _spool_chunk(stream: BinaryIO, chunk: bytes) -> None:
    stream.write(_SPOOL_LENGTH.pack(len(chunk)))
    stream.write(chunk)


def iter_spooled_chunks(path: str | os.PathLike[str]) -> Iterator[bytes]:
    """Yield one encoded PNG chunk at a time from a capsule-build spool."""

    with Path(path).open("rb") as stream:
        while True:
            header = stream.read(_SPOOL_LENGTH.size)
            if not header:
                return
            if len(header) != _SPOOL_LENGTH.size:
                raise IntegrityError("Capsule chunk spool is truncated.")
            length = _SPOOL_LENGTH.unpack(header)[0]
            if length < 12 or length > MAX_CHUNK_TEXT_BYTES * 2 + 4096:
                raise IntegrityError("Capsule chunk spool contains an invalid chunk length.")
            chunk = stream.read(length)
            if len(chunk) != length:
                raise IntegrityError("Capsule chunk spool is truncated.")
            yield chunk


def _snapshot_target(source: Path, destination: Path, target: TargetMetadata, expected_stamp=None) -> None:
    digest = hashlib.sha256()
    size = 0
    if expected_stamp is None:
        input_stream = source.open("rb")
    else:
        # Imported paths are revalidated before opening; the file descriptor
        # identity is checked before any bytes are consumed. O_NOFOLLOW is
        # additionally enforced where the platform exposes it.
        from .pending_folders import FileStamp
        expected_stamp.verify(source)
        flags = os.O_RDONLY | getattr(os,"O_BINARY",0) | getattr(os,"O_NOFOLLOW",0) | getattr(os,"O_NONBLOCK",0)
        fd = os.open(source,flags)
        try:
            if FileStamp.from_stat(os.fstat(fd)) != expected_stamp:
                raise TargetValidationError("Pending target changed; remove and add it again.")
            input_stream = os.fdopen(fd,"rb")
        except BaseException:
            os.close(fd)
            raise
    with input_stream, destination.open("wb") as output_stream:
        while block := input_stream.read(_IO_BLOCK):
            size += len(block)
            if size > target.size:
                raise TargetValidationError(
                    "Target changed while it was being inspected; load it again and retry."
                )
            digest.update(block)
            output_stream.write(block)
    if expected_stamp is not None:
        expected_stamp.verify(source)
    if size != target.size or digest.hexdigest() != target.sha256:
        raise TargetValidationError(
            "Target changed while it was being inspected; load it again and retry."
        )


def _compress_snapshot(source: Path, destination: Path) -> int:
    compressor = zlib.compressobj(level=9)
    size = 0
    with source.open("rb") as input_stream, destination.open("wb") as output_stream:
        while block := input_stream.read(_IO_BLOCK):
            encoded = compressor.compress(block)
            output_stream.write(encoded)
            size += len(encoded)
        encoded = compressor.flush()
        output_stream.write(encoded)
        size += len(encoded)
    return size


def _file_stats(path: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        while block := stream.read(_IO_BLOCK):
            size += len(block)
            digest.update(block)
    return size, digest.hexdigest()


def _encrypt_payload_file(
    transformed: Path,
    destination: Path,
    *,
    target: TargetMetadata,
    key: bytes,
    nonce: bytes,
    aad: bytes,
) -> None:
    metadata = _canonical_json(target.as_dict())
    if len(metadata) > MAX_MANIFEST_TEXT_BYTES:
        raise TargetValidationError("Target metadata exceeds the encrypted-package limit.")
    encryptor = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
    encryptor.authenticate_additional_data(aad)
    with transformed.open("rb") as input_stream, destination.open("wb") as output_stream:
        prefix = ENCRYPTED_PACKAGE_MAGIC + struct.pack(">I", len(metadata)) + metadata
        output_stream.write(encryptor.update(prefix))
        while block := input_stream.read(_IO_BLOCK):
            output_stream.write(encryptor.update(block))
        output_stream.write(encryptor.finalize())
        output_stream.write(encryptor.tag)


def append_capsule_chunks(
    spool: BinaryIO,
    target_path: str | os.PathLike[str],
    options: BuildOptions,
    *,
    manifest_extras: dict[str, Any] | None = None,
    password_slot: PasswordSlot | None = None,
    capsule_id: str | None = None,
    expected_source=None,
) -> tuple[dict[str, Any], TargetMetadata]:
    """Build a capsule with bounded memory and append encoded chunks to a spool."""

    if options.profile not in (STANDARD_PROFILE, PRIVATE_PROFILE):
        raise ValueError(f"Unknown capsule profile: {options.profile}")
    if not MIN_CHUNK_TEXT_BYTES <= options.chunk_text_bytes <= MAX_CHUNK_TEXT_BYTES:
        raise ValueError("Chunk text size must be between 64 KiB and 1 MiB.")
    if options.compression not in {"auto", "always", "never"}:
        raise ValueError(f"Unknown compression mode: {options.compression}")
    chunk_text_bytes = options.chunk_text_bytes - (options.chunk_text_bytes % 4)
    if expected_source is None:
        source = Path(target_path).resolve()
        target = inspect_target(source, options.max_target_bytes, allow_generic=options.allow_generic)
        expected_stamp = None
    else:
        from .pending_folders import lexical_path
        source = lexical_path(target_path)
        target, expected_stamp = expected_source
        expected_stamp.verify(source)
        if target.size > options.max_target_bytes:
            raise TargetValidationError("Pending target exceeds the configured size limit.")
        if target.kind == "generic" and not options.allow_generic:
            raise TargetValidationError("Generic target import was not enabled.")


    with tempfile.TemporaryDirectory(prefix="twisted-mirror-build-") as temporary_name:
        temporary = Path(temporary_name)
        snapshot = temporary / "target.bin"
        compressed = temporary / "target.zlib"
        encrypted_path = temporary / "payload.gcm"
        _snapshot_target(source, snapshot, target, expected_stamp)

        transformed = snapshot
        payload_compression = "none"
        if options.compression != "never":
            compressed_size = _compress_snapshot(snapshot, compressed)
            if options.compression == "always" or compressed_size <= math.floor(target.size * 0.98):
                transformed = compressed
                payload_compression = "zlib"

        capsule_id = capsule_id or str(uuid.uuid4())
        try:
            capsule_id = str(uuid.UUID(capsule_id))
        except (ValueError, AttributeError) as exc:
            raise TargetValidationError("Capsule identifier is not a valid UUID.") from exc
        encrypted = bool(options.password or password_slot)
        manifest_version = PASSWORD_SLOT_FORMAT_VERSION if encrypted else (
            LEGACY_FORMAT_VERSION if target.kind == "image" else FORMAT_VERSION
        )
        manifest: dict[str, Any] = {
            "schema": MANIFEST_SCHEMA,
            "version": manifest_version,
            "capsule_id": capsule_id,
            "profile": options.profile,
            "created_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "software": f"{APP_NAME} {APP_VERSION}",
            "details_encrypted": bool(encrypted and options.hide_encrypted_details),
            "payload": {
                "encoding": "base64",
                "compression": payload_compression,
                "encrypted": encrypted,
                "chunk_text_bytes": chunk_text_bytes,
            },
        }
        if manifest_extras:
            for key_name in ("collection", "host"):
                value = manifest_extras.get(key_name)
                if isinstance(value, dict):
                    manifest[key_name] = dict(value)

        if encrypted:
            nonce = os.urandom(AES_GCM_NONCE_BYTES)
            active_slot = password_slot or create_password_slot(options.password or "")
            manifest["crypto"] = dict(active_slot.crypto)
            manifest["crypto"].update(
                {
                    "cipher": "AES-256-GCM",
                    "nonce": base64.b64encode(nonce).decode("ascii"),
                }
            )
            key = _capsule_key(active_slot.key, capsule_id)
            _encrypt_payload_file(
                transformed,
                encrypted_path,
                target=target,
                key=key,
                nonce=nonce,
                aad=_slot_encryption_aad(manifest),
            )
            payload_path = encrypted_path
            manifest["target"] = (
                {"name": "Encrypted target", "details_encrypted": True}
                if manifest["details_encrypted"]
                else target.as_dict()
            )
        else:
            manifest["crypto"] = None
            manifest["target"] = target.as_dict()
            payload_path = transformed

        payload_size, payload_digest = _file_stats(payload_path)
        encoded_size = 4 * math.ceil(payload_size / 3)
        raw_part_bytes = (chunk_text_bytes // 4) * 3
        part_count = max(1, math.ceil(payload_size / raw_part_bytes))
        manifest["payload"].update(
            {
                "part_count": part_count,
                "encoded_size": encoded_size,
                "transformed_size": payload_size,
                "sha256": payload_digest,
            }
        )

        _spool_chunk(
            spool,
            encode_itxt(MANIFEST_KEYWORD, _pretty_json(manifest), compressed=False),
        )
        with payload_path.open("rb") as payload_stream:
            for index in range(part_count):
                segment = base64.b64encode(payload_stream.read(raw_part_bytes)).decode("ascii")
                if options.profile == STANDARD_PROFILE:
                    value = f"{_STANDARD_PREFIX}|{capsule_id}|{index}|{part_count}|{segment}"
                    chunk = encode_itxt(DATA_KEYWORD, value, compressed=True)
                else:
                    chunk = _private_part(capsule_id, index, part_count, segment)
                _spool_chunk(spool, chunk)
            if payload_stream.read(1):
                raise IntegrityError("Payload changed while capsule chunks were generated.")
        return manifest, target


def build_capsule_chunks(
    target_path: str | os.PathLike[str],
    options: BuildOptions,
    *,
    manifest_extras: dict[str, Any] | None = None,
    password_slot: PasswordSlot | None = None,
) -> tuple[list[bytes], dict[str, Any], TargetMetadata]:
    with tempfile.NamedTemporaryFile(prefix="twisted-mirror-chunks-", delete=False) as spool:
        spool_path = Path(spool.name)
        manifest, target = append_capsule_chunks(
            spool,
            target_path,
            options,
            manifest_extras=manifest_extras,
            password_slot=password_slot,
        )
    try:
        return list(iter_spooled_chunks(spool_path)), manifest, target
    finally:
        spool_path.unlink(missing_ok=True)


def _read_manifests(
    path: Path, png_info: PngInfo | HostInfo | None = None
) -> tuple[PngInfo | HostInfo, list[tuple[dict[str, Any], ChunkInfo]]]:
    png_info = png_info or scan_host(path)
    manifests: list[tuple[dict[str, Any], ChunkInfo]] = []
    for chunk in png_info.chunks:
        if chunk.type_code != b"iTXt":
            continue
        if text_chunk_keyword(path, chunk) != MANIFEST_KEYWORD:
            continue
        data = read_chunk_data(path, chunk, max_bytes=MAX_MANIFEST_TEXT_BYTES + 256)
        keyword, text, _ = decode_itxt(data, max_text_bytes=MAX_MANIFEST_TEXT_BYTES)
        if keyword != MANIFEST_KEYWORD:
            continue
        try:
            manifest = json.loads(text)
        except json.JSONDecodeError as exc:
            raise IntegrityError(f"Malformed Twisted Mirror manifest JSON: {exc}") from exc
        if not isinstance(manifest, dict):
            raise IntegrityError("Twisted Mirror manifest must be a JSON object.")
        if manifest.get("schema") != MANIFEST_SCHEMA:
            continue
        if manifest.get("version") not in SUPPORTED_FORMAT_VERSIONS:
            raise UnsupportedCapsuleError(
                f"Unsupported Twisted Mirror format version: {manifest.get('version')}"
            )
        manifests.append((manifest, chunk))
    return png_info, manifests


def _read_part(
    path: Path,
    chunk: ChunkInfo,
    profile: str,
    max_text: int,
) -> tuple[str, int, int, bytes]:
    if profile == STANDARD_PROFILE:
        data = read_chunk_data(path, chunk, max_bytes=max_text * 2 + 512)
        keyword, text, _ = decode_itxt(data, max_text_bytes=max_text + 128)
        if keyword != DATA_KEYWORD:
            raise IntegrityError("Unexpected standard-text chunk keyword.")
        fields = text.split("|", 4)
        if len(fields) != 5 or fields[0] != _STANDARD_PREFIX:
            raise IntegrityError("Malformed standard-text part prefix.")
        try:
            segment = fields[4].encode("ascii")
        except UnicodeEncodeError as exc:
            raise IntegrityError("Standard-text payload is not Base64 text.") from exc
        return fields[1], int(fields[2]), int(fields[3]), segment
    if profile == PRIVATE_PROFILE:
        data = read_chunk_data(path, chunk, max_bytes=max_text * 2 + 512)
        capsule_id, index, count, segment = _decode_private_part(
            data, max_text_bytes=max_text
        )
        return capsule_id, index, count, segment.encode("ascii")
    raise IntegrityError(f"Unsupported capsule profile: {profile}")


def _collect_part_references(
    path: Path, png_info: Any, manifest: dict[str, Any]
) -> tuple[dict[int, _PartReference], list[int], list[str]]:
    capsule_id = str(manifest.get("capsule_id", ""))
    profile = str(manifest.get("profile", ""))
    payload_info = manifest.get("payload")
    if not isinstance(payload_info, dict):
        return {}, [], ["Manifest payload field is missing."]
    try:
        expected = int(payload_info["part_count"])
        max_text = int(payload_info.get("chunk_text_bytes", DEFAULT_CHUNK_TEXT_BYTES)) + 256
    except (KeyError, TypeError, ValueError):
        return {}, [], ["Manifest contains an invalid part count."]
    if expected < 1 or expected > 1_000_000:
        return {}, [], ["Manifest part count is outside safe limits."]
    if not MIN_CHUNK_TEXT_BYTES <= max_text - 256 <= MAX_CHUNK_TEXT_BYTES:
        return {}, [], ["Manifest chunk size is outside supported limits."]

    parts: dict[int, _PartReference] = {}
    duplicates: list[int] = []
    errors: list[str] = []

    for chunk in png_info.chunks:
        try:
            if profile == STANDARD_PROFILE:
                if chunk.type_code != b"iTXt" or text_chunk_keyword(path, chunk) != DATA_KEYWORD:
                    continue
            elif profile == PRIVATE_PROFILE:
                if chunk.type_code != PRIVATE_CHUNK_TYPE:
                    continue
            else:
                errors.append(f"Unsupported capsule profile: {profile}")
                break

            part_capsule_id, index, count, _ = _read_part(
                path, chunk, profile, max_text
            )
            if part_capsule_id != capsule_id:
                continue

            if count != expected or index < 0 or index >= expected:
                errors.append(f"Part {index} has an inconsistent count or index.")
                continue
            if index in parts:
                duplicates.append(index)
            else:
                parts[index] = _PartReference(chunk=chunk, index=index, count=count)
        except (IntegrityError, UnicodeError, ValueError) as exc:
            errors.append(f"Chunk #{chunk.index}: {exc}")

    return parts, sorted(set(duplicates)), errors


def _stream_payload(
    path: Path,
    manifest: dict[str, Any],
    parts: dict[int, _PartReference],
    max_payload_bytes: int,
    destination: BinaryIO | None = None,
    context: OperationContext | None = None,
) -> tuple[int, str]:
    payload_info = manifest.get("payload")
    if not isinstance(payload_info, dict):
        raise IntegrityError("Manifest payload field is not an object.")
    try:
        expected = int(payload_info["part_count"])
        transformed_size = int(payload_info["transformed_size"])
        max_text = (
            int(payload_info.get("chunk_text_bytes", DEFAULT_CHUNK_TEXT_BYTES))
            + 256
        )
        declared_encoded_size = int(payload_info["encoded_size"])
    except (KeyError, TypeError, ValueError) as exc:
        raise IntegrityError("Manifest contains invalid payload size fields.") from exc
    if expected < 1 or expected > 1_000_000:
        raise IntegrityError("Manifest part count is outside safe limits.")
    if transformed_size < 0 or transformed_size > max_payload_bytes + 2 * 1024 * 1024:
        raise IntegrityError("Transformed payload exceeds the configured safety limit.")
    if not MIN_CHUNK_TEXT_BYTES <= max_text - 256 <= MAX_CHUNK_TEXT_BYTES:
        raise IntegrityError("Manifest chunk size is outside supported limits.")
    if declared_encoded_size < 0:
        raise IntegrityError("Manifest encoded payload size is invalid.")
    profile = str(manifest.get("profile", ""))
    encoded_size = 0
    decoded_size = 0
    digest = hashlib.sha256()
    for index in range(expected):
        if context is not None:
            context.report(
                "reveal",
                index,
                expected,
                f"Reading payload part {index + 1} of {expected}",
                "blue",
            )
        reference = parts.get(index)
        if reference is None:
            raise IntegrityError(f"Missing payload part {index}.")
        part_capsule_id, part_index, count, segment = _read_part(
            path, reference.chunk, profile, max_text
        )
        if (
            part_capsule_id != manifest.get("capsule_id")
            or part_index != index
            or count != expected
        ):
            raise IntegrityError(f"Payload part {index} changed during decoding.")
        encoded_size += len(segment)
        try:
            block = base64.b64decode(segment, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise IntegrityError("Payload contains invalid Base64 text.") from exc
        decoded_size += len(block)
        if decoded_size > transformed_size:
            raise IntegrityError("Transformed payload exceeds its declared size.")
        digest.update(block)
        if destination is not None:
            destination.write(block)
    if encoded_size != declared_encoded_size:
        raise IntegrityError("Encoded payload size does not match the manifest.")
    if decoded_size != transformed_size:
        raise IntegrityError("Transformed payload size does not match the manifest.")
    hexdigest = digest.hexdigest()
    if hexdigest != payload_info.get("sha256"):
        raise IntegrityError("Transformed payload SHA-256 does not match the manifest.")
    return decoded_size, hexdigest


def build_capsule_index(
    path: str | os.PathLike[str],
    *,
    max_payload_bytes: int,
    verify_payload: bool = False,
    png_info: PngInfo | HostInfo | None = None,
    context: OperationContext | None = None,
) -> CapsuleIndex:
    """Index manifests and payload parts in one pass over the PNG chunk table."""

    host_path = Path(path).resolve()
    png_info = png_info or scan_host(host_path, context=context)
    png_info, manifest_entries = _read_manifests(host_path, png_info)
    manifests = [item[0] for item in manifest_entries]
    manifest_chunks = {
        str(manifest.get("capsule_id", "")): chunk.index
        for manifest, chunk in manifest_entries
    }
    expected_by_id: dict[str, tuple[str, int, int]] = {}
    manifest_counts = Counter(str(m.get("capsule_id", "")) for m in manifests)
    for manifest in manifests:
        payload = manifest.get("payload", {})
        try:
            expected_by_id[str(manifest.get("capsule_id", ""))] = (
                str(manifest.get("profile", "")),
                int(payload.get("part_count", 0)),
                int(payload.get("chunk_text_bytes", DEFAULT_CHUNK_TEXT_BYTES)) + 256,
            )
        except (AttributeError, TypeError, ValueError):
            continue

    parts_by_capsule: dict[str, dict[int, _PartReference]] = {
        capsule_id: {} for capsule_id in expected_by_id
    }
    duplicates_by_capsule: dict[str, list[int]] = {
        capsule_id: [] for capsule_id in expected_by_id
    }
    errors_by_capsule: dict[str, list[str]] = {
        capsule_id: [] for capsule_id in expected_by_id
    }
    max_standard = min(MAX_CHUNK_TEXT_BYTES + 256, max(
        (
            item[2]
            for item in expected_by_id.values()
            if item[0] == STANDARD_PROFILE
        ),
        default=DEFAULT_CHUNK_TEXT_BYTES + 256,
    ))
    max_private = min(MAX_CHUNK_TEXT_BYTES + 256, max(
        (
            item[2]
            for item in expected_by_id.values()
            if item[0] == PRIVATE_PROFILE
        ),
        default=DEFAULT_CHUNK_TEXT_BYTES + 256,
    ))
    candidates = [
        chunk
        for chunk in png_info.chunks
        if chunk.type_code == PRIVATE_CHUNK_TYPE
        or (
            chunk.type_code == b"iTXt"
            and text_chunk_keyword(host_path, chunk) == DATA_KEYWORD
        )
    ]
    for position, chunk in enumerate(candidates, start=1):
        if context is not None:
            context.report(
                "index",
                position,
                len(candidates),
                "Indexing capsule parts",
                "blue",
            )
        profile = PRIVATE_PROFILE if chunk.type_code == PRIVATE_CHUNK_TYPE else STANDARD_PROFILE
        try:
            capsule_id, index, count, _ = _read_part(
                host_path,
                chunk,
                profile,
                max_private if profile == PRIVATE_PROFILE else max_standard,
            )
        except (IntegrityError, UnicodeError, ValueError):
            # An unparseable ancillary chunk cannot safely be attributed to a
            # particular capsule. Missing-part validation below still catches
            # damage to an owned payload.
            continue
        expected_info = expected_by_id.get(capsule_id)
        if expected_info is None or expected_info[0] != profile:
            continue
        expected = expected_info[1]
        if count != expected or index < 0 or index >= expected:
            errors_by_capsule[capsule_id].append(
                f"Part {index} has an inconsistent count or index."
            )
            continue
        parts = parts_by_capsule[capsule_id]
        if index in parts:
            duplicates_by_capsule[capsule_id].append(index)
        else:
            parts[index] = _PartReference(chunk=chunk, index=index, count=count)

    inspections: list[CapsuleInspection] = []
    for manifest in manifests:
        capsule_id = str(manifest.get("capsule_id", ""))
        profile = str(manifest.get("profile", ""))
        payload_info = manifest.get("payload", {})
        header_errors: list[str] = []
        if not isinstance(payload_info, dict):
            payload_info = {}
            header_errors.append("Manifest payload field is not an object.")
        try:
            expected = int(payload_info.get("part_count", 0) or 0)
        except (TypeError, ValueError):
            expected = 0
            header_errors.append("Manifest contains an invalid part count.")
        if not 0 < expected <= 1_000_000 or profile not in {STANDARD_PROFILE, PRIVATE_PROFILE}:
            header_errors.append("Manifest part count or storage profile is unsupported.")
        if manifest_counts[capsule_id] > 1:
            header_errors.append("Duplicate capsule manifest.")
        encrypted = bool(payload_info.get("encrypted", False))
        try:
            uuid.UUID(capsule_id)
        except ValueError:
            header_errors.append("The manifest capsule identifier is not a UUID.")
        parts = parts_by_capsule.get(capsule_id, {})
        duplicates = sorted(set(duplicates_by_capsule.get(capsule_id, [])))
        part_errors = list(errors_by_capsule.get(capsule_id, []))
        errors = header_errors + part_errors
        missing = (
            [index for index in range(expected) if index not in parts]
            if 0 < expected <= 1_000_000
            else []
        )
        if verify_payload and not errors and not missing and not duplicates:
            try:
                _stream_payload(host_path, manifest, parts, max_payload_bytes)
            except IntegrityError as exc:
                errors.append(str(exc))
        status = "corrupt" if errors or missing or duplicates else (
            "locked" if encrypted else "valid"
        )
        inspections.append(
            CapsuleInspection(
                capsule_id=capsule_id,
                manifest=manifest,
                status=status,
                encrypted=encrypted,
                profile=profile,
                expected_parts=expected,
                found_parts=len(parts),
                missing_parts=missing,
                duplicate_parts=duplicates,
                errors=errors,
            )
        )
    return CapsuleIndex(
        png_info=png_info,
        inspections=tuple(inspections),
        parts_by_capsule=parts_by_capsule,
        manifest_chunks=manifest_chunks,
    )


def inspect_capsules(
    path: str | os.PathLike[str], *, max_payload_bytes: int, verify_payload: bool = True
) -> list[CapsuleInspection]:
    return list(
        build_capsule_index(
            path,
            max_payload_bytes=max_payload_bytes,
            verify_payload=verify_payload,
        ).inspections
    )


def _select_inspection(
    inspections: list[CapsuleInspection], capsule_id: str | None
) -> CapsuleInspection:
    if not inspections:
        raise CapsuleNotFoundError("No Twisted Mirror capsule was found.")
    if capsule_id is None:
        return inspections[0]
    for inspection in inspections:
        if inspection.capsule_id == capsule_id:
            return inspection
    raise CapsuleNotFoundError(f"Capsule {capsule_id} was not found.")


def _decrypt_payload_file(
    payload_path: Path,
    package_path: Path,
    manifest: dict[str, Any],
    password: str | None,
    unlocked_slot_key: bytes | None = None,
) -> None:
    crypto = manifest.get("crypto")
    if not isinstance(crypto, dict):
        raise IntegrityError("Encrypted capsule has no cryptographic parameters.")
    if crypto.get("cipher") != "AES-256-GCM":
        raise UnsupportedCapsuleError("Unsupported capsule cipher.")
    try:
        nonce = base64.b64decode(crypto["nonce"], validate=True)
    except (KeyError, ValueError, binascii.Error) as exc:
        raise IntegrityError("Invalid AES-GCM nonce in manifest.") from exc
    if len(nonce) != AES_GCM_NONCE_BYTES:
        raise IntegrityError("Invalid AES-GCM nonce length.")
    payload_size = payload_path.stat().st_size
    if payload_size < 16:
        raise IntegrityError("Encrypted payload is shorter than its authentication tag.")
    if crypto.get("key_mode") == "password-slot-v1":
        slot_key = unlocked_slot_key
        if slot_key is None:
            if not password:
                raise PasswordRequiredError("This password slot is locked.")
            slot_key = unlock_password_slot(manifest, password)
        key = _capsule_key(slot_key, str(manifest.get("capsule_id", "")))
        aad = _slot_encryption_aad(manifest)
    else:
        if not password:
            raise PasswordRequiredError("This capsule is password-protected.")
        key = _derive_key(password, crypto)
        aad = _encryption_aad(manifest)
    with payload_path.open("rb") as input_stream:
        input_stream.seek(payload_size - 16)
        tag = input_stream.read(16)
        input_stream.seek(0)
        decryptor = Cipher(algorithms.AES(key), modes.GCM(nonce, tag)).decryptor()
        decryptor.authenticate_additional_data(aad)
        remaining = payload_size - 16
        try:
            with package_path.open("wb") as output_stream:
                while remaining:
                    block = input_stream.read(min(_IO_BLOCK, remaining))
                    if not block:
                        raise IntegrityError("Encrypted payload is truncated.")
                    remaining -= len(block)
                    output_stream.write(decryptor.update(block))
                output_stream.write(decryptor.finalize())
        except InvalidTag as exc:
            package_path.unlink(missing_ok=True)
            raise DecryptionError(
                "Incorrect password or altered encrypted capsule."
            ) from exc


def _encrypted_target_metadata(package_path: Path) -> tuple[TargetMetadata, int]:
    with package_path.open("rb") as stream:
        header = stream.read(8)
        if len(header) != 8 or header[:4] != ENCRYPTED_PACKAGE_MAGIC:
            raise IntegrityError("Encrypted package header is invalid.")
        private_size = struct.unpack(">I", header[4:8])[0]
        if private_size > MAX_MANIFEST_TEXT_BYTES:
            raise IntegrityError("Encrypted target metadata length is invalid.")
        private_bytes = stream.read(private_size)
        if len(private_bytes) != private_size:
            raise IntegrityError("Encrypted target metadata is truncated.")
    try:
        private_data = json.loads(private_bytes.decode("utf-8"))
        target = TargetMetadata.from_dict(private_data)
    except (UnicodeError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        raise IntegrityError("Encrypted target metadata is invalid.") from exc
    return target, 8 + private_size


def _restore_target_file(
    transformed_path: Path,
    transformed_offset: int,
    output_path: Path,
    target: TargetMetadata,
    compression: str,
) -> None:
    digest = hashlib.sha256()
    restored_size = 0

    def write_block(destination: BinaryIO, block: bytes) -> None:
        nonlocal restored_size
        restored_size += len(block)
        if restored_size > target.size:
            raise IntegrityError("Restored target exceeds its declared size.")
        digest.update(block)
        destination.write(block)

    with transformed_path.open("rb") as source, output_path.open("wb") as destination:
        source.seek(transformed_offset)
        if compression == "none":
            while block := source.read(_IO_BLOCK):
                write_block(destination, block)
        elif compression == "zlib":
            decoder = zlib.decompressobj()
            try:
                while block := source.read(_IO_BLOCK):
                    pending = block
                    while pending:
                        limit = min(_IO_BLOCK, target.size - restored_size + 1)
                        decoded = decoder.decompress(pending, max(1, limit))
                        write_block(destination, decoded)
                        pending = decoder.unconsumed_tail
                        if pending and not decoded and restored_size >= target.size:
                            raise IntegrityError("Target payload exceeds its declared size.")
                while True:
                    decoded = decoder.flush(_IO_BLOCK)
                    if not decoded:
                        break
                    write_block(destination, decoded)
            except zlib.error as exc:
                raise IntegrityError(f"Unable to decompress target payload: {exc}") from exc
            if not decoder.eof:
                raise IntegrityError("Target payload contains a truncated zlib stream.")
            if decoder.unused_data:
                raise IntegrityError("Target payload contains trailing compressed data.")
        else:
            raise UnsupportedCapsuleError(
                f"Unsupported payload compression: {compression}"
            )
        destination.flush()
        os.fsync(destination.fileno())
    if restored_size != target.size:
        raise IntegrityError("Restored target size does not match its metadata.")
    if digest.hexdigest() != target.sha256:
        raise IntegrityError("Restored target SHA-256 does not match its metadata.")


def decode_capsule_to_path(
    path: str | os.PathLike[str],
    output_path: str | os.PathLike[str],
    *,
    password: str | None = None,
    unlocked_slot_key: bytes | None = None,
    capsule_id: str | None = None,
    max_target_bytes: int,
    capsule_index: CapsuleIndex | None = None,
    context: OperationContext | None = None,
) -> DecodedCapsuleFile:
    host_path = Path(path).resolve()
    restored_path = Path(output_path).resolve()
    index_data = capsule_index or build_capsule_index(
        host_path,
        max_payload_bytes=max_target_bytes,
        verify_payload=False,
        context=context,
    )
    inspections = list(index_data.inspections)
    inspection = _select_inspection(inspections, capsule_id)
    if not inspection.valid_payload:
        messages = inspection.errors + [
            f"Missing parts: {inspection.missing_parts}" if inspection.missing_parts else "",
            f"Duplicate parts: {inspection.duplicate_parts}" if inspection.duplicate_parts else "",
        ]
        raise IntegrityError("; ".join(message for message in messages if message))

    manifest = inspection.manifest
    parts = index_data.parts_by_capsule.get(inspection.capsule_id, {})
    payload_info = manifest["payload"]
    if not restored_path.parent.is_dir():
        raise TargetValidationError("Decoded-target destination folder does not exist.")
    with tempfile.TemporaryDirectory(
        prefix="twisted-mirror-decode-", dir=restored_path.parent
    ) as temporary_name:
        temporary = Path(temporary_name)
        payload_path = temporary / "payload.bin"
        package_path = temporary / "package.bin"
        with payload_path.open("wb") as payload_stream:
            _stream_payload(
                host_path,
                manifest,
                parts,
                max_target_bytes,
                payload_stream,
                context,
            )

        if inspection.encrypted:
            if not password and unlocked_slot_key is None:
                raise PasswordRequiredError("This capsule is password-protected.")
            _decrypt_payload_file(
                payload_path,
                package_path,
                manifest,
                password,
                unlocked_slot_key,
            )
            target, transformed_offset = _encrypted_target_metadata(package_path)
            transformed_path = package_path
        else:
            target_data = manifest.get("target")
            if not isinstance(target_data, dict):
                raise IntegrityError("Manifest target metadata is missing.")
            try:
                target = TargetMetadata.from_dict(target_data)
            except (KeyError, TypeError, ValueError) as exc:
                raise IntegrityError("Manifest target metadata is invalid.") from exc
            transformed_path = payload_path
            transformed_offset = 0

        if target.size < 0 or target.size > max_target_bytes:
            raise IntegrityError("Decoded target exceeds the configured safety limit.")
        try:
            _restore_target_file(
                transformed_path,
                transformed_offset,
                restored_path,
                target,
                str(payload_info.get("compression", "")),
            )
        except Exception:
            restored_path.unlink(missing_ok=True)
            raise
    return DecodedCapsuleFile(
        path=restored_path, target=target, manifest=manifest
    )


def decode_capsule(
    path: str | os.PathLike[str],
    *,
    password: str | None = None,
    unlocked_slot_key: bytes | None = None,
    capsule_id: str | None = None,
    max_target_bytes: int,
) -> DecodedCapsule:
    """Compatibility API that returns bytes; file workflows use decode_capsule_to_path."""

    with tempfile.TemporaryDirectory(prefix="twisted-mirror-bytes-") as temporary_name:
        restored = Path(temporary_name) / "target.bin"
        decoded = decode_capsule_to_path(
            path,
            restored,
            password=password,
            unlocked_slot_key=unlocked_slot_key,
            capsule_id=capsule_id,
            max_target_bytes=max_target_bytes,
        )
        return DecodedCapsule(
            data=decoded.path.read_bytes(),
            target=decoded.target,
            manifest=decoded.manifest,
        )


def manifest_summary(inspection: CapsuleInspection) -> str:
    manifest = inspection.manifest
    target = manifest.get("target", {})
    payload = manifest.get("payload", {})
    name = target.get("name", "Unknown target")
    kind = target.get("kind", "image" if target.get("image_format") else "unknown")
    encryption = "Password-protected" if inspection.encrypted else "Not encrypted"
    return (
        f"Capsule: {inspection.capsule_id}\n"
        f"Status: {inspection.status}\n"
        f"Profile: {inspection.profile}\n"
        f"Target: {name}\n"
        f"Type: {kind}\n"
        f"Parts: {inspection.found_parts}/{inspection.expected_parts}\n"
        f"Encoding: {payload.get('encoding', 'unknown')}\n"
        f"Compression: {payload.get('compression', 'unknown')}\n"
        f"Security: {encryption}"
    )
