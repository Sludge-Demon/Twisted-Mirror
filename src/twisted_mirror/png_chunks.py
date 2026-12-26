from __future__ import annotations

import hashlib
import json
import os
import struct
import uuid
import zlib
from collections.abc import Iterable
from pathlib import Path
from typing import BinaryIO

from .constants import (
    DATA_KEYWORD,
    MANIFEST_KEYWORD,
    LAYOUT_KEYWORD,
    LAYOUT_OWNER,
    MAX_CHUNK_TEXT_BYTES,
    MAX_PNG_CHUNK_BYTES,
    MAX_PNG_CHUNKS,
    PNG_SIGNATURE,
    PRIVATE_CHUNK_TYPE,
    PRIVATE_MAGIC,
)
from .errors import InvalidPngError
from .models import ChunkInfo, PngInfo
from .operation_context import OperationContext

_KNOWN_CRITICAL = {b"IHDR", b"PLTE", b"IDAT", b"IEND"}
_COPY_BLOCK = 1024 * 1024


def _read_exact(stream: BinaryIO, length: int, label: str) -> bytes:
    value = stream.read(length)
    if len(value) != length:
        raise InvalidPngError(f"Unexpected end of file while reading {label}.")
    return value


def _valid_chunk_type(type_code: bytes) -> bool:
    return len(type_code) == 4 and all(
        65 <= value <= 90 or 97 <= value <= 122 for value in type_code
    )


def _stream_crc(stream: BinaryIO, type_code: bytes, length: int) -> int:
    checksum = zlib.crc32(type_code)
    remaining = length
    while remaining:
        block = stream.read(min(_COPY_BLOCK, remaining))
        if not block:
            raise InvalidPngError("Unexpected end of file inside a PNG chunk.")
        checksum = zlib.crc32(block, checksum)
        remaining -= len(block)
    return checksum & 0xFFFFFFFF


def scan_png(
    path: str | os.PathLike[str],
    *,
    verify_crc: bool = True,
    max_chunk_bytes: int = MAX_PNG_CHUNK_BYTES,
    context: OperationContext | None = None,
) -> PngInfo:
    """Strictly scan a PNG without decoding or retaining image data."""

    png_path = Path(path).resolve()
    if not png_path.is_file():
        raise InvalidPngError(f"PNG file does not exist: {png_path}")

    file_size = png_path.stat().st_size
    chunks: list[ChunkInfo] = []
    ihdr_data: bytes | None = None
    iend_offset = -1
    saw_idat = False
    saw_iend = False
    animated = False

    with png_path.open("rb") as stream:
        if _read_exact(stream, 8, "PNG signature") != PNG_SIGNATURE:
            raise InvalidPngError("The host is not a PNG file (signature mismatch).")

        while not saw_iend:
            if context is not None:
                context.report(
                    "inspect",
                    min(stream.tell(), file_size),
                    file_size,
                    "Reading PNG chunks",
                    "blue",
                )
            if len(chunks) >= MAX_PNG_CHUNKS:
                raise InvalidPngError("PNG contains an unreasonable number of chunks.")

            start = stream.tell()
            header = stream.read(8)
            if not header:
                raise InvalidPngError("PNG ended before its IEND chunk.")
            if len(header) != 8:
                raise InvalidPngError("Truncated PNG chunk header.")

            length, type_code = struct.unpack(">I4s", header)
            if length > max_chunk_bytes:
                raise InvalidPngError(
                    f"Chunk {type_code!r} is larger than the configured safety limit."
                )
            if not _valid_chunk_type(type_code):
                raise InvalidPngError(f"Invalid PNG chunk type: {type_code!r}")
            if not 65 <= type_code[2] <= 90:
                raise InvalidPngError(
                    f"Chunk {type_code.decode('ascii')} has its reserved bit set."
                )
            if type_code[0] < 97 and type_code not in _KNOWN_CRITICAL:
                raise InvalidPngError(
                    f"Unknown critical PNG chunk: {type_code.decode('ascii')}"
                )
            if length + 4 > file_size - stream.tell():
                raise InvalidPngError(
                    f"Chunk {type_code.decode('ascii')} extends beyond the file."
                )

            data_offset = stream.tell()
            if type_code == b"IHDR":
                data = _read_exact(stream, length, "IHDR data")
                calculated_crc = zlib.crc32(data, zlib.crc32(type_code)) & 0xFFFFFFFF
                ihdr_data = data
            else:
                calculated_crc = _stream_crc(stream, type_code, length)

            crc_offset = stream.tell()
            stored_crc = struct.unpack(">I", _read_exact(stream, 4, "chunk CRC"))[0]
            end = stream.tell()
            chunk = ChunkInfo(
                index=len(chunks),
                start=start,
                length=length,
                type_code=type_code,
                data_offset=data_offset,
                crc_offset=crc_offset,
                end=end,
                stored_crc=stored_crc,
                calculated_crc=calculated_crc,
            )
            if verify_crc and not chunk.crc_valid:
                raise InvalidPngError(
                    f"CRC mismatch in {chunk.type_name} chunk #{chunk.index}."
                )

            if not chunks and type_code != b"IHDR":
                raise InvalidPngError("IHDR must be the first PNG chunk.")
            if type_code == b"IHDR" and chunks:
                raise InvalidPngError("PNG contains more than one IHDR chunk.")
            if type_code == b"IDAT":
                saw_idat = True
            if type_code == b"acTL":
                animated = True
            if type_code == b"IEND":
                if length != 0:
                    raise InvalidPngError("IEND must have an empty data field.")
                iend_offset = start
                saw_iend = True
            chunks.append(chunk)

        if stream.tell() != file_size:
            raise InvalidPngError("Data found after IEND; the PNG is non-conforming.")

    if ihdr_data is None or len(ihdr_data) != 13:
        raise InvalidPngError("IHDR is missing or has an invalid length.")
    if not saw_idat:
        raise InvalidPngError("PNG has no IDAT image data.")

    width, height, bit_depth, color_type, compression, filtering, interlace = (
        struct.unpack(">IIBBBBB", ihdr_data)
    )
    if width == 0 or height == 0:
        raise InvalidPngError("PNG dimensions must be greater than zero.")
    if compression != 0 or filtering != 0 or interlace not in (0, 1):
        raise InvalidPngError("Unsupported PNG header method value.")

    return PngInfo(
        path=png_path,
        size=file_size,
        width=width,
        height=height,
        bit_depth=bit_depth,
        color_type=color_type,
        chunks=tuple(chunks),
        iend_offset=iend_offset,
        animated=animated,
    )


def read_chunk_data(
    path: str | os.PathLike[str],
    chunk: ChunkInfo,
    *,
    max_bytes: int | None = None,
) -> bytes:
    if max_bytes is not None and chunk.length > max_bytes:
        raise InvalidPngError(
            f"Chunk {chunk.type_name} exceeds the {max_bytes}-byte read limit."
        )
    if chunk.inline_data is not None or chunk.spans:
        return read_chunk_prefix(path, chunk, chunk.length)
    with Path(path).open("rb") as stream:
        stream.seek(chunk.data_offset)
        return _read_exact(stream, chunk.length, f"{chunk.type_name} data")


def read_chunk_prefix(
    path: str | os.PathLike[str], chunk: ChunkInfo, length: int
) -> bytes:
    if chunk.inline_data is not None:
        return chunk.inline_data[:length]
    if chunk.spans:
        result = bytearray()
        with Path(path).open("rb") as stream:
            for offset, size in chunk.spans:
                take = min(length - len(result), size)
                if take <= 0:
                    break
                stream.seek(offset)
                result.extend(_read_exact(stream, take, "capsule record"))
        return bytes(result)
    with Path(path).open("rb") as stream:
        stream.seek(chunk.data_offset)
        return stream.read(min(length, chunk.length))


def text_chunk_keyword(path: str | os.PathLike[str], chunk: ChunkInfo) -> str | None:
    if chunk.type_code not in (b"tEXt", b"zTXt", b"iTXt"):
        return None
    prefix = read_chunk_prefix(path, chunk, 80)
    separator = prefix.find(b"\x00")
    if separator < 1:
        return None
    try:
        return prefix[:separator].decode("latin-1")
    except UnicodeDecodeError:
        return None


def is_twisted_mirror_chunk(
    path: str | os.PathLike[str], chunk: ChunkInfo
) -> bool:
    if chunk.type_code == PRIVATE_CHUNK_TYPE:
        return read_chunk_prefix(path, chunk, len(PRIVATE_MAGIC)) == PRIVATE_MAGIC
    if chunk.type_code == b"iTXt":
        return text_chunk_keyword(path, chunk) in (MANIFEST_KEYWORD, DATA_KEYWORD, LAYOUT_KEYWORD)
    return False


def _read_itxt_text(path: Path, chunk: ChunkInfo) -> str | None:
    """Read bounded iTXt text for Twisted Mirror ownership detection."""

    try:
        data = read_chunk_data(
            path, chunk, max_bytes=MAX_CHUNK_TEXT_BYTES * 2 + 4096
        )
        keyword_end = data.find(b"\x00")
        if keyword_end < 1 or keyword_end > 79:
            return None
        cursor = keyword_end + 1
        if cursor + 2 > len(data):
            return None
        compressed = data[cursor]
        method = data[cursor + 1]
        cursor += 2
        if compressed not in (0, 1) or method != 0:
            return None
        for _ in range(2):
            cursor = data.find(b"\x00", cursor)
            if cursor < 0:
                return None
            cursor += 1
        payload = data[cursor:]
        if compressed:
            decoder = zlib.decompressobj()
            payload = decoder.decompress(payload, MAX_CHUNK_TEXT_BYTES + 1025)
            if (
                len(payload) > MAX_CHUNK_TEXT_BYTES + 1024
                or decoder.unconsumed_tail
                or not decoder.eof
            ):
                return None
        return payload.decode("utf-8")
    except (InvalidPngError, UnicodeError, zlib.error):
        return None


def twisted_mirror_chunk_id(
    path: str | os.PathLike[str], chunk: ChunkInfo
) -> str | None:
    """Return the capsule UUID owning a recognized Twisted Mirror chunk."""

    png_path = Path(path)
    if chunk.type_code == PRIVATE_CHUNK_TYPE:
        prefix = read_chunk_prefix(png_path, chunk, 24)
        if len(prefix) < 24 or prefix[:4] != PRIVATE_MAGIC:
            return None
        try:
            return str(uuid.UUID(bytes=prefix[8:24]))
        except ValueError:
            return None
    if chunk.type_code != b"iTXt":
        return None
    keyword = text_chunk_keyword(png_path, chunk)
    if keyword == LAYOUT_KEYWORD:
        return LAYOUT_OWNER
    if keyword not in (MANIFEST_KEYWORD, DATA_KEYWORD):
        return None
    text = _read_itxt_text(png_path, chunk)
    if text is None:
        return None
    try:
        if keyword == MANIFEST_KEYWORD:
            value = json.loads(text)
            capsule_id = str(value.get("capsule_id", ""))
        else:
            fields = text.split("|", 4)
            capsule_id = fields[1] if len(fields) == 5 and fields[0] == "TM1" else ""
        return str(uuid.UUID(capsule_id)) if capsule_id else None
    except (AttributeError, TypeError, ValueError, json.JSONDecodeError):
        return None


def make_chunk(type_code: bytes, data: bytes) -> bytes:
    if not _valid_chunk_type(type_code):
        raise ValueError(f"Invalid PNG chunk type: {type_code!r}")
    crc = zlib.crc32(data, zlib.crc32(type_code)) & 0xFFFFFFFF
    return struct.pack(">I4s", len(data), type_code) + data + struct.pack(">I", crc)


def _copy_exact(source: BinaryIO, destination: BinaryIO, length: int) -> None:
    remaining = length
    while remaining:
        block = source.read(min(_COPY_BLOCK, remaining))
        if not block:
            raise InvalidPngError("Source PNG changed or became truncated during copy.")
        destination.write(block)
        remaining -= len(block)


def write_png_with_chunks(
    host_path: str | os.PathLike[str],
    output_path: str | os.PathLike[str],
    new_chunks: Iterable[bytes],
    *,
    replace_existing: bool = True,
    remove_capsule_ids: set[str] | None = None,
) -> int:
    """Copy a PNG byte-for-byte while inserting chunks immediately before IEND."""

    info = scan_png(host_path)
    host = info.path
    output = Path(output_path)
    removed = 0
    inserted = iter(new_chunks)

    with host.open("rb") as source, output.open("wb") as destination:
        destination.write(_read_exact(source, 8, "PNG signature"))
        for chunk in info.chunks:
            remove_chunk = replace_existing and is_twisted_mirror_chunk(host, chunk)
            if not remove_chunk and remove_capsule_ids:
                remove_chunk = (
                    twisted_mirror_chunk_id(host, chunk) in remove_capsule_ids
                )
            if remove_chunk:
                removed += 1
                source.seek(chunk.end)
                continue
            if chunk.type_code == b"IEND":
                for encoded_chunk in inserted:
                    destination.write(encoded_chunk)
            source.seek(chunk.start)
            _copy_exact(source, destination, chunk.end - chunk.start)
    return removed


def strip_twisted_mirror_chunks(
    host_path: str | os.PathLike[str],
    output_path: str | os.PathLike[str],
    *,
    capsule_ids: set[str] | None = None,
) -> int:
    return write_png_with_chunks(
        host_path,
        output_path,
        (),
        replace_existing=capsule_ids is None,
        remove_capsule_ids=capsule_ids,
    )


def sha256_file(path: str | os.PathLike[str]) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        while block := stream.read(_COPY_BLOCK):
            digest.update(block)
    return digest.hexdigest()
