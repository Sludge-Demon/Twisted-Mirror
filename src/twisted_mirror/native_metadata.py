"""Staged, allowlisted host metadata edits; ordinary media and capsules stay intact."""

from __future__ import annotations

import os
import hashlib
import re
import struct
import tempfile
from pathlib import Path
from xml.etree import ElementTree as ET

from .errors import TwistedMirrorError
from .host_formats import (
    BLOCK,
    HOST_SUFFIXES,
    WEBP_CREATED,
    check_writable,
    copy_range,
    free_box_header,
    gif_subblocks,
    jpeg_segment,
    logical_wire,
    mp4_box,
    mp4_boxes,
    pdf_increment,
    read_at,
    riff_chunk,
    scan_host,
    write_native,
    _pdf_reader,
    _webp_dimensions,
)
from .constants import LAYOUT_OWNER
from .png_chunks import twisted_mirror_chunk_id

MAX_META = BLOCK
EXIF = b"Exif\0\0"
JPEG_XMP = b"http://ns.adobe.com/xap/1.0/\0"
MP4_TAGS = {
    "Title": b"\xa9nam",
    "Artist": b"\xa9ART",
    "Album": b"\xa9alb",
    "Date": b"\xa9day",
    "Comment": b"\xa9cmt",
    "Description": b"desc",
}
PDF_TAGS = {item: "/" + item for item in ("Title", "Author", "Subject", "Keywords")}


def _limited(source, record) -> bytes:
    if record.stop - record.data > MAX_META:
        raise TwistedMirrorError("This metadata record exceeds the 1 MiB editor limit.")
    return read_at(source, record.data, record.stop - record.data)


def _exif_positions(data: bytes):
    prefix = 6 if data.startswith(EXIF) else 0
    header = data[prefix:]
    if len(header) < 8 or header[:2] not in {b"II", b"MM"}:
        raise TwistedMirrorError("Malformed EXIF TIFF header.")
    order = "<" if header[:2] == b"II" else ">"
    if struct.unpack_from(order + "H", header, 2)[0] != 42:
        raise TwistedMirrorError("Unsupported EXIF TIFF format.")
    where = struct.unpack_from(order + "I", header, 4)[0]
    if where < 8 or where + 2 > len(header):
        raise TwistedMirrorError("Invalid EXIF IFD offset.")
    count = struct.unpack_from(order + "H", header, where)[0]
    end = where + 2 + count * 12
    if end + 4 > len(header):
        raise TwistedMirrorError("Truncated EXIF IFD.")
    names = {
        0x010E: "Image description",
        0x013B: "Artist",
        0x8298: "Copyright",
        0x0131: "Software",
    }
    for pos in range(where + 2, end, 12):
        tag, kind, size = struct.unpack_from(order + "HHI", header, pos)
        if tag not in names or kind != 2 or not 1 <= size <= 65535:
            continue
        location = (
            pos + 8
            if size <= 4
            else struct.unpack_from(order + "I", header, pos + 8)[0]
        )
        if location + size <= len(header) and (size <= 4 or location >= end + 4):
            yield names[tag], prefix + location, size


def _xmp(xml: str) -> bytes:
    data = xml.encode("utf-8")
    if (
        len(data) > MAX_META
        or b"<!DOCTYPE" in data.upper()
        or b"<!ENTITY" in data.upper()
    ):
        raise TwistedMirrorError(
            "XMP is too large or contains an XML document type/entity."
        )
    try:
        node = ET.fromstring(data)
    except ET.ParseError as exc:
        raise TwistedMirrorError(f"XMP must be well-formed XML: {exc}") from exc
    if node.tag not in {
        "{adobe:ns:meta/}xmpmeta",
        "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}RDF",
    }:
        raise TwistedMirrorError("Expected an XMP or RDF packet.")
    return data


def _comments(data):
    entries = []
    position = 0

    def item():
        nonlocal position
        if position + 4 > len(data):
            raise TwistedMirrorError("Truncated FLAC comments.")
        size = struct.unpack_from("<I", data, position)[0]
        position += 4
        if position + size > len(data):
            raise TwistedMirrorError("Invalid FLAC comment length.")
        result = data[position : position + size]
        position += size
        return result

    vendor = item()
    if position + 4 > len(data):
        raise TwistedMirrorError("Missing FLAC comment count.")
    count = struct.unpack_from("<I", data, position)[0]
    position += 4
    if count > 4096:
        raise TwistedMirrorError("Too many FLAC comments to edit.")
    for _ in range(count):
        raw = item()
        try:
            key, value = raw.decode("utf-8").split("=", 1)
        except ValueError as exc:
            raise TwistedMirrorError("Invalid FLAC comment entry.") from exc
        entries.append((key, value))
    return vendor, entries


def _pack_comments(vendor, entries):
    def counted(data):
        return struct.pack("<I", len(data)) + data

    combined = (
        counted(vendor)
        + struct.pack("<I", len(entries))
        + b"".join(counted(f"{k}={v}".encode("utf-8")) for k, v in entries)
    )
    if len(combined) > MAX_META:
        raise TwistedMirrorError("FLAC comments exceed the editor limit.")
    return combined


def _mp4_meta(source, info):
    if any(r.type in {b"moof", b"mfra", b"sidx"} for r in info.records):
        raise TwistedMirrorError("Fragmented or indexed MP4 metadata is inspect-only.")
    moov = next(r for r in info.records if r.type == b"moov")
    if moov.end - moov.start > 8 * BLOCK:
        raise TwistedMirrorError(
            "The MP4 movie header exceeds the safe relocation limit."
        )
    children = list(mp4_boxes(source, moov.data, moov.stop))
    if any(r.type in {b"cmov", b"mvex", b"meta"} for r in children):
        raise TwistedMirrorError("This MP4 movie metadata layout is inspect-only.")
    udtas = [item for item in children if item.type == b"udta"]
    if len(udtas) > 1:
        raise TwistedMirrorError("Multiple MP4 user-data boxes are inspect-only.")
    udta = udtas[0] if udtas else None
    user = list(mp4_boxes(source, udta.data, udta.stop)) if udta else []
    metas = [item for item in user if item.type == b"meta"]
    if len(metas) > 1:
        raise TwistedMirrorError("Multiple MP4 metadata boxes are inspect-only.")
    meta = metas[0] if metas else None
    if meta and (
        meta.stop - meta.data < 4 or read_at(source, meta.data, 4) != b"\0" * 4
    ):
        raise TwistedMirrorError("Unsupported MP4 metadata FullBox.")
    boxes = list(mp4_boxes(source, meta.data + 4, meta.stop)) if meta else []
    handlers = [item for item in boxes if item.type == b"hdlr"]
    if meta and (
        len(handlers) != 1
        or handlers[0].stop - handlers[0].data < 12
        or read_at(source, handlers[0].data + 8, 4) != b"mdir"
    ):
        raise TwistedMirrorError(
            "Only iTunes-style MP4 metadata is editable in this version."
        )
    lists = [item for item in boxes if item.type == b"ilst"]
    if len(lists) > 1 or any(item.type == b"keys" for item in boxes):
        raise TwistedMirrorError("This MP4 metadata index is inspect-only.")
    ilst = lists[0] if lists else None
    items = list(mp4_boxes(source, ilst.data, ilst.stop)) if ilst else []
    values = {}
    for part in items:
        for key, tag in MP4_TAGS.items():
            if part.type != tag:
                continue
            data = list(mp4_boxes(source, part.data, part.stop))
            if (
                len(data) == 1
                and data[0].type == b"data"
                and read_at(source, data[0].data, 4) == b"\0\0\0\1"
            ):
                values[key] = _limited(source, data[0])[8:].decode("utf-8", "replace")
            else:
                values[key] = None  # Do not silently replace unrecognized variants.
    return moov, children, udta, user, meta, boxes, ilst, items, values


class NativeMetadataDocument:
    def __init__(self, path):
        self.source_path = Path(path).resolve()
        self.info = scan_host(self.source_path)
        self.chunks = self.info.records
        self.dirty = False
        self.edits = {}
        self.fields = {}
        self._locations = {}
        self._exif = {}
        self._xmp_index = None
        self._comment_index = None
        self.read_only_reason = self.info.read_only_reason
        if self.info.format == "mkv":
            from .matroska import inspect_fields
            fields, self._mkv_editable = inspect_fields(self.source_path)
            self.fields.update(fields)
            if not self._mkv_editable:
                self.read_only_reason = self.read_only_reason or "No safely editable existing Matroska text fields."
            return
        if self.read_only_reason:
            return
        kind = self.info.format
        with self.source_path.open("rb") as source:
            if kind in {"jpeg", "webp"}:
                if kind == "jpeg":
                    self._field("Comment", "")
                self._field("XMP packet", "")
                for index, record in enumerate(self.chunks):
                    if record.tm:
                        continue
                    if record.type == (b"APP1" if kind == "jpeg" else b"EXIF"):
                        prefix = read_at(
                            source,
                            record.data,
                            min(record.stop - record.data, len(JPEG_XMP)),
                        )
                        if kind == "jpeg" and prefix.startswith(JPEG_XMP):
                            self._set_xmp(source, record, index, len(JPEG_XMP))
                        elif kind == "webp" or prefix.startswith(EXIF):
                            try:
                                raw = _limited(source, record)
                                for name, offset, length in _exif_positions(raw):
                                    key = f"EXIF · {name}"
                                    if key not in self.fields:
                                        value = (
                                            raw[offset : offset + length]
                                            .split(b"\0", 1)[0]
                                            .decode("ascii", "replace")
                                        )
                                        self._field(key, value)
                                        self._exif[key] = (index, offset, length)
                            except TwistedMirrorError:
                                continue
                    if kind == "webp" and record.type == b"XMP ":
                        self._set_xmp(source, record, index, 0)
                    if (
                        kind == "jpeg"
                        and record.type == b"COM"
                        and self._comment_index is None
                    ):
                        self._comment_index = index
                        self._field(
                            "Comment",
                            _limited(source, record).decode("utf-8", "replace"),
                        )
            elif kind == "gif":
                self._field("Comment", "")
                for index, record in enumerate(self.chunks):
                    if record.type != b"COM":
                        continue
                    encoded = _limited(source, record)
                    pos = 0
                    raw = []
                    while pos < len(encoded) and encoded[pos]:
                        length = encoded[pos]
                        raw.append(encoded[pos + 1 : pos + 1 + length])
                        pos += length + 1
                    self._field("Comment", b"".join(raw).decode("utf-8", "replace"))
                    self._comment_index = index
                    break
            elif kind == "flac":
                self.vendor = b"Twisted Mirror"
                self.comments = []
                for index, record in enumerate(self.chunks):
                    if record.type == b"FLAC4":
                        if self._comment_index is not None:
                            self.read_only_reason = (
                                "Multiple FLAC comment blocks are inspect-only."
                            )
                            return
                        self._comment_index = index
                        self.vendor, self.comments = _comments(_limited(source, record))
                for key in (
                    "TITLE",
                    "ARTIST",
                    "ALBUM",
                    "DATE",
                    "TRACKNUMBER",
                    "COMMENT",
                ):
                    self._field(key, "")
                for number, (key, value) in enumerate(self.comments):
                    canonical = key.upper()
                    if canonical not in self._locations:
                        self._field(canonical, value)
                        self._locations[canonical] = number
            elif kind == "mp4":
                try:
                    *_, tags = _mp4_meta(source, self.info)
                except TwistedMirrorError as exc:
                    self.read_only_reason = str(exc)
                    return
                for key in MP4_TAGS:
                    if tags.get(key, "") is not None:
                        self._field(key, tags.get(key, ""))
            elif kind == "pdf":
                metadata = _pdf_reader(source).metadata or {}
                for name, key in PDF_TAGS.items():
                    self._field(name, str(metadata.get(key, "")))

    def _field(self, key, value):
        self.fields[key] = value

    def _set_xmp(self, source, rec, index, skip):
        if self._xmp_index is None:
            self._xmp_index = index
            self._field(
                "XMP packet", _limited(source, rec)[skip:].decode("utf-8", "replace")
            )

    def set_field(self, key, value):
        if self.read_only_reason:
            raise TwistedMirrorError(self.read_only_reason)
        if not isinstance(value, str) or len(value.encode("utf-8")) > MAX_META:
            raise TwistedMirrorError("Metadata text exceeds the editor limit.")
        if self.info.format == "flac":
            key = key.strip().upper()
            if not re.fullmatch(r"[ -<>-}]{1,120}", key):
                raise TwistedMirrorError(
                    "FLAC tag names must be printable ASCII without '='."
                )
        elif key not in self.fields:
            raise TwistedMirrorError("That field is not editable for this host.")
        if self.info.format == "mkv":
            expected = self._mkv_editable.get(key)
            if expected is None:
                raise TwistedMirrorError("This MKV field is inspect-only.")
            if len(value.encode("utf-8")) != expected:
                raise TwistedMirrorError(f"This MKV field requires exactly {expected} UTF-8 bytes to preserve container offsets.")
        if key == "Comment" and self.info.format == "gif":
            try:
                value.encode("ascii")
            except UnicodeEncodeError as exc:
                raise TwistedMirrorError("GIF comments use ASCII text.") from exc
        if key == "XMP packet" and value:
            _xmp(value)
        if key in self._exif:
            try:
                length = len(value.encode("ascii"))
            except UnicodeEncodeError as exc:
                raise TwistedMirrorError(
                    "This existing EXIF field accepts ASCII only."
                ) from exc
            if length >= self._exif[key][2]:
                raise TwistedMirrorError(
                    f"Maximum {self._exif[key][2] - 1} ASCII bytes for that existing EXIF field."
                )
        if key == "Comment" and self.info.format in {"jpeg", "gif"}:
            if len(value.encode("utf-8")) > 65533:
                raise TwistedMirrorError(
                    "The comment exceeds the 65,533-byte editing limit."
                )
        self.edits[key] = value
        self.dirty = True

    def field_rows(self):
        return [
            {
                "key": key,
                "value": self.edits.get(key, value),
                "changed": key in self.edits,
                "editable": not self.read_only_reason and (self.info.format != "mkv" or key in self._mkv_editable),
            }
            for key, value in (self.fields | self.edits).items()
        ]

    def row(self, index):
        rec = self.chunks[index]
        owner = (
            twisted_mirror_chunk_id(self.source_path, rec.tm)
            if rec.tm is not None
            else ""
        )
        length = rec.end - rec.start if rec.end > rec.start else rec.stop - rec.data
        return {
            "index": index,
            "type": rec.type.decode("latin-1"),
            "length": length,
            "crc": "valid" if rec.tm else "—",
            "summary": (
                "Internal TARGET layout (encoded)"
                if owner == LAYOUT_OWNER or rec.type == b"TMLayout"
                else "TM " + rec.tm.type_name
                if rec.tm
                else rec.inline.decode("utf-8", "replace")
                if rec.inline
                else f"Offset {rec.start:,}"
            ),
            "editable": False,
            "protected": True,
            "capsuleId": "" if owner == LAYOUT_OWNER else owner or "",
        }

    def rows(self):
        return [self.row(index) for index in range(len(self.chunks))]

    def text_value(self, index):
        return {}

    def raw_hex(self, index):
        from .png_chunks import read_chunk_prefix

        rec = self.chunks[index]
        if rec.tm:
            raw = read_chunk_prefix(self.source_path, rec.tm, 4096)
        elif rec.inline is not None:
            raw = rec.inline[:4096]
        else:
            with self.source_path.open("rb") as source:
                raw = read_at(source, rec.data, min(4096, rec.stop - rec.data))
        return raw.hex(" ")

    def _write_picture(self, source, output):
        kind = self.info.format
        replace = {}
        additions = []
        exif = {}
        for key, (index, offset, length) in self._exif.items():
            if key not in self.edits:
                continue
            if index not in exif:
                exif[index] = bytearray(_limited(source, self.chunks[index]))
            exif[index][offset : offset + length] = (
                self.edits[key].encode("ascii").ljust(length, b"\0")
            )
        for index, data in exif.items():
            replace[index] = (
                jpeg_segment(0xE1, bytes(data))
                if kind == "jpeg"
                else riff_chunk(b"EXIF", bytes(data))
            )
        if "XMP packet" in self.edits:
            value = self.edits["XMP packet"]
            data = _xmp(value) if value else b""
            block = (
                (
                    jpeg_segment(0xE1, JPEG_XMP + data)
                    if kind == "jpeg"
                    else riff_chunk(b"XMP ", data)
                )
                if data
                else b""
            )
            if self._xmp_index is None:
                if block:
                    additions.append(block)
            else:
                replace[self._xmp_index] = block
        if "Comment" in self.edits:
            data = self.edits["Comment"].encode("utf-8")
            block = (
                (
                    jpeg_segment(0xFE, data)
                    if kind == "jpeg"
                    else b"\x21\xfe" + gif_subblocks(data)
                )
                if data
                else b""
            )
            if self._comment_index is None:
                if block:
                    additions.append(block)
            else:
                replace[self._comment_index] = block
        with output.open("wb") as dest:
            if kind == "webp":
                width, height, _, alpha = _webp_dimensions(source, list(self.chunks))
                dest.write(b"RIFF\0\0\0\0WEBP")
                extended = self.chunks[0].type == b"VP8X"
                xmp = any(
                    rec.type == b"XMP " and replace.get(i, b"original")
                    for i, rec in enumerate(self.chunks)
                ) or any(x.startswith(b"XMP ") for x in additions)
                if extended:
                    rec = self.chunks[0]
                    header = bytearray(read_at(source, rec.data, 10))
                    header[0] = (header[0] & ~4) | (4 if xmp else 0)
                    dest.write(riff_chunk(b"VP8X", bytes(header)))
                elif xmp:
                    dest.write(
                        riff_chunk(
                            b"VP8X",
                            bytes([(16 if alpha else 0) | 4, 0, 0, 0])
                            + (width - 1).to_bytes(3, "little")
                            + (height - 1).to_bytes(3, "little"),
                        )
                    )
                inserted = False
                for index, rec in enumerate(self.chunks):
                    if rec.type == b"VP8X":
                        continue
                    # Preserve the temporary VP8X marker for EXIF-only edits.
                    # A newly added XMP packet makes the extended header ordinary.
                    if rec.type == WEBP_CREATED and "XMP packet" in self.edits and xmp:
                        continue
                    if not inserted and (
                        rec.tm is not None or rec.type == WEBP_CREATED
                    ):
                        dest.writelines(additions)
                        inserted = True
                    if index in replace:
                        dest.write(replace[index])
                    else:
                        copy_range(source, dest, rec.start, rec.end)
                if not inserted:
                    dest.writelines(additions)
                size = dest.tell()
                if size > 0xFFFFFFFE:
                    raise TwistedMirrorError("WebP output exceeds the RIFF size limit.")
                dest.seek(4)
                dest.write(struct.pack("<I", size - 8))
            else:
                copy_range(source, dest, 0, self.chunks[0].start)
                for index, rec in enumerate(self.chunks):
                    if rec.type in {b"SOS", b"END"}:
                        dest.writelines(additions)
                    if index in replace:
                        dest.write(replace[index])
                    else:
                        copy_range(source, dest, rec.start, rec.end)

    def _write_flac(self, source, output):
        entries = list(self.comments)
        for key, value in self.edits.items():
            index = self._locations.get(key)
            if index is None and value:
                entries.append((key, value))
            elif index is not None:
                entries[index] = (entries[index][0], value) if value else None
        comments = _pack_comments(
            self.vendor, [item for item in entries if item is not None]
        )
        blocks = list(self.chunks[:-1])
        index = self._comment_index
        if index is None:
            index = 1
            blocks.insert(index, None)
        with output.open("wb") as dest:
            dest.write(b"fLaC")
            for i, rec in enumerate(blocks):
                tail = 128 if i == len(blocks) - 1 else 0
                if i == index:
                    dest.write(
                        bytes([4 | tail]) + len(comments).to_bytes(3, "big") + comments
                    )
                else:
                    dest.write(bytes([(read_at(source, rec.start, 1)[0] & 127) | tail]))
                    copy_range(source, dest, rec.start + 1, rec.end)
            frames = self.chunks[-1]
            copy_range(source, dest, frames.start, frames.end)

    def _write_mp4(self, source, output):
        moov, children, udta, user, meta, boxes, ilst, items, _ = _mp4_meta(
            source, self.info
        )

        def encoded(rec):
            return read_at(source, rec.start, rec.end - rec.start)

        def with_replacement(records, old, new):
            data = b"".join(new if rec == old else encoded(rec) for rec in records)
            return data if old else data + new

        changed = {MP4_TAGS[k]: v for k, v in self.edits.items()}
        full = b"".join(encoded(rec) for rec in items if rec.type not in changed)
        for tag, value in changed.items():
            if value:
                full += mp4_box(
                    tag,
                    mp4_box(b"data", b"\0\0\0\1" + b"\0" * 4 + value.encode("utf-8")),
                )
        ilist = mp4_box(b"ilst", full)
        meta_data = (
            with_replacement(boxes, ilst, ilist)
            if meta
            else mp4_box(b"hdlr", b"\0" * 8 + b"mdir" + b"appl" + b"\0" * 9) + ilist
        )
        meta_box = mp4_box(b"meta", b"\0" * 4 + meta_data)
        new = mp4_box(
            b"moov",
            with_replacement(
                children, udta, mp4_box(b"udta", with_replacement(user, meta, meta_box))
            ),
        )
        with output.open("wb") as dest:
            placed = False
            for rec in self.chunks:
                if rec.tm and not placed:
                    dest.write(new)
                    placed = True
                if rec == moov:
                    head = free_box_header(source, rec)
                    dest.write(head)
                    dest.seek(rec.end - rec.start - len(head), os.SEEK_CUR)
                else:
                    copy_range(source, dest, rec.start, rec.end)
            if not placed:
                dest.write(new)

    def save(self, output_path, *, overwrite=False):
        output = Path(output_path).resolve()
        if (
            output.suffix.lower() not in HOST_SUFFIXES[self.info.format]
            or output == self.source_path
        ):
            raise TwistedMirrorError(
                "Save As requires a distinct file of the same host format."
            )
        if output.exists() and not overwrite:
            raise TwistedMirrorError(f"Output already exists: {output}")
        check_writable(self.info)
        if self.read_only_reason:
            raise TwistedMirrorError(self.read_only_reason)
        with tempfile.TemporaryDirectory(
            prefix=".tm-metadata-", dir=output.parent
        ) as tmp:
            temporary = Path(tmp) / "edited"
            with self.source_path.open("rb") as source:
                if not self.edits:
                    with temporary.open("wb") as dest:
                        copy_range(source, dest, 0, self.info.size)
                elif self.info.format in {"jpeg", "gif", "webp"}:
                    self._write_picture(source, temporary)
                elif self.info.format == "flac":
                    self._write_flac(source, temporary)
                elif self.info.format == "mp4":
                    self._write_mp4(source, temporary)
                elif self.info.format == "mkv":
                    from .matroska import edit_metadata
                    edit_metadata(self.info, temporary, self.edits)
                else:
                    base = Path(tmp) / "base.pdf"
                    clean = Path(tmp) / "metadata.pdf"
                    with base.open("wb") as dest:
                        copy_range(
                            source, dest, 0, self.info.pdf_base or self.info.size
                        )
                    pdf_increment(
                        base, clean, [], {PDF_TAGS[k]: v for k, v in self.edits.items()}
                    )
                    records = [rec for rec in self.chunks if rec.tm]
                    if records:
                        write_native(
                            scan_host(clean),
                            temporary,
                            (logical_wire(self.source_path, rec) for rec in records),
                        )
                    else:
                        clean.replace(temporary)
            reopened = scan_host(temporary)
            original_records = [
                hashlib.sha256(logical_wire(self.source_path, rec)).digest()
                for rec in self.chunks
                if rec.tm and twisted_mirror_chunk_id(self.source_path,rec.tm)!=LAYOUT_OWNER
            ]
            output_records = [
                hashlib.sha256(logical_wire(temporary, rec)).digest()
                for rec in reopened.records
                if rec.tm and twisted_mirror_chunk_id(temporary,rec.tm)!=LAYOUT_OWNER
            ]
            from .layout_storage import raw_layout
            if raw_layout(self.source_path,self.info)!=raw_layout(temporary,reopened):
                raise TwistedMirrorError("Saving metadata changed TARGET layout. The output was not committed.")
            if original_records != output_records:
                raise TwistedMirrorError(
                    "Saving metadata changed capsule data. The output was not committed."
                )
            check = NativeMetadataDocument(temporary)
            for key, value in self.edits.items():
                if check.fields.get(key, "") != value:
                    raise TwistedMirrorError(
                        f"The edited field did not round-trip: {key}"
                    )
            with temporary.open("rb+") as stream:
                os.fsync(stream.fileno())
            temporary.replace(output)
        return output
