from __future__ import annotations

import os
import struct
import tempfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .capsule import decode_itxt, encode_itxt
from .constants import DATA_KEYWORD, MANIFEST_KEYWORD, LAYOUT_KEYWORD, LAYOUT_OWNER, PNG_SIGNATURE, PRIVATE_CHUNK_TYPE
from .errors import InvalidPngError, TwistedMirrorError
from .models import ChunkInfo
from .png_chunks import (
    is_twisted_mirror_chunk,
    make_chunk,
    read_chunk_data,
    scan_png,
    text_chunk_keyword,
    twisted_mirror_chunk_id,
)

_TEXT_TYPES = {b"tEXt", b"zTXt", b"iTXt"}
_MAX_TEXT_EDIT_BYTES = 4 * 1024 * 1024
_COPY_BLOCK = 1024 * 1024


@dataclass
class StagedChunk:
    type_code: bytes
    source: ChunkInfo | None = None
    replacement_data: bytes | None = None

    @property
    def length(self) -> int:
        if self.replacement_data is not None:
            return len(self.replacement_data)
        return self.source.length if self.source is not None else 0

    @property
    def changed(self) -> bool:
        return self.source is None or self.replacement_data is not None


def _valid_type(type_code: bytes) -> bool:
    return len(type_code) == 4 and all(
        65 <= value <= 90 or 97 <= value <= 122 for value in type_code
    )


def _is_critical(type_code: bytes) -> bool:
    return bool(type_code) and 65 <= type_code[0] <= 90


def _bounded_zlib(data: bytes, maximum: int) -> bytes:
    decoder = zlib.decompressobj()
    output = decoder.decompress(data, maximum + 1)
    if len(output) > maximum or decoder.unconsumed_tail:
        raise TwistedMirrorError("Text metadata exceeds the 4 MiB editor limit.")
    output += decoder.flush(maximum + 1 - len(output))
    if len(output) > maximum or not decoder.eof or decoder.unused_data:
        raise TwistedMirrorError("Malformed or oversized compressed text metadata.")
    return output


def _validate_keyword(keyword: str) -> bytes:
    try:
        encoded = keyword.encode("latin-1")
    except UnicodeEncodeError as exc:
        raise TwistedMirrorError("PNG text keywords must use Latin-1 characters.") from exc
    if not 1 <= len(encoded) <= 79 or b"\x00" in encoded:
        raise TwistedMirrorError("A PNG text keyword must contain 1–79 non-null bytes.")
    if keyword in {MANIFEST_KEYWORD, DATA_KEYWORD, LAYOUT_KEYWORD}:
        raise TwistedMirrorError("Twisted Mirror keywords are reserved for capsule data.")
    return encoded


def _text_data(type_code: bytes, keyword: str, text: str) -> bytes:
    key = _validate_keyword(keyword)
    if type_code == b"tEXt":
        try:
            return key + b"\x00" + text.encode("latin-1")
        except UnicodeEncodeError as exc:
            raise TwistedMirrorError("tEXt values must use Latin-1; choose iTXt for Unicode.") from exc
    if type_code == b"zTXt":
        try:
            value = text.encode("latin-1")
        except UnicodeEncodeError as exc:
            raise TwistedMirrorError("zTXt values must use Latin-1; choose iTXt for Unicode.") from exc
        return key + b"\x00\x00" + zlib.compress(value, 6)
    if type_code == b"iTXt":
        encoded = encode_itxt(keyword, text, compressed=True)
        return encoded[8:-4]
    raise TwistedMirrorError("Choose tEXt, zTXt, or iTXt for a text entry.")


def _decode_text(type_code: bytes, data: bytes) -> tuple[str, str]:
    separator = data.find(b"\x00")
    if separator < 1 or separator > 79:
        raise TwistedMirrorError("Malformed PNG text keyword.")
    keyword = data[:separator].decode("latin-1")
    if type_code == b"tEXt":
        return keyword, data[separator + 1 :].decode("latin-1")
    if type_code == b"zTXt":
        if separator + 2 > len(data) or data[separator + 1] != 0:
            raise TwistedMirrorError("Unsupported zTXt compression method.")
        value = _bounded_zlib(data[separator + 2 :], _MAX_TEXT_EDIT_BYTES)
        return keyword, value.decode("latin-1")
    if type_code == b"iTXt":
        key, text, _ = decode_itxt(data, max_text_bytes=_MAX_TEXT_EDIT_BYTES)
        return key, text
    raise TwistedMirrorError("The selected chunk is not PNG text metadata.")


class MetadataDocument:
    """Staged, CRC-safe PNG chunk editor that never decodes image pixels."""

    def __init__(self, source_path: str | os.PathLike[str]):
        self.source_path = Path(source_path).resolve()
        self.info = scan_png(self.source_path)
        self.chunks = [StagedChunk(item.type_code, item) for item in self.info.chunks]
        self.dirty = False

    def _entry(self, index: int) -> StagedChunk:
        if not 0 <= index < len(self.chunks):
            raise TwistedMirrorError("Select a valid PNG chunk first.")
        return self.chunks[index]

    def _data(self, entry: StagedChunk, *, maximum: int | None = None) -> bytes:
        if entry.replacement_data is not None:
            data = entry.replacement_data
            if maximum is not None and len(data) > maximum:
                raise TwistedMirrorError("The selected chunk is too large to open in the editor.")
            return data
        if entry.source is None:
            return b""
        return read_chunk_data(self.source_path, entry.source, max_bytes=maximum)

    def _protected(self, entry: StagedChunk) -> bool:
        if _is_critical(entry.type_code):
            return True
        if entry.type_code == PRIVATE_CHUNK_TYPE:
            return True
        if entry.source is not None and is_twisted_mirror_chunk(self.source_path, entry.source):
            return True
        if entry.type_code == b"iTXt":
            try:
                keyword, _ = _decode_text(entry.type_code, self._data(entry, maximum=_MAX_TEXT_EDIT_BYTES + 1024))
                return keyword in {MANIFEST_KEYWORD, DATA_KEYWORD, LAYOUT_KEYWORD}
            except TwistedMirrorError:
                return False
        return False

    def rows(self) -> list[dict[str, Any]]:
        return [self.row(index) for index in range(len(self.chunks))]

    def row(self, index: int) -> dict[str, Any]:
        entry = self._entry(index)
        keyword = ""
        summary = ""
        if entry.type_code in _TEXT_TYPES:
            try:
                if entry.source is not None and entry.replacement_data is None:
                    keyword = text_chunk_keyword(self.source_path, entry.source) or ""
                else:
                    keyword, _ = _decode_text(entry.type_code, self._data(entry, maximum=_MAX_TEXT_EDIT_BYTES + 1024))
                summary = keyword
            except (InvalidPngError, TwistedMirrorError):
                summary = "Malformed text"
        elif entry.type_code == b"IDAT":
            summary = "Image data"
        elif entry.type_code == b"IHDR":
            summary = f"{self.info.width} × {self.info.height}"
        elif entry.type_code == b"IEND":
            summary = "PNG terminator"
        elif entry.type_code == PRIVATE_CHUNK_TYPE:
            summary = "Twisted Mirror payload"
        protected = self._protected(entry)
        capsule_id = (
            twisted_mirror_chunk_id(self.source_path, entry.source)
            if entry.source is not None
            else None
        )
        return {
            "index": index,
            "type": entry.type_code.decode("ascii", errors="replace"),
            "length": entry.length,
            "crc": "recalculate" if entry.changed else ("valid" if entry.source and entry.source.crc_valid else "invalid"),
            "keyword": keyword,
            "summary": summary,
            "critical": _is_critical(entry.type_code),
            "protected": protected,
            "editable": not protected,
            "changed": entry.changed,
            "capsuleId": "" if capsule_id == LAYOUT_OWNER else capsule_id or "",
        }

    def text_value(self, index: int) -> dict[str, str]:
        entry = self._entry(index)
        if entry.type_code not in _TEXT_TYPES:
            raise TwistedMirrorError("The selected chunk is not text metadata.")
        keyword, text = _decode_text(
            entry.type_code,
            self._data(entry, maximum=_MAX_TEXT_EDIT_BYTES + 1024),
        )
        return {
            "type": entry.type_code.decode("ascii"),
            "keyword": keyword,
            "text": text,
        }

    def raw_hex(self, index: int) -> str:
        entry = self._entry(index)
        data = self._data(entry, maximum=_MAX_TEXT_EDIT_BYTES)
        return data.hex(" ")

    def add_text(self, type_name: str, keyword: str, text: str) -> None:
        type_code = type_name.encode("ascii", errors="strict")
        data = _text_data(type_code, keyword, text)
        position = next(
            (index for index, item in enumerate(self.chunks) if item.type_code == b"IEND"),
            len(self.chunks),
        )
        self.chunks.insert(position, StagedChunk(type_code, replacement_data=data))
        self.dirty = True

    def edit_text(self, index: int, keyword: str, text: str) -> None:
        entry = self._entry(index)
        if self._protected(entry):
            raise TwistedMirrorError("Critical and Twisted Mirror chunks are read-only here.")
        if entry.type_code not in _TEXT_TYPES:
            raise TwistedMirrorError("The selected chunk is not text metadata.")
        entry.replacement_data = _text_data(entry.type_code, keyword, text)
        self.dirty = True

    def edit_raw(self, index: int, hexadecimal: str) -> None:
        entry = self._entry(index)
        if self._protected(entry):
            raise TwistedMirrorError("Critical and Twisted Mirror chunks are read-only here.")
        try:
            data = bytes.fromhex(hexadecimal)
        except ValueError as exc:
            raise TwistedMirrorError("Raw chunk data must contain hexadecimal bytes.") from exc
        if len(data) > _MAX_TEXT_EDIT_BYTES:
            raise TwistedMirrorError("Raw editor entries are limited to 4 MiB.")
        if entry.type_code in _TEXT_TYPES:
            keyword, _ = _decode_text(entry.type_code, data)
            _validate_keyword(keyword)
        entry.replacement_data = data
        self.dirty = True

    def delete(self, index: int) -> None:
        entry = self._entry(index)
        if self._protected(entry):
            raise TwistedMirrorError("Critical and Twisted Mirror chunks cannot be deleted here.")
        del self.chunks[index]
        self.dirty = True

    def move(self, index: int, delta: int) -> int:
        entry = self._entry(index)
        destination = index + (-1 if delta < 0 else 1)
        if not 0 <= destination < len(self.chunks):
            return index
        neighbor = self.chunks[destination]
        if self._protected(entry) or _is_critical(neighbor.type_code):
            raise TwistedMirrorError("Ancillary chunks cannot be moved across critical PNG chunks.")
        self.chunks[index], self.chunks[destination] = (
            self.chunks[destination],
            self.chunks[index],
        )
        self.dirty = True
        return destination

    def export_chunk(self, index: int, output_path: str | os.PathLike[str]) -> Path:
        entry = self._entry(index)
        output = Path(output_path).resolve()
        data = self._data(entry)
        output.write_bytes(make_chunk(entry.type_code, data))
        return output

    def import_chunk(self, chunk_path: str | os.PathLike[str]) -> None:
        value = Path(chunk_path).read_bytes()
        if len(value) < 12:
            raise TwistedMirrorError("A PNG chunk file must contain length, type, data, and CRC.")
        length, type_code = struct.unpack(">I4s", value[:8])
        if len(value) != length + 12:
            raise TwistedMirrorError("Imported PNG chunk length is inconsistent.")
        if not _valid_type(type_code) or not 65 <= type_code[2] <= 90:
            raise TwistedMirrorError("Imported chunk has an invalid PNG type code.")
        if _is_critical(type_code) or type_code == PRIVATE_CHUNK_TYPE:
            raise TwistedMirrorError("Only ordinary ancillary chunks may be imported.")
        data = value[8:-4]
        stored_crc = struct.unpack(">I", value[-4:])[0]
        calculated_crc = zlib.crc32(data, zlib.crc32(type_code)) & 0xFFFFFFFF
        if stored_crc != calculated_crc:
            raise TwistedMirrorError("Imported chunk CRC is invalid.")
        if type_code in _TEXT_TYPES:
            keyword, _ = _decode_text(type_code, data)
            _validate_keyword(keyword)
        position = next(
            (index for index, item in enumerate(self.chunks) if item.type_code == b"IEND"),
            len(self.chunks),
        )
        self.chunks.insert(position, StagedChunk(type_code, replacement_data=data))
        self.dirty = True

    @staticmethod
    def _copy_exact(source: Any, destination: Any, length: int) -> None:
        remaining = length
        while remaining:
            block = source.read(min(_COPY_BLOCK, remaining))
            if not block:
                raise TwistedMirrorError("The source PNG changed while saving metadata.")
            destination.write(block)
            remaining -= len(block)

    def save(self, output_path: str | os.PathLike[str], *, overwrite: bool = False) -> Path:
        output = Path(output_path).resolve()
        if output == self.source_path:
            overwrite = True
        if output.exists() and not overwrite:
            raise TwistedMirrorError(f"Output already exists: {output}")
        if not output.parent.exists():
            raise TwistedMirrorError(f"Output directory does not exist: {output.parent}")
        descriptor, temp_name = tempfile.mkstemp(
            prefix=f".{output.name}.", suffix=".tmp", dir=output.parent
        )
        os.close(descriptor)
        temporary = Path(temp_name)
        try:
            with self.source_path.open("rb") as source, temporary.open("wb") as destination:
                destination.write(PNG_SIGNATURE)
                for entry in self.chunks:
                    if entry.source is not None and entry.replacement_data is None:
                        source.seek(entry.source.start)
                        self._copy_exact(source, destination, entry.source.end - entry.source.start)
                    else:
                        destination.write(make_chunk(entry.type_code, entry.replacement_data or b""))
                destination.flush()
                os.fsync(destination.fileno())
            scan_png(temporary)
            os.replace(temporary, output)
            return output
        finally:
            temporary.unlink(missing_ok=True)
