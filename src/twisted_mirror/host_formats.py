"""Bounded container adapters. Media streams are copied, not re-encoded."""

from __future__ import annotations

import hashlib
import os
import re
import struct
import tempfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Iterable

from .constants import PNG_SIGNATURE
from .errors import IntegrityError, TwistedMirrorError
from .models import ChunkInfo
from .png_chunks import read_chunk_data, scan_png, twisted_mirror_chunk_id

BLOCK = 1024 * 1024
MAX_RECORD = 2 * BLOCK + 4096
MAX_RECORDS = 100_000
WRAPPER = b"TwistedMirror\x00\x01"
WEBP_TAG = b"TWMc"
WEBP_CREATED = b"TWMh"
JPEG_TAG = 0xEB
GIF_ID = b"TWMIRROR001"
FLAC_ID = b"TwMr"
MP4_UUID = bytes.fromhex("92415ddda92d49ad9bf9905b893b1623")
PDF_TAG = "TwistedMirror-capsule-"
PDF_LIMIT = 48 * BLOCK
PDF_HOST_LIMIT = 160 * BLOCK
PDF_FOOTER = re.compile(
    rb"\n%TWM16 (\d{1,12}) ([a-f0-9]{64}) ([a-f0-9]{64})(\nstartxref\n\d{1,12}\n%%EOF\n)\Z"
)
HOST_SUFFIXES = {
    "png": {".png", ".apng"},
    "webp": {".webp"},
    "jpeg": {".jpg", ".jpeg"},
    "gif": {".gif"},
    "flac": {".flac"},
    "mp4": {".mp4", ".m4v"},
    "mkv": {".mkv"},
    "pdf": {".pdf"},
}
HOST_NAMES = {
    "png": "PNG/APNG",
    "webp": "WebP",
    "jpeg": "JPEG",
    "gif": "GIF",
    "flac": "FLAC",
    "mp4": "MP4",
    "mkv": "Matroska/MKV",
    "pdf": "PDF",
}
NATIVE_LIMITS = {"jpeg": 24 * BLOCK, "gif": 128 * BLOCK, "pdf": PDF_LIMIT}
PNG_RECORDS = {b"iTXt", b"tmDc"}


@dataclass(frozen=True)
class NativeRecord:
    type: bytes
    start: int
    end: int
    data: int
    stop: int
    tm: ChunkInfo | None = None
    inline: bytes | None = None


@dataclass(frozen=True)
class HostInfo:
    path: Path
    size: int
    format: str
    records: tuple[NativeRecord, ...]
    chunks: tuple[ChunkInfo, ...]
    width: int = 0
    height: int = 0
    animated: bool = False
    bit_depth: int = 0
    color_type: int = 0
    read_only_reason: str = ""
    pdf_base: int = 0
    pdf_base_hash: str = ""
    # Matroska internal layout slots: immutable writable-range geometry, active
    # slot ordinal/generation, verified raw snapshot, and layout-only error.
    mkv_layout_slots: tuple[tuple[int, int], ...] = ()
    mkv_layout_active: int = -1
    mkv_layout_generation: int = 0
    mkv_layout_raw: bytes | None = None
    mkv_layout_error: str = ""

    @property
    def label(self) -> str:
        return HOST_NAMES[self.format]


def _fail(detail: str) -> IntegrityError:
    return IntegrityError(detail)


def exact(stream: BinaryIO, size: int) -> bytes:
    data = stream.read(size)
    if len(data) != size:
        raise _fail("Unexpected end of host container.")
    return data


def read_at(stream: BinaryIO, start: int, count: int) -> bytes:
    stream.seek(start)
    return exact(stream, count)


def copy_range(source: BinaryIO, dest: BinaryIO, start: int, end: int) -> None:
    source.seek(start)
    while start < end:
        data = exact(source, min(BLOCK, end - start))
        dest.write(data)
        start += len(data)


def digest_prefix(path: Path, count: int, suffix: bytes = b"") -> str:
    value = hashlib.sha256()
    with path.open("rb") as source:
        while count:
            data = exact(source, min(BLOCK, count))
            count -= len(data)
            value.update(data)
    value.update(suffix)
    return value.hexdigest()


def host_format(path: Path) -> str:
    with path.open("rb") as source:
        head = source.read(1024)
    if head.startswith(PNG_SIGNATURE):
        return "png"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "webp"
    if head.startswith(b"\xff\xd8"):
        return "jpeg"
    if head.startswith((b"GIF89a", b"GIF87a")):
        return "gif"
    if head.startswith(b"fLaC"):
        return "flac"
    if head.startswith(bytes.fromhex("1a45dfa3")):
        return "mkv"
    if head.startswith(b"%PDF-"):
        return "pdf"
    if head[4:8] == b"ftyp":
        return "mp4"
    raise _fail(
        "Unsupported host. Choose PNG/APNG, WebP, JPEG, GIF, native FLAC, MP4, MKV, or PDF."
    )


def host_suffix(path: Path) -> str:
    kind = host_format(path)
    suffix = path.suffix.lower()
    if suffix in HOST_SUFFIXES[kind]:
        return suffix
    return {"png": ".png", "jpeg": ".jpg"}.get(kind, "." + kind)


def _slice_spans(spans: tuple[tuple[int, int], ...], start: int, size: int):
    for offset, length in spans:
        if start >= length:
            start -= length
            continue
        take = min(length - start, size)
        if take:
            yield offset + start, take
        size -= take
        if not size:
            break
        start = 0


def _logical(
    stream: BinaryIO,
    index: int,
    rec: NativeRecord,
    spans: tuple[tuple[int, int], ...] = (),
) -> ChunkInfo:
    length = (
        len(rec.inline)
        if rec.inline is not None
        else (sum(size for _, size in spans) if spans else rec.stop - rec.data)
    )
    if not len(WRAPPER) + 12 <= length <= MAX_RECORD + len(WRAPPER) + 12:
        raise _fail("Twisted Mirror host record exceeds its size bounds.")
    raw = (
        rec.inline
        if rec.inline is not None
        else (
            b"".join(read_at(stream, offset, size) for offset, size in spans)
            if spans
            else read_at(stream, rec.data, length)
        )
    )
    if not raw.startswith(WRAPPER):
        raise _fail("Twisted Mirror host record has an unknown wrapper version.")
    offset = len(WRAPPER)
    count, kind = struct.unpack_from(">I4s", raw, offset)
    if kind not in PNG_RECORDS or count != length - offset - 12:
        raise _fail("Invalid Twisted Mirror logical record header.")
    stored = struct.unpack_from(">I", raw, length - 4)[0]
    actual = zlib.crc32(memoryview(raw)[offset + 4 : -4]) & 0xFFFFFFFF
    if stored != actual:
        raise _fail("Twisted Mirror logical record checksum does not match.")
    return ChunkInfo(
        index,
        rec.start,
        count,
        kind,
        rec.data + offset + 8,
        0,
        rec.end,
        stored,
        actual,
        tuple(_slice_spans(spans, offset + 8, count)) if spans else (),
        raw[offset + 8 : -4] if rec.inline is not None else None,
    )


def riff_chunk(kind: bytes, data: bytes) -> bytes:
    return (
        struct.pack("<4sI", kind, len(data)) + data + (b"\0" if len(data) & 1 else b"")
    )


def _riff(stream: BinaryIO, size: int):
    if (
        size < 20
        or size > 0xFFFFFFFE
        or struct.unpack("<I", read_at(stream, 4, 4))[0] != size - 8
    ):
        raise _fail("WebP RIFF length does not match the file.")
    ptr = 12
    while ptr < size:
        kind, length = struct.unpack("<4sI", read_at(stream, ptr, 8))
        end = ptr + 8 + length + (length & 1)
        if end > size or (length & 1 and read_at(stream, end - 1, 1) != b"\0"):
            raise _fail("Invalid WebP chunk size or padding.")
        yield NativeRecord(kind, ptr, end, ptr + 8, ptr + 8 + length)
        ptr = end


def _webp_dimensions(
    stream: BinaryIO, records: list[NativeRecord]
) -> tuple[int, int, bool, bool]:
    if not records:
        raise _fail("WebP has no image chunks.")
    first = records[0]
    if first.type == b"VP8X":
        if (
            first.stop - first.data != 10
            or sum(r.type == b"VP8X" for r in records) != 1
        ):
            raise _fail("Invalid WebP extended header.")
        flags = read_at(stream, first.data, 10)
        anim = bool(flags[0] & 2)
        required = {b"ANIM", b"ANMF"} if anim else {b"VP8 ", b"VP8L"}
        present = {r.type for r in records}
        if (anim and not required <= present) or (not anim and not required & present):
            raise _fail("WebP is missing its encoded image or animation frames.")
        return (
            int.from_bytes(flags[4:7], "little") + 1,
            int.from_bytes(flags[7:], "little") + 1,
            anim,
            bool(flags[0] & 16),
        )
    if len(records) != 1 or first.type not in {b"VP8 ", b"VP8L"}:
        raise _fail("Unsupported simple WebP layout (expected one image chunk).")
    if first.type == b"VP8L" and first.stop - first.data >= 5:
        data = read_at(stream, first.data, 5)
        if data[0] != 0x2F:
            raise _fail("Invalid VP8L picture header.")
        bits = int.from_bytes(data[1:], "little")
        return (
            (bits & 0x3FFF) + 1,
            ((bits >> 14) & 0x3FFF) + 1,
            False,
            bool(bits & (1 << 28)),
        )
    data = read_at(stream, first.data, min(10, first.stop - first.data))
    if len(data) != 10 or data[3:6] != b"\x9d\x01\x2a":
        raise _fail("Invalid VP8 picture header.")
    width, height = struct.unpack_from("<HH", data, 6)
    if not (width & 0x3FFF and height & 0x3FFF):
        raise _fail("WebP has invalid dimensions.")
    return width & 0x3FFF, height & 0x3FFF, False, False


def jpeg_segment(marker: int, data: bytes) -> bytes:
    if len(data) > 65533:
        raise _fail("JPEG data exceeds one marker segment.")
    return b"\xff" + bytes([marker]) + struct.pack(">H", len(data) + 2) + data


def _jpeg(stream: BinaryIO, size: int):
    ptr = 2
    while ptr < size - 2:
        start = ptr
        if read_at(stream, ptr, 1) != b"\xff":
            raise _fail("Invalid JPEG marker before image scan.")
        stream.seek(ptr + 1)
        marker = exact(stream, 1)[0]
        while marker == 255:
            marker = exact(stream, 1)[0]
        ptr = stream.tell()
        if marker in {0, 0xD8, 0xD9, *range(0xD0, 0xD8)}:
            raise _fail("Unexpected JPEG marker before image scan.")
        if marker == 1:
            yield NativeRecord(b"TEM", start, ptr, ptr, ptr)
            continue
        length = struct.unpack(">H", exact(stream, 2))[0]
        if length < 2 or ptr + length > size:
            raise _fail("Invalid JPEG segment length.")
        if marker == 0xDA:
            if ptr + length >= size - 2 or read_at(stream, size - 2, 2) != b"\xff\xd9":
                raise _fail("JPEG scan is truncated or has unsupported trailing data.")
            yield NativeRecord(b"SOS", start, size, ptr + length, size - 2)
            return
        kind = (
            f"APP{marker - 0xE0}"
            if 0xE0 <= marker <= 0xEF
            else "COM"
            if marker == 0xFE
            else f"SOF{marker - 0xC0}"
            if marker
            in {
                0xC0,
                0xC1,
                0xC2,
                0xC3,
                0xC5,
                0xC6,
                0xC7,
                0xC9,
                0xCA,
                0xCB,
                0xCD,
                0xCE,
                0xCF,
            }
            else f"FF{marker:02X}"
        ).encode()
        yield NativeRecord(kind, start, ptr + length, ptr + 2, ptr + length)
        ptr += length
    raise _fail("JPEG has no start-of-scan marker.")


def gif_subblocks(data: bytes) -> bytes:
    return (
        b"".join(
            bytes([len(data[i : i + 255])]) + data[i : i + 255]
            for i in range(0, len(data), 255)
        )
        + b"\0"
    )


def _gif_subblocks(stream: BinaryIO, size: int, ptr: int, collect: bool):
    spans = []
    while ptr < size:
        length = read_at(stream, ptr, 1)[0]
        ptr += 1
        if length == 0:
            return ptr, tuple(spans)
        if ptr + length > size:
            break
        if collect:
            spans.append((ptr, length))
            if len(spans) > MAX_RECORD // 255 + 2048:
                raise _fail("GIF extension exceeds its supported size.")
        ptr += length
    raise _fail("Unterminated GIF sub-block sequence.")


def _gif(stream: BinaryIO, size: int):
    header = read_at(stream, 0, 13)
    ptr = 13 + (3 * (2 << (header[10] & 7)) if header[10] & 128 else 0)
    while ptr < size:
        block = read_at(stream, ptr, 1)[0]
        if block == 0x3B:
            if ptr + 1 != size:
                raise _fail("GIF contains unsupported bytes after its trailer.")
            yield NativeRecord(b"END", ptr, ptr + 1, ptr, ptr)
            return
        if block == 0x2C:
            packed = read_at(stream, ptr + 9, 1)[0]
            head = ptr + 10 + (3 * (2 << (packed & 7)) if packed & 128 else 0)
            end, _ = _gif_subblocks(stream, size, head + 1, False)
            yield NativeRecord(b"IMG", ptr, end, head, end)
        elif block == 0x21:
            label = read_at(stream, ptr + 1, 1)[0]
            data = ptr + 2
            ident = (
                read_at(stream, data + 1, 11)
                if label == 0xFF and read_at(stream, data, 1) == b"\x0b"
                else b""
            )
            tm = ident == GIF_ID
            end, spans = _gif_subblocks(stream, size, data + 12 if tm else data, tm)
            kind = (
                b"APP"
                if label == 0xFF
                else b"COM"
                if label == 0xFE
                else f"EXT{label:02X}".encode()
            )
            rec = NativeRecord(kind, ptr, end, data, end)
            yield rec, spans if tm else ()
        else:
            raise _fail("Unknown GIF block before the trailer.")
        ptr = end
    raise _fail("GIF trailer is missing.")


def _flac(stream: BinaryIO, size: int):
    ptr = 4
    while ptr < size:
        data = read_at(stream, ptr, 4)
        kind = data[0] & 127
        end = ptr + 4 + int.from_bytes(data[1:], "big")
        if end > size or kind == 127:
            raise _fail("Invalid native FLAC metadata block.")
        if ptr == 4 and (kind != 0 or end - ptr != 38):
            raise _fail("A FLAC stream must begin with a 34-byte STREAMINFO block.")
        yield NativeRecord(f"FLAC{kind}".encode(), ptr, end, ptr + 4, end)
        ptr = end
        if data[0] & 128:
            if ptr < size and (
                read_at(stream, ptr, 1) != b"\xff"
                or (read_at(stream, ptr + 1, 1)[0] & 0xFC) != 0xF8
            ):
                raise _fail("Native FLAC audio frames do not follow the metadata.")
            yield NativeRecord(b"FRAMES", ptr, size, ptr, size)
            return
    raise _fail("FLAC last metadata block is missing.")


def mp4_box(kind: bytes, data: bytes) -> bytes:
    size = len(data) + 8
    if size >= 2**32:
        return struct.pack(">I4sQ", 1, kind, size + 8) + data
    return struct.pack(">I4s", size, kind) + data


def mp4_boxes(stream: BinaryIO, start: int, stop: int):
    ptr = start
    while ptr < stop:
        if stop - ptr < 8:
            raise _fail("Incomplete MP4 box header.")
        size, kind = struct.unpack(">I4s", read_at(stream, ptr, 8))
        data = ptr + 8
        if size == 1:
            size = struct.unpack(">Q", read_at(stream, data, 8))[0]
            data += 8
        elif size == 0:
            size = stop - ptr
        if size < data - ptr or ptr + size > stop:
            raise _fail("MP4 box exceeds its parent bounds.")
        if kind == b"uuid" and size < data - ptr + 16:
            raise _fail("MP4 UUID box has no full user type.")
        yield NativeRecord(kind, ptr, ptr + size, data, ptr + size)
        ptr += size


def scan_host(path: Path, *, context=None) -> HostInfo:
    path = Path(path).resolve()
    kind = host_format(path)
    size = path.stat().st_size
    if kind == "png":
        png = scan_png(path, context=context)
        records = tuple(
            NativeRecord(c.type_code, c.start, c.end, c.data_offset, c.crc_offset)
            for c in png.chunks
        )
        return HostInfo(
            path,
            size,
            kind,
            records,
            png.chunks,
            png.width,
            png.height,
            png.animated,
            png.bit_depth,
            png.color_type,
        )
    if kind == "mkv":
        from .matroska import scan_matroska
        return scan_matroska(path, context)
    if kind == "pdf":
        return _scan_pdf(path, size, context)
    width = height = 0
    animated = False
    read_only = ""
    records = []
    chunks = []
    with path.open("rb") as stream:
        if kind == "webp":
            iterator = _riff(stream, size)
        elif kind == "jpeg":
            iterator = _jpeg(stream, size)
        elif kind == "gif":
            iterator = _gif(stream, size)
            width, height = struct.unpack("<HH", read_at(stream, 6, 4))
            if not width or not height:
                raise _fail("GIF canvas dimensions must be positive.")
            if read_at(stream, 0, 6) == b"GIF87a":
                read_only = (
                    "Only GIF89a hosts can be modified. Save a GIF89a copy first."
                )
        elif kind == "flac":
            iterator = _flac(stream, size)
        else:
            iterator = mp4_boxes(stream, 0, size)
        for item in iterator:
            if isinstance(item, tuple):
                rec, spans = item
            else:
                rec, spans = item, ()
            number = len(records)
            if number >= MAX_RECORDS:
                raise _fail("Host contains too many structural records.")
            if context is not None and number % 32 == 0:
                context.report(
                    "inspect",
                    rec.start,
                    size,
                    f"Inspecting {HOST_NAMES[kind]} structure",
                    "blue",
                )
            tm = False
            prefix = 0
            if kind == "webp":
                if rec.type in {WEBP_TAG, WEBP_CREATED} and rec.stop - rec.data >= len(
                    WRAPPER
                ):
                    tag_prefix = read_at(stream, rec.data, len(WRAPPER))
                    if tag_prefix.startswith(WRAPPER[:-1]) and tag_prefix != WRAPPER:
                        raise _fail("Unsupported Twisted Mirror WebP record version.")
                tm = (
                    rec.type == WEBP_TAG
                    and rec.stop - rec.data >= len(WRAPPER)
                    and read_at(stream, rec.data, len(WRAPPER)) == WRAPPER
                )
            elif kind == "jpeg":
                tm = (
                    rec.type == b"APP11"
                    and rec.stop - rec.data >= len(WRAPPER)
                    and read_at(stream, rec.data, len(WRAPPER)) == WRAPPER
                )
                if rec.type in {b"APP2", b"APP11"}:
                    marker = read_at(stream, rec.data, min(15, rec.stop - rec.data))
                    if marker.startswith((b"MPF\0", b"JP\x00\x00")):
                        read_only = "Multi-picture or application-offset JPEG layout is read-only."
                if rec.type.startswith(b"SOF") and rec.stop - rec.data >= 5:
                    height, width = struct.unpack(
                        ">HH", read_at(stream, rec.data + 1, 4)
                    )
            elif kind == "gif":
                tm = bool(spans)
                if (
                    rec.type == b"APP"
                    and read_at(stream, rec.data, min(12, rec.stop - rec.data))
                    == b"\x0b" + GIF_ID
                    and not tm
                ):
                    raise _fail("Empty Twisted Mirror GIF extension.")
            elif kind == "flac":
                tm = (
                    rec.type == b"FLAC2"
                    and rec.stop - rec.data >= 4 + len(WRAPPER)
                    and read_at(stream, rec.data, 4 + len(WRAPPER)) == FLAC_ID + WRAPPER
                )
                prefix = 4
            else:
                if rec.type == b"uuid":
                    tm = read_at(stream, rec.data, 16) == MP4_UUID
                prefix = 16
                if read_at(stream, rec.start, 4) == b"\0" * 4:
                    read_only = (
                        "MP4 uses an open-ended top-level box; writing is disabled."
                    )
            if tm:
                carrier = NativeRecord(
                    rec.type, rec.start, rec.end, rec.data + prefix, rec.stop
                )
                chunk = _logical(stream, number, carrier, spans)
                chunks.append(chunk)
                rec = NativeRecord(
                    rec.type, rec.start, rec.end, rec.data, rec.stop, chunk
                )
            records.append(rec)
        if kind == "webp":
            width, height, animated, _ = _webp_dimensions(stream, records)
        if kind == "jpeg" and (not width or not height):
            raise _fail("JPEG frame dimensions are missing or invalid.")
        if kind == "gif":
            images = sum(r.type == b"IMG" for r in records)
            if not images:
                raise _fail("GIF contains no image frames.")
            animated = images > 1
        if kind == "mp4":
            kinds = [r.type for r in records]
            if (
                kinds.count(b"ftyp") != 1
                or kinds.count(b"moov") != 1
                or b"mdat" not in kinds
            ):
                raise _fail(
                    "Unsupported MP4 layout; expected ftyp, one moov, and media data."
                )
            brands = read_at(
                stream, records[0].data, min(512, records[0].stop - records[0].data)
            )
            if brands[:4] in {
                b"avif",
                b"avis",
                b"heic",
                b"heix",
                b"mif1",
                b"msf1",
                b"qt  ",
            }:
                raise _fail("This ISO media file is not an MP4 host.")
            if any(r.tm is not None for r in records):
                first_tm = next(i for i, record in enumerate(records) if record.tm)
                if any(record.tm is None for record in records[first_tm:]):
                    read_only = "MP4 capsule boxes are no longer at the end; writing is disabled to preserve media offsets."
    return HostInfo(
        path,
        size,
        kind,
        tuple(records),
        tuple(chunks),
        width,
        height,
        animated,
        read_only_reason=read_only,
    )


def _pdf_reader(path):
    from pypdf import PdfReader

    return PdfReader(path, strict=True)


def _pdf_signed(reader) -> bool:
    root = reader.root_object
    if root.get("/Perms") or root.get("/DSS"):
        return True
    form = root.get("/AcroForm")
    if form is None:
        return False
    form = form.get_object()
    if form.get("/SigFlags", 0):
        return True
    stack = list(form.get("/Fields", []) or [])
    visited = set()
    while stack:
        ref = stack.pop()
        obj = ref.get_object()
        token = (getattr(ref, "idnum", None), id(obj))
        if token in visited:
            continue
        if len(visited) > MAX_RECORDS:
            return True
        visited.add(token)
        if obj.get("/FT") == "/Sig":
            return True
        stack.extend(obj.get("/Kids", []) or [])
    return False


def _scan_pdf(path: Path, size: int, context=None) -> HostInfo:
    if size > PDF_HOST_LIMIT:
        return HostInfo(
            path,
            size,
            "pdf",
            (),
            (),
            read_only_reason="PDF exceeds the 160 MiB safe parsing limit.",
        )
    if context is not None:
        context.check_cancelled()
    from pypdf.errors import PyPdfError

    records = []
    chunks = []
    reason = ""
    with path.open("rb") as stream:
        tail = read_at(stream, max(0, size - 256), min(size, 256))
        footer = PDF_FOOTER.search(tail)
        base = 0
        base_hash = ""
        if footer:
            candidate = int(footer[1])
            end = size - len(footer[0])
            if (
                0 < candidate < end
                and digest_prefix(path, end, footer[4]) == footer[3].decode()
                and digest_prefix(path, candidate) == footer[2].decode()
            ):
                base = candidate
                base_hash = footer[2].decode()
            else:
                reason = (
                    "The PDF was modified outside its tracked Twisted Mirror revision."
                )
        try:
            reader = _pdf_reader(stream)
            if reader.is_encrypted:
                reason = "Password-encrypted PDF hosts are read-only."
            else:
                if _pdf_signed(reader):
                    reason = "Signed PDF hosts or signature fields are read-only."
                records.append(NativeRecord(b"PDF", 0, size, 0, size))
                total = 0
                for position, attachment in enumerate(reader.attachment_list):
                    if position >= MAX_RECORDS:
                        raise _fail("PDF contains too many attachments.")
                    name = str(attachment.name)
                    if not name.startswith(PDF_TAG):
                        records.append(
                            NativeRecord(
                                b"FILE", 0, 0, 0, 0, inline=name.encode("utf-8")[:512]
                            )
                        )
                        continue
                    # TM emits plain embedded streams. Never inflate untrusted attachment streams.
                    embedded = attachment._embedded_file
                    if embedded is None or embedded.get("/Filter"):
                        raise _fail(
                            "Unsupported encoding on a Twisted Mirror PDF record."
                        )
                    raw = attachment.content
                    total += len(raw)
                    if total > PDF_LIMIT:
                        raise _fail(
                            "PDF capsule records exceed the 48 MiB safety limit."
                        )
                    rec = NativeRecord(b"TMFILE", 0, 0, 0, len(raw), inline=raw)
                    logical = _logical(stream, len(records), rec)
                    chunks.append(logical)
                    records.append(NativeRecord(b"TMFILE", 0, 0, 0, len(raw), logical))
                if chunks and not base:
                    reason = (
                        reason
                        or "The PDF capsule revision cannot be traced; extraction is available but rewrites are disabled."
                    )
                if base and not chunks:
                    reason = (
                        reason
                        or "Tracked PDF capsule revision has no readable capsules."
                    )
        except (PyPdfError, TypeError, KeyError, ValueError, RecursionError) as exc:
            raise _fail(f"Cannot safely parse this PDF: {exc}") from exc
    return HostInfo(
        path,
        size,
        "pdf",
        tuple(records),
        tuple(chunks),
        read_only_reason=reason,
        pdf_base=base,
        pdf_base_hash=base_hash,
    )


def check_writable(info: HostInfo) -> None:
    if info.read_only_reason:
        raise TwistedMirrorError(info.read_only_reason)


def _removed_record_ids(info, remove):
    skip = set()
    from .constants import LAYOUT_OWNER
    for rec in info.records:
        if rec.type == b"TMLayout":
            if remove is None or LAYOUT_OWNER in remove:
                skip.add(rec.start)
            continue
        if rec.tm is None:
            continue
        owner = twisted_mirror_chunk_id(info.path, rec.tm)
        if remove is None or owner in remove:
            skip.add(rec.start if info.format != "pdf" else rec.tm.index)
    return skip


def write_native(
    info: HostInfo,
    output: Path,
    additions: Iterable[bytes] = (),
    *,
    remove: set[str] | None = frozenset(),
) -> int:
    """Write supported host and optionally remove selected TM records; None removes all."""
    check_writable(info)
    skip = _removed_record_ids(info, remove)
    if info.format == "mkv":
        from .matroska import write_matroska
        from .constants import LAYOUT_OWNER
        write_matroska(info, output, additions, skip,
                       preserve_layout=remove is not None and LAYOUT_OWNER not in remove)
        return len(skip)
    if info.format == "pdf":
        _write_pdf(info, output, additions, skip)
        return len(skip)
    with tempfile.TemporaryFile() as staging, info.path.open("rb") as source:
        count = total = 0
        for raw in additions:
            count += 1
            total += len(raw) + len(WRAPPER)
            if count + len(info.records) > MAX_RECORDS:
                raise _fail("Too many native carrier records.")
            data = WRAPPER + raw
            if info.format == "webp":
                block = riff_chunk(WEBP_TAG, data)
            elif info.format == "jpeg":
                block = jpeg_segment(JPEG_TAG, data)
            elif info.format == "gif":
                block = b"\x21\xff\x0b" + GIF_ID + gif_subblocks(data)
            elif info.format == "flac":
                data = FLAC_ID + data
                block = b"\x02" + len(data).to_bytes(3, "big") + data
            else:
                block = mp4_box(b"uuid", MP4_UUID + data)
            staging.write(block)
        limit = NATIVE_LIMITS.get(info.format)
        retained = sum(
            (r.end - r.start) for r in info.records if r.tm and r.start not in skip
        )
        if limit is not None and retained + staging.tell() > limit:
            raise _fail(
                f"{info.label} uses a {limit // BLOCK} MiB encoded-capsule limit."
            )
        if info.format == "mp4" and skip:
            _validate_mp4_removal_layout(info)
        staging.seek(0)
        with output.open("wb") as dest:

            def insert():
                while data := staging.read(BLOCK):
                    dest.write(data)

            if info.format == "webp":
                _write_webp(info, source, dest, skip, insert, bool(count))
            elif info.format == "jpeg":
                dest.write(b"\xff\xd8")
                for rec in info.records:
                    if rec.type == b"SOS":
                        insert()
                    if rec.start not in skip:
                        copy_range(source, dest, rec.start, rec.end)
            elif info.format == "gif":
                copy_range(source, dest, 0, info.records[0].start)
                for rec in info.records:
                    if rec.type == b"END":
                        insert()
                    if rec.start not in skip:
                        copy_range(source, dest, rec.start, rec.end)
            elif info.format == "flac":
                dest.write(b"fLaC")
                selected = [
                    r
                    for r in info.records
                    if r.type != b"FRAMES" and r.start not in skip
                ]
                for index, rec in enumerate(selected):
                    last = index == len(selected) - 1 and not count
                    dest.write(
                        bytes(
                            [
                                (read_at(source, rec.start, 1)[0] & 127)
                                | (128 if last else 0)
                            ]
                        )
                    )
                    copy_range(source, dest, rec.start + 1, rec.end)
                if count:
                    while head := staging.read(4):
                        length = int.from_bytes(head[1:], "big")
                        start = staging.tell()
                        last = start + length == os.fstat(staging.fileno()).st_size
                        dest.write(bytes([head[0] | (128 if last else 0)]) + head[1:])
                        copy_range(staging, dest, start, start + length)
                frames = info.records[-1]
                copy_range(source, dest, frames.start, frames.end)
            else:
                for rec in info.records:
                    if rec.start not in skip:
                        copy_range(source, dest, rec.start, rec.end)
                insert()
    return len(skip)


def _validate_mp4_removal_layout(info):
    saw_tm = False
    for rec in info.records:
        if rec.tm:
            saw_tm = True
        elif saw_tm:
            raise _fail(
                "MP4 capsule boxes are no longer at the end; write refused to preserve offsets."
            )


def free_box_header(source, record):
    head = read_at(source, record.start, 8)
    return (
        head[:4]
        + b"free"
        + (read_at(source, record.start + 8, 8) if head[:4] == b"\0\0\0\1" else b"")
    )


def _write_webp(info, source, dest, skip, insert, has_additions):
    original = list(info.records)
    generated = [
        r
        for r in original
        if r.type == WEBP_CREATED
        and r.stop - r.data == len(WRAPPER)
        and read_at(source, r.data, len(WRAPPER)) == WRAPPER
    ]
    if len(generated) > 1 or (generated and original[0].type != b"VP8X"):
        raise _fail("Invalid WebP reversible-header marker.")
    has_tm = has_additions or any(
        r.tm is not None and r.start not in skip for r in original
    )
    dest.write(b"RIFF\0\0\0\0WEBP")
    width, height, _, alpha = _webp_dimensions(source, original)
    final_ordinary = [
        r for r in original if r.type != b"VP8X" and r not in generated and not r.tm
    ]
    if generated and not has_tm:
        if len(final_ordinary) == 1 and final_ordinary[0].type in {b"VP8 ", b"VP8L"}:
            skip.update({original[0].start, generated[0].start})
        else:
            skip.add(generated[0].start)  # Ordinary metadata now needs VP8X.
    elif original[0].type != b"VP8X" and has_tm:
        flags = 16 if alpha else 0
        dest.write(
            riff_chunk(
                b"VP8X",
                bytes([flags, 0, 0, 0])
                + (width - 1).to_bytes(3, "little")
                + (height - 1).to_bytes(3, "little"),
            )
        )
        dest.write(riff_chunk(WEBP_CREATED, WRAPPER))
    for rec in original:
        if rec.start not in skip:
            copy_range(source, dest, rec.start, rec.end)
    insert()
    size = dest.tell()
    if size > 0xFFFFFFFE:
        raise _fail("WebP output exceeds the RIFF size limit.")
    dest.seek(4)
    dest.write(struct.pack("<I", size - 8))


def pdf_increment(base: Path, output: Path, data: list[bytes], fields=None):
    from pypdf import PdfWriter
    from pypdf.errors import PyPdfError

    try:
        with base.open("rb") as source, output.open("wb") as dest:
            reader = _pdf_reader(source)
            writer = PdfWriter(reader, incremental=True, strict=True)
            # Incremental PDF output uses an xref stream, introduced in PDF 1.5.
            # Advertise 1.5 through the catalog when the original header is
            # older; leave the original header bytes and higher versions intact.
            from pypdf.generic import NameObject

            old_versions = (
                str(reader.pdf_header).removeprefix("%PDF-"),
                str(reader.root_object.get("/Version", "")).lstrip("/"),
            )
            versions = [
                tuple(map(int, item.split(".")))
                for item in old_versions
                if re.fullmatch(r"\d{1,2}\.\d{1,2}", item)
            ]
            if max(versions, default=(0, 0)) < (1, 5):
                writer.root_object[NameObject("/Version")] = NameObject("/1.5")
            # pypdf may omit the prior revision's xref stream from its clone.
            # Reserve object numbers up to the trailer size before adding new
            # streams, so those IDs cannot alias objects from an older revision.
            minimum = int(reader.trailer.get("/Size", len(writer._objects) + 1)) - 1
            if not 0 <= minimum <= 500_000:
                raise _fail("PDF object table is outside the safe write limit.")
            if len(writer._objects) < minimum:
                writer._objects.extend([None] * (minimum - len(writer._objects)))
            if fields is not None:
                writer.add_metadata(fields)
                from pypdf.xmp import XmpInformation

                xmp = writer.xmp_metadata or XmpInformation.create()
                if "/Title" in fields:
                    xmp.dc_title = {
                        **(xmp.dc_title or {}),
                        "x-default": fields["/Title"],
                    }
                if "/Author" in fields:
                    xmp.dc_creator = [fields["/Author"]] if fields["/Author"] else []
                if "/Subject" in fields:
                    xmp.dc_description = {
                        **(xmp.dc_description or {}),
                        "x-default": fields["/Subject"],
                    }
                if "/Keywords" in fields:
                    xmp.pdf_keywords = fields["/Keywords"]
                # Install a real, typed metadata stream rather than a bare stream.
                # Preserve prior packets/history through the incremental base.
                from pypdf.generic import DecodedStreamObject

                stream = DecodedStreamObject()
                stream.set_data(xmp.stream.get_data())
                stream.update(
                    {
                        NameObject("/Type"): NameObject("/Metadata"),
                        NameObject("/Subtype"): NameObject("/XML"),
                    }
                )
                writer.root_object[NameObject("/Metadata")] = writer._add_object(stream)
            for number, record in enumerate(data):
                writer.add_attachment(f"{PDF_TAG}{number:06d}.bin", record)
            writer.write(dest)
    except (PyPdfError, ValueError, TypeError, KeyError, RecursionError) as exc:
        raise _fail(f"PDF cannot be safely written: {exc}") from exc


def _write_pdf(info, output, additions, skip):
    with tempfile.TemporaryDirectory(prefix="tm-pdf-", dir=output.parent) as temp:
        base = Path(temp) / "base.pdf"
        count = info.pdf_base or info.size
        with info.path.open("rb") as source, base.open("wb") as dest:
            copy_range(source, dest, 0, count)
        records = []
        total = 0
        for rec in info.records:
            if rec.tm is None or rec.tm.index in skip:
                continue
            tm = rec.tm
            data = read_chunk_data(info.path, tm, max_bytes=MAX_RECORD)
            original = (
                struct.pack(">I4s", len(data), tm.type_code)
                + data
                + struct.pack(">I", tm.stored_crc)
            )
            records.append(WRAPPER + original)
            total += len(records[-1])
        for raw in additions:
            total += len(raw) + len(WRAPPER)
            if total > PDF_LIMIT:
                raise _fail("PDF encoded-capsule data exceeds 48 MiB.")
            records.append(WRAPPER + raw)
        if total > PDF_LIMIT:
            raise _fail("PDF encoded-capsule data exceeds 48 MiB.")
        if not records:
            with base.open("rb") as source, output.open("wb") as dest:
                copy_range(source, dest, 0, count)
            return
        pdf_increment(base, output, records)
        length = output.stat().st_size
        if (
            length + 256 > PDF_HOST_LIMIT
            or length <= count
            or digest_prefix(output, count) != digest_prefix(base, count)
        ):
            raise _fail(
                "PDF incremental save did not preserve the original PDF prefix or exceeds its size limit."
            )
        base_sha = digest_prefix(base, count)
        result_sha = digest_prefix(output, length)
        # This PDF comment precedes the final startxref line. Nothing is
        # appended after the final %%EOF, and xref offsets do not change.
        with output.open("rb+") as dest:
            dest.seek(max(0, length - 256))
            tail = dest.read()
            marker_start = tail.rfind(b"\nstartxref\n")
            if marker_start < 0 or not tail.endswith(b"\n%%EOF\n"):
                raise _fail(
                    "Incremental PDF did not produce the expected end-of-file sequence."
                )
            dest.seek(length - len(tail) + marker_start)
            dest.write(f"\n%TWM16 {count} {base_sha} {result_sha}".encode("ascii"))
            dest.write(tail[marker_start:])
            dest.truncate()


def logical_wire(path: Path, rec: NativeRecord) -> bytes:
    chunk = rec.tm
    if chunk is None:
        raise _fail("Not a capsule record.")
    data = read_chunk_data(path, chunk, max_bytes=MAX_RECORD)
    return (
        struct.pack(">I4s", len(data), chunk.type_code)
        + data
        + struct.pack(">I", chunk.stored_crc)
    )
